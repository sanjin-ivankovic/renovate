# renovate

The central [Renovate](https://docs.renovatebot.com/) runner **and** shared
config preset for the homelab GitLab group.

One project, one schedule, one shared cache, and one group token autodiscover
and update every `homelab/*` repository that contains a `renovate.json`; no
repository runs its own `renovate:` job. This is the model recommended by the
upstream [renovate-runner](https://gitlab.com/renovate-bot/renovate-runner)
project.

This repo is the dependency-management twin of
[`ci-components`](https://source.example.com/homelab/ci-components): both are
shared hubs that the other homelab repos extend rather than copy.

## What's here

<!-- markdownlint-disable MD013 -->
| File | Role |
| --- | --- |
| `default.json` | The shared base preset every repo extends |
| `dockerfile-args.json` | Modular preset: annotated Dockerfile-`ARG` custom manager |
| `ci-components.json` | Modular preset: `homelab/ci-components` majors only; unpinned ci-base |
| `ci-variables.json` | Modular preset: annotated `*_IMAGE` / `*_VERSION` CI variables |
| `lane-core.json` | The core lane: paths whose every update waits for you |
| `renovate.json` | This runner's own config (extends the preset + upstream) |
| `.gitlab-ci.yml` | The scheduled runner job, bot-side settings + config validation CI |
| `scripts/` | Read-only dry run and lane report (`make lanes`), Vault login for the job, weekly summary |
<!-- markdownlint-enable MD013 -->

## Quick start

To bring a `homelab/*` repo under Renovate, commit a `renovate.json` that
extends the shared preset:

```json
{
  "$schema": "https://docs.renovatebot.com/renovate-schema.json",
  "extends": ["local>example-org/renovate"]
}
```

The next run (daily at 05:00, 06:00 and 07:00) picks it up; there is no
onboarding MR.

Do not extend `gitlab>renovate-bot/renovate-runner` in a consumer repo. It
tracks the runner template and engine image, which only this repo has, and
it is fetched from gitlab.com: when gitlab.com rate-limits, every repo that
extends it is skipped for the whole run.

## The shared preset

`default.json` holds the config common to the whole homelab — commit/PR
conventions, assignment, vulnerability alerts, the auto lane, and so on.
Apart from the Monday-only rules there is no `schedule`: the runner's cron
sets the cadence. Every
repo extends it from its own `renovate.json` (see Quick start).
Each repo then adds **only its own** `packageRules`, `customManagers`, and
dashboard text on top. Shared base + per-repo overrides — the same pattern as
a shared CI component: change the common policy once here, and every repo
inherits it on the next run.

CI files name hosts through variables (`component: $CI_SERVER_FQDN/...`,
images under `$HARBOR_HOST/...`). The preset's `registryAliases` resolve them
for Renovate (`$CI_SERVER_FQDN` → `source.example.com`, `$HARBOR_HOST` →
`registry.example.com`) so those pins stay tracked.

Rules needed by more than one repo (but not all) live in **modular presets**
next to `default.json`, composed per repo:

```json
{
  "extends": [
    "local>example-org/renovate",
    "local>example-org/renovate:dockerfile-args",
    "local>example-org/renovate:ci-components"
  ]
}
```

- `dockerfile-args` — the `# renovate:`-annotated Dockerfile `ARG` custom
  manager, extended by every repo with a CI image instead of each carrying
  its own copy.
- `ci-components` — consumers include the components at a major (`@8`),
  which GitLab resolves to the newest published 8.x.y, so only a new major
  opens an MR, a manual one. It also keeps the unpinned `ci:latest` base out
  of Renovate. Extend it **after** `lane-core`.
- `ci-variables` — tracks `# renovate:`-annotated `*_IMAGE` and `*_VERSION`
  entries under `variables:` in `.gitlab-ci.yml`, which the gitlabci manager
  does not read. The shared CI base is not tracked: every repo uses an
  unpinned `ci:latest`, which the runner pulls on every job.

## Lanes: who merges what

There are two lanes. Every dependency is in **auto** (set in `default.json`)
unless its repo lists the path in **core** (`lane-core.json`).

<!-- markdownlint-disable MD013 -->
| Lane | Soak (patch / minor / major) | Renovate merges | You merge (`manual-merge`) |
| --- | --- | --- | --- |
| auto | 1d / 3d / 7d | patch, minor, digest, pin, lock files | major |
| core | 7d / 14d / 21d | nothing | everything |
<!-- markdownlint-enable MD013 -->

Core is the stateful core and the plumbing everything else depends on:
PostgreSQL, Valkey, Longhorn, ArgoCD and the cluster plumbing (cert-manager,
external-secrets, traefik, metallb, authentik, cloudflared, harbor) in
argo-apps and helm-charts; Talos and Kubernetes, Vault, GitLab and its
runner, Komodo with its FerretDB, the DNS stacks and Bitwarden in
proxmox-infra. A repo lists its core paths in one glob, braces allowed:

```json
"extends": [
  "local>example-org/renovate",
  "local>example-org/renovate:lane-core({apps/infra/{argocd,longhorn}/**,apps/data/{postgresql,valkey}/**})",
  "local>example-org/renovate:ci-components"
]
```

Digest, pin and lock-file updates have no release date, so they carry no
soak; the MR pipeline is their only check. pre-commit hooks, the searxng
image, regex and lock-file maintenance update on the Monday run only.

### What an MR tells you

- Core MRs carry `lane::core`.
- `manual-merge` means Renovate will not merge it. These MRs are assigned to
  you when they open, and their description starts with **Needs a manual
  merge**.
- Every other MR says **Merges itself**: Renovate merges it on its next run
  once the pipeline is green. It is assigned to you only if the pipeline
  fails (`assignAutomerge: false`), and keeps that assignee if a later
  pipeline passes and Renovate merges it.
- No MR opens while its update is still soaking
  (`internalChecksFilter: strict`). Waiting updates are listed on the
  repo's Dependency Dashboard under "Pending Status Checks", so the
  `renovate/stability-days` status on an open MR is already green. Ticking
  such a checkbox opens the MR early, with that status pending: do not
  merge it by hand until it turns green, and do not push to the branch
  (the new head commit has no status).
- Security fixes (OSV) open at once without a soak and carry the `security`
  label; they follow the lane's merge rule for their update type.

`make lanes` fails when a `manual-merge` label disagrees with the automerge.

### Rules that hold in both lanes

- Renovate merges on its own run, not GitLab (`platformAutomerge: false`):
  GitLab CE's "Pipelines must succeed" ignores Renovate's
  `renovate/stability-days` status, so a GitLab-side merge skips the soak.
- GHCR, Quay and Harbor (`registry.example.com`) publish no release dates,
  so their images and charts cannot be soaked
  (`minimumReleaseAgeBehaviour: timestamp-optional`); their MR opens at
  once. Harbor artifacts are built here, after their own MR pipeline.
- `homelab/ci-components` includes: only a new major opens an MR, and it is
  a manual merge in every repo (`ci-components.json`).
- A repo's own `minimumReleaseAge` or `automerge` rules come after the lanes
  and win, so a repo keeps none, except in proxmox-infra: `hashicorp/vault`
  waits for approval on the Dependency Dashboard, and `pihole-updatelists`
  (git refs, no release date) and Komodo (Core has no release date, and a
  soak would split Periphery from it) have no soak.

### After the merge

A lane says who merges. What the merge then deploys is up to the repo:

<!-- markdownlint-disable MD013 -->
| Repo | After a Renovate MR merges | You still do |
| --- | --- | --- |
| argo-apps | ArgoCD syncs the app (an app with `autoSync: false` in its `config.yaml` waits) | Nothing; ntfy alerts on OutOfSync |
| helm-charts | `publish:charts` pushes changed charts to Harbor; argo-apps gets the pin MR on the next run | Nothing |
| ci-components | A template change cuts a release (`auto-tag`, `release_paths`); a Dockerfile change rebuilds `ci-base`, which consumers pull on their next job | Nothing |
| portfolio-site | `deploy:site` deploys to Cloudflare Pages | Nothing |
| mcp-plugins | The merge is the release: clients with `autoUpdate` pick it up | `claude plugin update` on clients without it |
| proxmox-infra | Komodo redeploys `services/**` stacks (not vault); pihole and unbound images rebuild and redeploy; Semaphore rolls out the Komodo and monitoring agent pins on Sunday at 04:30 | `apply:tofu` for `terraform/**`; `make komodo-deploy STACK=vault`; Talos and Kubernetes upgrades |
| renovate | The next scheduled run uses the new preset or engine | Nothing |
<!-- markdownlint-enable MD013 -->

## CI validation

Every MR/main push touching the JSON configs runs `validate:renovate-config`
(`renovate-config-validator --strict` in the pinned engine image) plus the
`scan-secrets` component. A broken preset here would break dependency updates
for the entire estate — local pre-commit can be bypassed; this gate cannot.

## How the runner works

- **Autodiscover**: `--autodiscover-filter=homelab/*` finds every project the
  `RENOVATE_TOKEN` can see that already has a `renovate.json`.
  `--onboarding=false` means no onboarding PRs for un-configured projects.
- **Schedule**: the "Dependency updates" pipeline schedule on this project,
  daily at 05:00, 06:00 and 07:00 (cron `0 5-7 * * *`, Europe/Berlin). Renovate
  merges green automerge MRs itself, on a run: one pass opens an MR, a later
  one merges it, and an MR that turns green after 07:00 waits for the next
  morning. The `renovate` job matches the schedule by its description, so no
  other schedule starts a pass; kick the first run with the schedule's play
  button.
- **Engine pin**: `CI_RENOVATE_IMAGE` follows the engine's major tag, so
  minor and patch releases arrive without an MR; a new major is a manual MR.
- **Internal hosts**: `RENOVATE_HOST_RULES` grants `allowInternal` to
  `https://registry.example.com` and `https://source.example.com`. Both
  resolve to private (10/8) addresses, which Renovate treats as internal;
  `allowInternal` is global-only, so it lives here, not in a repo
  `renovate.json`.
- **Cache**: the whole `renovate/cache/` tree is persisted between runs so
  datasource lookups (GitHub tags/releases) stay warm.
- **Cache reset**: the repository cache keeps each repo's MR list. After
  deleting an MR or a `renovate/*` branch by hand, Renovate still finds the
  MR there, gets a 404, and aborts that repository as `repository-changed`
  (job exit 6) on every run. Fix: Build → Pipelines → New pipeline on
  `main`, set the `repository_cache` input to `reset`. That pass rebuilds
  the repository cache; the datasource cache stays warm. GitLab's "Clear runner
  caches" also works, but drops the datasource cache too.
- **Triggered pass**: a consumer's `run:renovate` job starts a pass over
  the one repo that pins what it just published, set in the
  `autodiscover_filter` input. proxmox-infra targets itself after a
  self-built image, helm-charts targets `homelab/argo-apps` after a chart.
  The bump then opens within minutes, not at the next scheduled pass.
- **Weekly summary**: `summary:weekly` runs on the "Weekly summary" schedule
  (Mondays 08:00, after the last pass; matched by its description) and sends one
  message to the ntfy topic `ci`: open MRs with their age, dashboard updates
  that need a person, firing alerts, failed pipelines and schedules, backup
  ages, certificate expiry and credentials to renew by hand.
  `make summary` prints it without sending.

## Secrets

No CI/CD variables. The `renovate` job reads HashiCorp Vault
`kv/ci/renovate` at start (`scripts/vault-env.mjs`, an `id_tokens` login as
role `ci-renovate`) and exports:

- **`token`** → `RENOVATE_TOKEN`: the `renovate` group access token
  (Developer; scopes `api`, `read_user`, `write_repository`). Lets the bot
  read and update every `homelab/*` repo.
- **`github_com_token`** → `GITHUB_COM_TOKEN`: github.com read-only PAT.
  Raises the API limit from 60/hr to 5000/hr for datasource and changelog
  lookups.
- **`docker_hub_username`** / **`docker_hub_token`**: prepended to
  `RENOVATE_HOST_RULES` as the `docker.io` rule, against anonymous pull-rate
  limits.
- **`ghcr_token`**: github.com classic PAT with only `read:packages`,
  prepended to `RENOVATE_HOST_RULES` as the `ghcr.io` rule (username
  `USERNAME`, as Renovate itself sets it on GitHub). Renovate adds that rule
  by itself only on the GitHub platform. Without it `ghcr.io` lookups are
  anonymous, and a 429 on one aborts that repository's whole pass
  (`external-host-error`).

## Post-upgrade commands

`postUpgradeTasks` defined in a repo's own `renovate.json` (proxmox-infra's
SHA256 refresh, argo-apps' vendored-chart refresh, helm-charts' `appVersion`
bump) run only because this runner
allow-lists them bot-side via `RENOVATE_ALLOWED_COMMANDS`. The allow-list is a
trusted setting that must live here, not in repo config.

## Troubleshooting

- **Job stuck pending**: the runner only serves `docker`-tagged jobs; this
  project's `default.tags: [docker]` handles that. A new project without the tag
  would hang.
- **A repo isn't being updated**: confirm it has a `renovate.json` extending
  `local>example-org/renovate`, and that the `renovate` group token can see it.
- **Verbose logs**: read the debug NDJSON artifact the upstream template
  writes for every run, or run `make lanes REPOS=homelab/<repo>` locally,
  which keeps its debug log in `.cache/lanes/dry-run.ndjson`.
- **Preview a config change**: `make lanes-local DIR=../<repo>` (see
  Develop); nothing reaches GitLab.

## Develop

```bash
make setup        # pre-commit hooks
make lint         # every pre-commit hook on the whole repo
make test         # the script tests
make validate     # every preset through renovate-config-validator --strict
make lanes REPOS="homelab/argo-apps"   # lane report of repos as on GitLab
make lanes-local DIR=../argo-apps      # same for a working tree + these presets
```

The validator proves a preset parses, not what it does. `make lanes` runs a
read-only lookup dry run (`--dry-run=lookup`) with the engine version CI uses
and resolves every dependency through the engine's own package rules:
`.cache/lanes/lanes.tsv` lists file, dependency, update type, lane, soak,
automerge, the effective automerge (an automerge whose soak needs a
release date the registry does not publish never happens) and the
`manual-merge` label, and the run fails when a label disagrees with its
automerge. `make lanes-local` does the same for a checkout's working
tree, uncommitted changes included, with this checkout's presets served
over loopback HTTP, so a preset and a repo's `renovate.json` can be proven
together before either is committed. Both use your `glab` login (and
`gh`, if present); no token is printed.

## License

MIT, see [LICENSE](LICENSE).
