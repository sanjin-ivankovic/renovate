"""Tests for weekly_summary.py. Run: pytest scripts"""

from datetime import UTC, date, datetime, timedelta

import weekly_summary as ws

DASHBOARD = """Intro.

## Pending Approval

The following branches are pending approval.

 - [ ] <!-- approve-branch=renovate/a-2.x -->chore(deps): Update a to v2
 - [ ] <!-- approve-all-pending-prs -->🔐 **Create all pending approval MRs at once** 🔐

## Awaiting Schedule

 - [ ] <!-- unschedule-branch=renovate/b -->chore(deps): Update b to v3

## PR Closed (Blocked)

 - [ ] <!-- recreate-branch=renovate/c -->[chore(deps): Update c to v4](../merge_requests/7)

## Detected Dependencies

 - `d 1.0`
"""


def test_stuck_updates_lists_only_what_needs_a_person():
    assert ws.stuck_updates(DASHBOARD) == [
        "Pending Approval: chore(deps): Update a to v2",
        "PR Closed (Blocked): chore(deps): Update c to v4",
    ]
    assert ws.stuck_updates(None) == []


def test_merge_requests_oldest_first(monkeypatch):
    def mr(iid, created, draft=False):
        return {"created_at": created, "draft": draft, "title": f"t{iid}",
                "references": {"full": f"group/repo!{iid}"}}

    monkeypatch.setattr(ws, "gitlab", lambda path: [
        mr(2, "2026-01-09T10:00:00.000+01:00", True), mr(1, "2026-01-01T10:00:00.000Z")])
    assert ws.merge_requests(datetime(2026, 1, 10, 12, tzinfo=UTC)) == [
        "• repo!1 (9 d): t1", "• repo!2 (draft, 1 d): t2"]


def test_backups_report_late_and_missing(monkeypatch):
    ages = {"PostgreSQL": 27 * 3600.0, "Valkey": None}
    names = {query: name for name, query, _ in ws.BACKUPS}
    monkeypatch.setattr(ws, "value", lambda query: ages.get(names[query], 3600.0))
    lines, late = ws.backups()
    assert late == 2
    assert lines[:2] == ["• PostgreSQL: LATE, 27 h old", "• Valkey: no data"]


def test_schedule_problems():
    now = datetime(2026, 1, 20, 12, tzinfo=UTC)

    def problem(status="success", days=1, active=True, ran=True, created=30):
        last = {"status": status, "created_at": (now - timedelta(days=days)).isoformat()}
        return ws.schedule_problem({
            "active": active, "last_pipeline": last if ran else None,
            "created_at": (now - timedelta(days=created)).isoformat()}, now)

    assert problem() is None
    assert problem("running", days=0) is None
    assert problem("failed") == "last run failed, 24 h ago"
    assert problem(days=9) == "last run 9 d ago"
    assert problem(active=False) == "switched off"
    assert problem(ran=False) == "never ran"
    assert problem(ran=False, created=2) is None


def test_pipelines_put_broken_schedules_first(monkeypatch):
    now = datetime(2026, 1, 20, 12, tzinfo=UTC)
    ran = "2026-01-20T04:00:00.000Z"
    status = {1: "success", 2: "failed"}

    class Response:
        def __init__(self, body):
            self.body, self.headers = body, {}

        def json(self):
            return self.body

    def get(path, **params):
        if path == "groups/homelab/projects":
            return Response([{"id": 8, "path": "renovate"}, {"id": 1, "path": "argo-apps"}])
        project = int(path.split("/")[1])
        if path.endswith("/pipeline_schedules"):
            return Response([{"id": project if project == 1 else 2}])
        if path.endswith("/pipelines"):
            assert params["status"] == "failed" and params["ref"] == "main"
            return Response([{}, {}] if project == 1 else [])
        number = int(path.rsplit("/", 1)[1])
        return Response({"description": "GitHub mirror", "active": True, "created_at": ran,
                         "last_pipeline": {"status": status[number], "created_at": ran}})

    monkeypatch.delenv("GITLAB_GROUP", raising=False)
    monkeypatch.setattr(ws, "gitlab_get", get)
    assert ws.pipelines(now) == ([
        "• renovate, GitHub mirror: last run failed, 8 h ago",
        "• argo-apps: 2 failed on main this week",
        "• Schedules in order: 1"], 1)


def test_renewals_list_what_expires_soon(monkeypatch):
    monkeypatch.setattr(ws, "RENEWALS", [
        ("far", date(2027, 6, 1)), ("near", date(2027, 2, 19)), ("gone", date(2026, 12, 30))])
    assert ws.renewals(date(2026, 12, 31)) == [
        "• gone: EXPIRED 2026-12-30", "• near: 50 d left (2027-02-19)"]


def test_unreadable_source_is_named(monkeypatch):
    def fail(*_args, **_kwargs):
        raise ws.requests.ConnectionError("down")

    monkeypatch.setattr(ws, "gitlab_get", fail)
    monkeypatch.setattr(ws, "prometheus", lambda query: [])
    title, message, failed = ws.build(datetime.now(UTC))
    assert failed == ["merge requests", "Renovate dashboards", "pipelines"]
    assert "incomplete" in title
    assert "Could not read\n• merge requests" in message


def test_long_list_is_cut():
    assert ws.limited([str(i) for i in range(ws.MAX_ITEMS + 3)])[-1] == "… and 3 more"
