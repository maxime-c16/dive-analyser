# Local CI

GitHub is the authoritative correctness gate. The pre-push hook runs `fast`
by default so the developer does not wait for the same suites twice. Opt in
to changed-component local checks with `DIVE_CI_LOCAL_FULL=1`, or choose tiers
with `DIVE_CI_TIERS`. Clean-tree, pushed-commit and missing-gate guards remain.

Hosted CI (`.github/workflows/ci.yml`) starts every check at once on its own
runner with `ci/gate.sh --tier <name>`. Each job reads the PR's diff against
master (`ci/select-tiers.py --job`) and ends at once, green, when the diff does
not need it. PostgreSQL is a throwaway container. A final check named `gate`
rejects any failed, cancelled or missing job. Docs and release-note-only changes
still produce it. Unknown paths and changes to CI/workflows select all checks,
and so does every push to master: that run proves the commit a deploy ships.
Superseded PR runs are cancelled. OpenCode review has a 15-minute timeout, and
`gate` does not wait for it. Its green action status means execution completed,
not that the comment verdict is APPROVE; findings remain reviewable.

Local/deployment gates stay sequential and use a shared lock: they can run on
the small server alongside production. Per-tier logs and Python JUnit
reports are retained as Actions artifacts for seven days, for failures and for
every run on master.

```bash
ci/install-hooks.sh      # install/update the shared Git pre-push hook
ci/gate.sh               # all correctness checks (no image builds)
ci/gate.sh fast          # cheapest checks only, including the Python lint
ci/gate.sh frontend      # frontend tests + TypeScript + production bundle
ci/gate.sh playback      # clip player in desktop + iPhone WebKit (needs ffmpeg)
ci/gate.sh backend       # API/service tests against isolated SQLite
ci/gate.sh agent         # portable Mac-agent logic on Linux
ci/gate.sh images        # parse both nginx configs + build production images
CALENDAR_TEST_DATABASE_URL=postgresql://.../calendar_test_ci ci/postgres.sh
ci/gate.sh all           # correctness checks + images
```

## Speed

The goal: `gate` answers within a minute of a push.

- **`gate` watches the other jobs** (`ci/watch-jobs.py`) instead of waiting for a
  runner after them.
- **The player specs do not hold up a merge, but they do hold up the deploy.** They need a
  real Mac, and GitHub's need half a minute to start WebKit for the first time:
  the `playback` checks end 60 to 100 s after the push. `gate` does not wait for them;
  `ci/ship.sh` refuses a commit where they are red or unfinished
  (`ci/gate-proof.py`). Look at them before you merge a player change.
- **Start-up is most of a job.** Python packages come from `uv`, `node_modules`
  from a cache, what the Macs need from one cached disk image. TypeScript
  keeps its last result, and checks again only what changed.
- **Suites are split by measured time** (`ci/shard.py`, `ci/timings.json`).
  `DIVE_CI_PART=2/5` runs one part. A file without a timing gets a guess, so new
  tests always run. After adding slow tests, download the logs of a green
  master run and refresh: `gh run download <id> -D logs && ci/shard.py --learn logs`.
- **Backend tests share one import** (`ci/pytest_fork.py`): the app is imported
  once, then forked workers (`DIVE_CI_WORKERS`) take tests from a queue,
  the slowest first. A worker that dies fails the run. `DIVE_CI_FRESH=1` gives every test its own
  process, which shows the tests that only pass after another one.
- **Schemas are copied, not rebuilt** (`backend/tests/fast_setup.py`): a SQLite
  snapshot, and a PostgreSQL template database.
- **The player specs** open a page built once, by the `bundle` job
  (`frontend/vite.playback.config.ts`), and look at the player ten times a
  second. `ci/select-tiers.py` follows that page's imports: they run only when one
  of those files, the specs or the frontend's configuration changed, and not
  again in a pull request where they passed on the same sources. Hosted Macs get
  one retry; a spec that needed it is listed as "flaky" in the job's log.

