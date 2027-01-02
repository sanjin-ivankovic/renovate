#!/usr/bin/env python3
"""Weekly ntfy summary of what waits for a person in the homelab.

  - open merge requests, oldest first, and Renovate branches that stopped on a
    Dependency Dashboard (approval, error, closed or edited MR)
  - alerts firing now, the age of every backup, and the next certificate expiry
  - pipeline schedules whose last run failed or is overdue, and how many
    pipelines failed on main this week
  - credentials renewed by hand that expire soon

Backups and certificates have alerts of their own; the summary shows that they
are being watched. A source that cannot be read is named in the message, and
the job fails after sending it.

Usage: weekly_summary.py [--dry-run]     print, send nothing
Environment: GITLAB_TOKEN, NTFY_URL and NTFY_TOKEN (the last two not for
--dry-run), GITLAB_URL, GITLAB_GROUP, PROMETHEUS_URL.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import UTC, date, datetime, timedelta

import requests

TIMEOUT = 20
MAX_ITEMS = 12
# ntfy turns a message above 4096 bytes into an attachment.
MAX_BYTES = 3800
# Dashboard sections (lib/workers/repository/dependency-dashboard.ts) where
# Renovate does nothing until someone acts.
STUCK = ("Repository Problems", "Pending Approval", "Errored", "PR Edited (Blocked)", "PR Closed (Blocked)")
BACKUP_MAX_HOURS = 26
RESTORE_MAX_HOURS = 8 * 24
# Every schedule runs at least weekly (ci-components .ci/schedules.yaml).
SCHEDULE_MAX_DAYS = 8
CRONJOB_AGE = 'max(time() - kube_cronjob_status_last_successful_time{{namespace="{0}",cronjob="{1}"}})'
# (name, query for the age in seconds, hours after which it is late)
BACKUPS = [
    ("PostgreSQL", CRONJOB_AGE.format("postgresql", "postgresql-backup"), BACKUP_MAX_HOURS),
    ("Valkey", CRONJOB_AGE.format("valkey", "valkey-primary-backup"), BACKUP_MAX_HOURS),
    ("etcd", "max(time() - talos_etcd_backup_newest_timestamp_seconds)", BACKUP_MAX_HOURS),
    ("Vault", "max(time() - vault_raft_snapshot_newest_timestamp_seconds)", BACKUP_MAX_HOURS),
    ("Bitwarden", 'max(time() - backup_newest_timestamp_seconds{backup="bitwarden"})', BACKUP_MAX_HOURS),
    ("PostgreSQL restore test", CRONJOB_AGE.format("postgresql", "postgresql-restore-test"), RESTORE_MAX_HOURS),
    ("Valkey restore test", CRONJOB_AGE.format("valkey", "valkey-primary-restore-test"), RESTORE_MAX_HOURS),
]
CERTIFICATES = [
    ("wildcard", 'min(certmanager_certificate_expiration_timestamp_seconds{exported_namespace="traefik"} - time())'),
    ("Vault", "min(vault_probe_tls_not_after_seconds - time())"),
    ("etcd backup access", "min(talos_etcd_backup_config_expiry_timestamp_seconds - time())"),
]

# Credentials nothing monitors. After a renewal, change the date here and on the
# handbook page Expiry dates.
RENEWALS = [
    ("admin kubeconfig", date(2027, 2, 19)),
    ("GitLab tokens", date(2027, 6, 4)),
    ("admin talosconfig", date(2027, 7, 18)),
]
RENEWAL_DAYS = 60


def age(seconds: float) -> str:
    hours = seconds / 3600
    return f"{hours:.0f} h" if hours < 48 else f"{hours / 24:.0f} d"


def limited(lines: list[str]) -> list[str]:
    extra = len(lines) - MAX_ITEMS
    return lines[:MAX_ITEMS] + ([f"… and {extra} more"] if extra > 0 else [])


def stuck_updates(description: str | None) -> list[str]:
    """The updates a Dependency Dashboard lists in a section that needs a person."""
    found = []
    for section in re.split(r"^## ", description or "", flags=re.MULTILINE)[1:]:
        title, _, body = section.partition("\n")
        title = title.strip()
        if title not in STUCK:
            continue
        for item in re.findall(r"^ - (.+)$", body, flags=re.MULTILINE):
            if "🔐" in item:  # the "do all of these at once" checkbox
                continue
            text = re.sub(r"^\[[ x]\]\s*|<!--.*?-->", "", item)
            text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text).strip()
            found.append(f"{title}: {text}")
    return found


def gitlab_get(path: str, **params: str) -> requests.Response:
    base = os.environ.get("GITLAB_URL", "https://source.example.com").rstrip("/")
    resp = requests.get(
        f"{base}/api/v4/{path}",
        params=params,
        headers={"PRIVATE-TOKEN": os.environ["GITLAB_TOKEN"]},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    return resp


def gitlab_list(path: str, **params: str) -> list[dict]:
    items: list[dict] = []
    page = "1"
    while page:
        resp = gitlab_get(path, per_page="100", page=page, **params)
        items += resp.json()
        page = resp.headers.get("X-Next-Page", "")
    return items


def gitlab(path: str) -> list[dict]:
    """The open merge requests or issues of the group."""
    group = os.environ.get("GITLAB_GROUP", "homelab")
    return gitlab_list(f"groups/{group}/{path}", state="opened", scope="all")


def prometheus(query: str) -> list[dict]:
    base = os.environ.get("PROMETHEUS_URL", "https://prometheus.example.com").rstrip("/")
    resp = requests.get(f"{base}/api/v1/query", params={"query": query}, timeout=TIMEOUT)
    resp.raise_for_status()
    return resp.json()["data"]["result"]


def value(query: str) -> float | None:
    result = prometheus(query)
    return float(result[0]["value"][1]) if result else None


def merge_requests(now: datetime) -> list[str]:
    mrs = sorted(gitlab("merge_requests"), key=lambda m: m["created_at"])
    lines = []
    for mr in mrs:
        days = (now - datetime.fromisoformat(mr["created_at"])).days
        draft = "draft, " if mr["draft"] else ""
        ref = mr["references"]["full"].split("/", 1)[1]
        lines.append(f"• {ref} ({draft}{days} d): {mr['title'].removeprefix('Draft: ')}")
    return lines


def dashboards() -> list[str]:
    lines = []
    for issue in gitlab("issues"):
        # Renovate's group bot opens one dashboard per repo.
        if "_bot" in issue["author"]["username"] and "Dashboard" in issue["title"]:
            repo = issue["references"]["full"].split("/", 1)[1].split("#")[0]
            lines += [f"• {repo}: {text}" for text in stuck_updates(issue["description"])]
    return lines


def alerts() -> list[str]:
    query = 'count by (alertname) (ALERTS{alertstate="firing",alertname!~"Watchdog|InfoInhibitor"})'
    found = sorted((r["metric"]["alertname"], int(float(r["value"][1]))) for r in prometheus(query))
    return [f"• {name}" + (f" ({count})" if count > 1 else "") for name, count in found]


def backups() -> tuple[list[str], int]:
    """One line for the backups in time, one for each late or missing one."""
    good, late = [], []
    for name, query, limit in BACKUPS:
        seconds = value(query)
        if seconds is None:
            late.append(f"• {name}: no data")
        elif seconds > limit * 3600:
            late.append(f"• {name}: LATE, {age(seconds)} old")
        else:
            good.append(f"{name} {age(seconds)}")
    return late + ([f"• In time: {', '.join(good)}"] if good else []), len(late)


def certificates() -> list[str]:
    left = [(value(query), name) for name, query in CERTIFICATES]
    lines = [f"• {name}: no data" for seconds, name in left if seconds is None]
    known = sorted((seconds, name) for seconds, name in left if seconds is not None)
    return lines + [f"• {name}: {seconds / 86400:.0f} d left" for seconds, name in known]


def schedule_problem(schedule: dict, now: datetime) -> str | None:
    """Why a pipeline schedule needs a look, or None."""
    if not schedule["active"]:
        return "switched off"
    last = schedule["last_pipeline"]
    if not last:
        # A new schedule has no run until its first time comes.
        created = datetime.fromisoformat(schedule["created_at"])
        return "never ran" if now - created > timedelta(days=SCHEDULE_MAX_DAYS) else None
    ran = now - datetime.fromisoformat(last["created_at"])
    if ran > timedelta(days=SCHEDULE_MAX_DAYS):
        return f"last run {age(ran.total_seconds())} ago"
    if last["status"] in ("failed", "canceled", "skipped"):
        return f"last run {last['status']}, {age(ran.total_seconds())} ago"
    return None


def pipelines(now: datetime) -> tuple[list[str], int]:
    """Broken schedules first, then the failures on main per repo, and the number of broken schedules."""
    group = os.environ.get("GITLAB_GROUP", "homelab")
    week_ago = (now - timedelta(days=7)).isoformat()
    broken, failures, good = [], [], 0
    for project in sorted(gitlab_list(f"groups/{group}/projects", archived="false"), key=lambda p: p["path"]):
        base = f"projects/{project['id']}"
        for listed in gitlab_list(f"{base}/pipeline_schedules"):
            # Only the single schedule carries last_pipeline.
            schedule = gitlab_get(f"{base}/pipeline_schedules/{listed['id']}").json()
            problem = schedule_problem(schedule, now)
            if problem:
                broken.append(f"• {project['path']}, {schedule['description']}: {problem}")
            else:
                good += 1
        failed = gitlab_list(f"{base}/pipelines", ref="main", status="failed", updated_after=week_ago)
        if failed:
            failures.append(f"• {project['path']}: {len(failed)} failed on main this week")
    return broken + failures + ([f"• Schedules in order: {good}"] if good else []), len(broken)


def renewals(today: date) -> list[str]:
    """The hand-renewed credentials that expire within RENEWAL_DAYS, soonest first."""
    lines = []
    for expires, name in sorted((expires, name) for name, expires in RENEWALS):
        days = (expires - today).days
        if days < 0:
            lines.append(f"• {name}: EXPIRED {expires}")
        elif days <= RENEWAL_DAYS:
            lines.append(f"• {name}: {days} d left ({expires})")
    return lines


def build(now: datetime) -> tuple[str, str, list[str]]:
    """(title, message, sources that could not be read)."""
    failed: list[str] = []

    def read(source: str, function, default):
        try:
            return function()
        except (requests.RequestException, KeyError, ValueError) as error:
            print(f"{source}: {type(error).__name__}: {error}", file=sys.stderr)
            failed.append(source)
            return default

    mrs = read("merge requests", lambda: merge_requests(now), [])
    stuck = read("Renovate dashboards", dashboards, [])
    firing = read("alerts", alerts, [])
    backup_lines, late = read("backups", backups, ([], 0))
    certs = read("certificates", certificates, [])
    pipeline_lines, broken = read("pipelines", lambda: pipelines(now), ([], 0))
    renew = renewals(now.date())

    sections = [
        ("Merge requests", limited(mrs)),
        ("Renovate needs you", limited(stuck)),
        ("Firing alerts", limited(firing)),
        ("Pipelines", limited(pipeline_lines)),
        ("Backups", backup_lines),
        ("Certificates", certs),
        ("Renew by hand", renew),
        ("Could not read", [f"• {source}" for source in failed]),
    ]
    message = "\n\n".join(f"{name}\n" + "\n".join(lines) for name, lines in sections if lines)
    if len(message.encode()) > MAX_BYTES:
        message = message.encode()[:MAX_BYTES].decode(errors="ignore") + "\n… cut"

    parts = [
        text for count, text in [
            (len(mrs), f"{len(mrs)} to merge"),
            (len(stuck), f"{len(stuck)} stuck updates"),
            (len(firing), f"{len(firing)} alerts"),
            (broken, f"{broken} broken schedules"),
            (late, f"{late} late backups"),
            (len(renew), f"{len(renew)} to renew"),
            (len(failed), "incomplete"),
        ] if count
    ]
    return f"Homelab week: {', '.join(parts) or 'nothing to do'}", message, failed


def main() -> int:
    parser = argparse.ArgumentParser(description="Send the weekly homelab summary to ntfy")
    parser.add_argument("--dry-run", action="store_true", help="print the summary, send nothing")
    args = parser.parse_args()
    title, message, failed = build(datetime.now(UTC))
    print(f"{title}\n\n{message}")
    if not args.dry_run:
        group = os.environ.get("GITLAB_GROUP", "homelab")
        base = os.environ.get("GITLAB_URL", "https://source.example.com").rstrip("/")
        resp = requests.post(
            os.environ["NTFY_URL"].rstrip("/"),
            json={
                "topic": "ci",
                "title": title,
                "message": message,
                "priority": 3,
                "tags": ["clipboard"],
                "click": f"{base}/groups/{group}/-/merge_requests",
            },
            headers={"Authorization": f"Bearer {os.environ['NTFY_TOKEN']}"},
            timeout=TIMEOUT,
        )
        resp.raise_for_status()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