Keep in mind when adding checks: a new tier is a new matrix line, not a step in
an existing one, nothing runs before the matrix, and `JOBS` in the workflow counts
them all. GitHub runs 20 jobs at once
for this account, 5 of them on Macs: the workflow uses exactly those.

## Python lint

`fast` runs ruff (pinned in `ci/requirements-lint.txt`) with the rules in
`ruff.toml`: undefined names, unused imports and variables, mutable defaults,
`pytest.raises(Exception)` and loop-variable closures. Every rule stays at
zero: the gate runs with `--ignore-noqa`, so a `noqa` comment cannot hide a
violation, and one that suppresses nothing fails too. Write side-effect
imports as `importlib.import_module(...)` calls.

## What the app needs tested

| Area | Checks |
| --- | --- |
| Dive ingestion | Caption parsing, two-phase scores, API-key auth, retry/idempotency, sync-to-analytics flow |
| Analytics | Formula DD, execution kept separate from difficulty, diver/session scoping, training periods and personal values |
| Competitions | Persisted event lifecycle, judge panels, round/event standings and CSV/JSON exports |
| Access and playback | Session login/revocation, ownership isolation, media revisions, presigned playback and fallback behavior |
| Media ingestion | Content addressing, queue/retry state, source-vault safety, storage capacity and migration guards |
| UI | Routing, filters/URL state, sync status, library/recall, clip viewer and video player; production build |
| Gate itself | Push range selection, missing gate, dirty/different pushed tree, malformed/crashed/incomplete test reports |

The backend suite has **no allowed-failure baseline**. Every failing test or
fixture blocks the push. Structured results also reject incomplete runs and
stale reports. Async tests execute with pytest-asyncio auto mode; an async test
silently skipped because its plugin is missing is an error.

The stale competition and DD tests now exercise current persisted services and
formula-backed DD instead of removed APIs and seeded compatibility values.
The old simulated E2E suite was replaced with a real API sync/retry/analytics
flow. Runtime audit logs remain ignored by Git.

## Push selection and reproducibility

Hosted path selection lives in `ci/select-tiers.py`, also used by opted-in
local checks. Docs and JSON release notes need only `fast`; frontend changes
add frontend (and playback when they can reach the player), backend/layer2 changes add backend and PostgreSQL, Mac-agent
changes add agent. Compose/nginx changes add image/proxy checks and dependent
suites. Dependency/Dockerfile changes build images. CI/workflow/unknown code
changes select all tiers. A note JSON under `backend/release-notes/` does not
by itself select the backend suite.

PostgreSQL checks execute the production activity UNION builder, apply all five
calendar migrations twice, compare SQL schema/model constraints, and exercise
real row-lock/idempotency/outbox races. They require a disposable PostgreSQL
`calendar_test_*` database and never use the application DB. Opted-in local
pushes omit this tier unless its explicit URL is set. This is targeted coverage,
not proof of every historical migration or a production rollout.

The hook examines all commits introduced by a new branch, not just its tip.
Existing refs use the old/new tree diff, including force pushes. Unknown ranges
run all local tiers when `DIVE_CI_LOCAL_FULL=1`; the default remains `fast`. Deleting a ref needs no tests. Filenames are read with NUL
separators. Annotated tags are peeled to their commit before checking HEAD. A push must
match HEAD in a clean worktree so checks test the actual
pushed code. The hook blocks if its gate is absent.

Hooks are shared by all worktrees. Install this hook after merging `ci/` into
branches you push from; other branches without `ci/` will be blocked. The
installer preserves unrelated hooks and uses atomic replacement. Uninstall
moves the managed hook aside rather than deleting it.

`ci/python.sh backend|agent <python arguments>` runs one test file, or anything
else, in these environments. A second local gate waits up to 15 minutes for the
first (`DIVE_CI_LOCK_WAIT` in seconds, 0 to refuse).

Python dependencies live in separate backend/agent venvs keyed by requirements
content and interpreter identity. Changing or removing dependencies creates a
fresh environment; switching back reuses the matching cache. Agent tests
use their own compatible HTTPX dependency without installing native osxphotos.
Frontend installs use `npm ci`; cache stamps live inside that worktree's
node_modules and cover both manifests plus the Node version. Caches/logs are
under `~/.cache/dive-ci/` (`DIVE_CI_CACHE` overrides this).

## Explicitly outside the default gate

- Wall-clock performance/load tests (including WebSocket timing variants): run separately on a quiet box with
  `pytest tests/test_performance_sync.py tests/test_load_concurrent.py tests/test_websocket_sync.py -m performance --asyncio-mode=auto`.
- Layer-2 live database probes: opt in with `DB_TEST=1`; they use Docker and
  host data. The local gate forces `DB_TEST=0` and never probes production.
- Real Photos-library access: portable tests use readers/fakes and a Linux
  native import boundary that raises if accessed. Catalog and media-safety
  tests are included; actual Photos integration still needs the Mac.
- Browser E2E: the existing Playwright configuration requires a live deployment
  and credentials. Unit tests and the API flow remain isolated.
- ML/research experiments: need media, model weights, and heavier dependencies.
- ESLint: not installed or configured; TypeScript and build checks provide
  the current static frontend gate.

These exclusions describe integration/resource boundaries, not exceptions for
known failing tests. The unused root Dockerfile still gets a static warning;
`images` builds `frontend/Dockerfile.deploy` and `backend/Dockerfile`.

Escape hatches are explicit and printed: `DIVE_CI_SKIP=1 git push` bypasses the
hook; `DIVE_CI_TIERS='fast' git push` overrides tier selection. Increase a
command timeout with `DIVE_CI_TIMEOUT` (seconds), or override `NODE_OPTIONS`
when running on a larger machine.

## Deploys

Deploy only through `ci/ship.sh` (`status | server | mac | all`, `--dry-run`
first). It ships exact commits from GitHub `origin/master`, checks the commit
out in the live server dir, and calls `ci/deploy.sh`, which runs the
`fast frontend` gate (skipped when `ci/gate-proof.py` shows GitHub's `gate`
and player specs already passed on the identical tree), builds SHA-labelled images for the
side(s) that changed, swaps containers, reloads
both nginx proxies, health-checks (LAN and public Funnel) and rolls back on
failure. Rules, hosts and rollback: `docs/REPO_WORKFLOW.md`.

## Validation on this box (2026-10-04)

- Backend: **685 passed**, 6 explicit live-DB skips, 23 performance tests
  deselected; zero failures/errors.
- Agent: **272 passed**, including catalog and media safety; zero skips/failures.
- Frontend: **126 passed** across 11 test files; TypeScript/Vite production build passed.
- Gate/hook regression suite: **14 passed**; source syntax and whitespace checks passed.

The updated shared pre-push hook is installed and verified against `ci/pre-push`.
Its push-range and clean-tree checks are active. Worktrees on branches without
`ci/` must merge these files before pushing; missing gates now block pushes.

## Merge protection and deployment

Use `gate` as the single required GitHub Actions status check on `master`.
Do not require individual matrix jobs: they are intentionally skipped for
unrelated changes. Requiring an up-to-date branch is a separate policy choice,
not needed to enforce the latest-head gate.

The deployment still performs its environment-specific health checks, proxy
reload, rollback and frontend validation. It reuses GitHub's gate result only
with provenance: the deployed commit's tree must be identical to a commit whose
`gate` and `playback` checks passed (`ci/gate-proof.py`). Without that proof the
server runs its own gate; it first waits up to 5 minutes for a CI run still under
way on that commit. The server cannot run the player specs: red or unfinished
`playback` checks stop the deploy (`--server-gate` overrides). Reusing tested build *artifacts* (images built in Actions and
pulled by the server) is still deferred. No application deploy or manual SQL is needed for this CI-only change.
