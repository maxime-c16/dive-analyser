# Repo, sync & deploy workflow

**Read this before touching git, pushing, or deploying.** It applies to humans
and agents alike, on every machine in the fleet.

## The rules

1. **GitHub is the single source of truth.**
   `https://github.com/maxime-c16/dive-analyser`, default branch `master`.
   Every checkout's `origin` points at GitHub. No machine pushes to or pulls
   from another machine.
2. **Work on a branch, merge through a PR, deploy from `master`.**
   `ci/ship.sh` refuses to deploy a commit that is not on `origin/master`
   unless you pass `--allow-unmerged`.
3. **Never edit, commit, or run `git checkout` in the live directories.**
   - Server: `deb-serv:~/dive-analyser` is what docker-compose runs. It sits on
     a *detached HEAD* at the deployed commit, and only `ci/ship.sh` changes it.
   - Mac: `/Users/Shared/services/data/diveanalyzer/code` is what the agent
     runs. It isn't a git repo, and only `ci/ship.sh mac` changes it.
4. **Deploy with `ci/ship.sh`**, never by hand (`git pull` in the live dir,
   copying files, `docker build` ...).
5. **Never put data in git.** That includes media, `runs/`, model weights,
   `.env` files and Photos exports. `.gitignore` covers the known paths. If
   you create a new data directory, add it there.
6. **Don't use bare `git stash` / `git stash pop`.** Worktrees share one stash
   stack. Make a WIP commit on your branch instead.

## Machines

| Machine | ssh alias | Role | Checkouts |
|---|---|---|---|
| MacBook Air (`macbook-air-de-maxime4`) | — | Main dev machine | `~/.perso/t3/dive-analyser` + t3 worktrees under `~/.t3/worktrees/dive-analyser/` |
| `deb-serv` 192.168.1.57, user `mcauchy` | `diveanalyzer-server` | App host: Postgres, FastAPI, frontend, nginx (6090/6443), Tailscale Funnel proxy (6091) | **live:** `~/dive-analyser` · dev worktrees: `~/.t3/worktrees/dive-analyser/*`, `~/dive-analyser-worktrees/*` |
| `mac-server` 192.168.1.19, user `divesensei` (`mac-media-01`) | `diveanalyzer-mac` | Media worker: Photos ingest, posters/proxies, source vault | **live:** `/Users/Shared/services/data/diveanalyzer/code` · no dev clone yet (see below) |
| `qwokka-runner` (MacBook Pro M1, never sleeps) | `qwokka-runner-ts` | Long jobs, sent from the MacBook with `tools/on-runner.sh`. No production credentials there | none: each job gets a copy under `~/dive-jobs/` |

The ssh aliases are defined in `~/.ssh/config` on the MacBook Air (key
`~/.ssh/qwokka`). `ci/ship.sh` uses them. You can override them with
`DIVE_SERVER_SSH` / `DIVE_MAC_SSH`.

## Day-to-day

### Start a change (any machine)

```bash
git fetch origin
git worktree add ../dive-analyser-worktrees/<topic> -b <topic> origin/master
cd ../dive-analyser-worktrees/<topic>
```

On the server, create worktrees from `~/dive-analyser` (they share its
`.git`). Don't edit `~/dive-analyser` itself. t3 creates its own worktrees
under `~/.t3/worktrees/`, which is fine.

### Finish a change

```bash
git push -u origin <topic>          # pre-push hook runs ci/gate.sh if installed
gh pr create --fill                 # then merge on GitHub
```

Other machines pick the change up with `git fetch origin`. Nothing else needs
syncing: no mirrors, no copying.

### Deploy

```bash
ci/ship.sh status                   # what runs where vs origin/master
ci/ship.sh server --dry-run         # plan + warnings, changes nothing
ci/ship.sh server                   # app stack on deb-serv
ci/ship.sh proxy --dry-run          # validate public proxy signing configuration
ci/ship.sh proxy                    # recreate public proxy with protected signing key
ci/ship.sh mac                      # media agent on mac-media-01
ci/ship.sh all                      # server, then mac (mac skipped if server fails)
```

Run it from any checkout that can fetch GitHub: the MacBook Air or
`deb-serv`. It can't run on the Mac worker until that machine has GitHub
credentials (see below).

User-visible PRs include a small immutable note in `backend/release-notes/`.
`ship.sh server --dry-run` previews eligible notes; successful deployment
publishes the catalog automatically after health checks, using the running
service SHA labels. The app groups updates into a dismissible hint with a
24-hour cooldown and keeps a manual history. Schema, partial deployments,
rollback, and internal-only PRs: `docs/RELEASE_NOTES.md`.

**Continuous deployment** is available but opt-in: native auto-merge + the
release workflow tag each merge `vX.Y.Z`, and `ops/auto-deploy.sh` (cron on
`deb-serv`) pulls and ships it via `ci/ship.sh server`, reusing the same
`deploy.lock`. The catalog now carries a `version` shown in "What's new".
Full setup and rationale: `docs/CD.md`.

**Test before merging**: `ci/staging.sh up --ref pull/<N>/head --data schema`
runs the PR head on an isolated staging stack (same images pipeline,
schema-only DB for unmerged refs, ~0.8 GB while up). The nightly gate
(`ops/nightly-staging.sh`) plus an optional `DIVE_CD_WINDOW` batch merges
into a nightly release. Setup, memory budget and limits: `docs/STAGING.md`.

**Server deploy** (`ci/ship.sh server`):

1. Refuses if the live checkout has *any* local change or untracked file,
   or if its HEAD isn't on GitHub (that would lose work).
2. Takes a lock (`~/.cache/dive-ci/deploy.lock`), then
   `git checkout --detach <sha>` in `~/dive-analyser`.
3. Picks the scope: only the frontend if nothing outside `frontend/` changed
   since the running backend's commit, only the backend if `frontend/` and
   `docker-compose.yml` are unchanged since the running frontend's commit,
   otherwise both (`--full` forces both).
4. Runs that commit's `ci/deploy.sh`: gate (fast + frontend tiers; fast only
   for a backend-only deploy), build images tagged `sha-<sha>`, replace the
   backend and/or frontend containers **without downtime** (below), and
   health-check over HTTPS. The server gate is skipped when GitHub's required `gate`
   check and the player specs (`playback` checks) already passed on a commit with the *identical tree* (normally the
   merged PR's head, or master's own CI run, which it waits for when it is
   under way; see `ci/gate-proof.py`). If the tree differs, the check
   is missing or red, or GitHub can't be reached, the server runs the gate as
   before. `--server-gate` forces it. When the player specs are red or
   unfinished, nothing is deployed: `gate` does not wait for them, and the
   server has no Mac to run them.
5. If anything fails, it restores the previous checkout. If the failure came
   after the containers were swapped, it also restores the previous images
   and replaces the backend again: the backend bind-mounts `./backend`, so
   source and image have to roll back together. A gate or build failure
   restarts nothing.

**Zero-downtime replacement** (`ci/rollout.sh`, called by `ci/deploy.sh`).
For each service (backend, then frontend):

1. Start a temporary twin `dive-analyser-<service>-bridge-<time>` from the new
   image (same config, no published port, no `backend`/`frontend` alias).
2. Once it answers from inside, point both nginx front doors at it and
   reload them. A reload is graceful, so requests already in flight finish.
3. Recreate the real container (`stop_grace_period` lets the old one finish
   its requests). The twin serves meanwhile.
4. Once the new container answers, point the front doors back at the
   service name and stop the twin gracefully.

The front doors read their server lines from `/etc/nginx/upstreams/*.conf`.
`nginx/upstreams-entrypoint.sh` resets those files to the service names at
every proxy start, so a restarted proxy never points at a twin. A twin that
never answers is removed, and the old container never stops. With less than
~900 MB free memory, the script replaces the backend in place, the old way
(`DIVE_ROLLOUT_MIN_AVAIL_KB`). A deploy takes ~30 s longer, because the
backend boots twice. Twins left behind by a killed deploy show up in
`ci/ship.sh status`, and the next deploy removes them.

What a deploy still can't hide: SQL migrations must keep working with the
previous code, since old and new versions overlap for a few seconds. Open
WebSockets and single uploads longer than 20 s on the old backend get cut
when it stops. Old tabs keep loading their lazy chunks, because each
frontend container copies its hashed `assets/` into the `frontend_assets`
volume (`frontend/keep-assets.sh`, 30-day retention), and the rollout copies
the running release's assets there before the twin takes traffic.
6. Appends a line to `~/.cache/dive-ci/deploys.log`.

**Mac deploy** (`ci/ship.sh mac`):

1. Streams `git archive <sha> mac-agent` to the Mac over ssh. The Mac
   doesn't need GitHub access for this.
2. Backs up the current `code/` dir to
   `/Users/Shared/services/data/diveanalyzer/releases/code-backup-*.tgz`
   (keeps the last 5).
3. Syncs `mac-agent/src/` exactly and updates the top-level files. Leaves
   `logs/` and old local backups alone. Reinstalls dependencies only if
   `requirements.txt` changed.
4. Restarts the `com.diveanalyzer.agent` LaunchAgent and checks that the pid
   stays stable for 20 s. If not, it restores the backup and restarts again.
5. Writes `code/.deployed-sha` and appends to `releases/deploys.log`.

### Not automatic: `ship.sh` warns, you act

| Changed path | Action needed after a server deploy |
|---|---|
| `backend/migrations/*.sql` | Apply by hand against Postgres. There's no migration runner. |
| `docker-compose.yml`, `nginx/` | LAN front door: `docker-compose up -d --force-recreate nginx`. A reload is not enough: its config files are single-file mounts, which keep the old file after `git checkout`. The public proxy follows automatically (next row). |
| `ops/tailscale/`, `nginx/njs`, signing or upstream entrypoints | Nothing to do. The server deploy recreates the public proxy only when one of its mounted files or its signing key changed (a short cut on the public URL); otherwise it keeps running. For a separate recreation: `ci/ship.sh proxy --dry-run`, then `ci/ship.sh proxy`. |
| `mac-agent/` | `ci/ship.sh mac` |
| `ops/*.sh` | Nothing to do. Cron runs them from `~/dive-analyser`, so the server deploy updates them. |

### Rollback

Deploy the previous commit. It's still on `master`, so no extra flags:

```bash
ci/ship.sh status                       # or: ssh diveanalyzer-server tail ~/.cache/dive-ci/deploys.log
ci/ship.sh server --ref <previous-sha>
ci/ship.sh mac    --ref <previous-sha>
```

## Working on the Mac worker

The Mac has no working clone yet, and no GitHub credentials (the repo is
**private**). To work there, set up access once and clone fresh:

```bash
gh auth login                      # or add an SSH key to GitHub
git clone https://github.com/maxime-c16/dive-analyser.git ~/src/dive-analyser
```

(`~/dive-analyser` on the Mac is a legacy *bare* mirror of the server, not a
working copy. Don't use it.) Never edit
`/Users/Shared/services/data/diveanalyzer/code` directly.

`mac-agent/install.sh` and `mac-agent/upgrade.sh` target `~/.diveanalyzer`
(a personal install). They aren't used for `mac-media-01`, which lives under
`/Users/Shared/services/...`. Use `ci/ship.sh mac`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `live dir has local changes` | Someone edited the live checkout. Move the work to a worktree: tracked edits → commit on a branch there; untracked data → somewhere outside the repo or `.gitignore`. Then `git checkout -- . && git clean` *only what you moved*. |
| `another deploy holds ... deploy.lock` | `ci/staging.sh status` says whether a staging run holds it; `ci/staging.sh unlock` clears it if that run died. Otherwise check no deploy is running (`ps`), then `rmdir` the lock. |
| `is not on origin/master` | Merge the PR, or `--allow-unmerged` for a deliberate branch deploy. |
| `this host cannot reach GitHub` | Server: `gh auth status`. Mac: no credentials, so run `ship.sh` from the laptop. |
| Gate fails with `npm ci` `EACCES` in `frontend/node_modules` | Files left root-owned by an old dev container: `sudo chown -R mcauchy:mcauchy ~/dive-analyser/frontend/node_modules` (fixed once on 2026-10-04). |
| `ship.sh status` shows image sha `unlabeled` | The image was built before `ci/deploy.sh` existed. The next deploy labels it. |

## Legacy: do not use

These came from the pre-GitHub era. They're kept only as backups:

- Mac bare repos: `~/dive-analyser` (mirror of the server) and
  `/Users/Shared/services/data/diveanalyzer-source-backups/dive-analyser-2026-09-05.git`
  (+ `sanitized-current.bundle`).
- MacBook Air `~/.perso/diveanalyzer-perception(.git)` and `~/.perso/diveanalyzer`.
- Branch `uiux-overhaul-pro-app`. It was the old "canonical" branch; `master`
  has superseded it.

## One-time migration (2026-10-04)

Already done. Recorded here so the state of each host can be explained:

- Server `~/dive-analyser`: remote `github` renamed to `origin`, and
  `mac-mirror` removed. Month-old untracked leftovers (landmark-pilot scripts,
  `D5_ANNOTATION_BATCH/frames`, two `runs/` dirs) moved to
  `~/dive-analyser-archive/live-dir-leftovers-2026-10-04/`. Five tracked files
  that had been deleted in the working tree were restored. `ops/tailscale/`
  (live Funnel proxy config) was committed to git.
- Mac: nothing changed. Its git copies are legacy bare mirrors, all of whose
  commits are on GitHub.
- Verified before migrating: every commit on the server and the Mac was
  already on GitHub except local branch `hurdle-identity-v2` (1 commit), which
  was pushed.

### Browser video uploads

The backend needs `ffmpeg`/`ffprobe` (included in its image) and a dedicated
B2 credential with write/read access to the selected media bucket:
`B2_UPLOAD_KEY_ID`, `B2_UPLOAD_KEY_SECRET`, `B2_UPLOAD_REGION`, optional
`B2_UPLOAD_ENDPOINT_URL`, and `B2_UPLOAD_ENVIRONMENT=prod` in production
(default: `dev`). Keep these in the deployment environment, never in Git.
On the server, store these values in `~/.config/diveanalyzer/browser-upload.env`
with mode `600`. `ci/ship.sh server` loads this file for deployment and rollback,
so secrets stay outside the live checkout. The existing playback credential remains read-only. Browser imports fail
without publishing a dive if B2 upload or full-byte verification fails.
Originals are registered in the existing media backbone; pinned local
originals, H.264 previews and posters live in the persistent media-cache volume.
Each clip is capped at 1 GB. No SQL migration is required.

### Deposit batches ("Récupérer mes plongeons")

Clips deposited for another account stay private + pending until the owner
accepts them. The deploy that ships this feature needs
`backend/migrations/add_deposit_batches.sql`:

0. **Before** `ci/ship.sh server`, apply the SQL by hand against Postgres
   (idempotent; the new backend reads the added tables and columns, so
   deploying first fails requests until it is applied). Backward compatible:
   the previous backend keeps working with the migrated schema.
   Admin confirmation for auto-ingested clips additionally needs
   `backend/migrations/add_batch_email_hold.sql` (same rule: before the deploy).
   With `INGEST_DEPOSITOR_EMAIL` set, every machine-ingested session for another
   owner parks one outbox row per diver as `held`; Administration > Emails
   shows one card per diver and recipient (all their sessions together) with
   Send / Send all / Skip, and cron then sends **one email per diver and
   recipient** covering every confirmed session. Its link signs the recipient
   in and accepts that diver's pending clips from the sessions confirmed for
   them (never a held or skipped one), deposited up to the email (no SQL
   migration: the claim token stores `batch_id = '*'`). A clip added to a
   session after its email reopens that session's row (held again), so it
   gets its own confirmed email.
   Admin browser deposits on behalf of someone are explicit, so they skip the hold.
1. `~/.config/diveanalyzer/email.env` (mode `600`, same pattern as
   `browser-upload.env`): `INGEST_DEPOSITOR_EMAIL` (operator account credited
   for mac-agent ingestion), `SMTP_HOST/PORT/USER/PASSWORD` (free Gmail SMTP
   maintainer account, 2FA + app password), `EMAIL_FROM`, `APP_PUBLIC_URL`
   (absolute public URL for email buttons), optional
   `BATCH_EMAIL_DELAY_MINUTES` (default 45). Sourced by `ci/ship.sh server`
   for the backend container and by `ops/send-batch-emails.sh` for cron.
   Empty `SMTP_HOST` disables sending (outbox stays pending, inbox + push
   unaffected).
2. Cron on deb-serv (runs from `~/dive-analyser`, like the other `ops/*.sh`):
   `*/15 * * * * /home/mcauchy/dive-analyser/ops/send-batch-emails.sh`.

### Calendar pilot (default off)

Calendar needs all four `add_calendar_*.sql` migrations in order **before**
the dependent backend, private persistent source/artifact storage, and an
explicitly installed/healthy alerts timer. `ship.sh` does not install the timer
or import club data. Server deployments and rollback source
`~/.config/diveanalyzer/calendar.env` (0600) for the existing `CALENDAR_ENABLED`
flag; Compose defaults false. A same-SHA activation requires `--force`
(dry-run first). Enabling is global to authenticated app users, while event
visibility remains authorization-filtered. The preparation release note is
admin-only and does not prove worker installation.

Review [pilot gates](design/calendar/PILOT_RELEASE_CHECKLIST.md) and
[exact rollout/backout commands](design/calendar/PILOT_ROLLOUT.md) before
activation. Keep the additive schema/data on app rollback; disable the timer
and feature first. No Mac service is required.

### Evaluation media rollout

See [the media playback runbook](MEDIA_PLAYBACK.md) for measurements, worker
concurrency, DNS validation, staged rollout, and rollback.

### Meet results

Apply `backend/migrations/add_meet_results.sql` **after** the calendar
migrations and **before** deploying the backend that ships it (additive,
idempotent). Without it, `/calendar/events/{id}/results` answers 503 and the
rest of the calendar is unaffected. No flag beyond `CALENDAR_ENABLED`, no
worker, no Mac service. The backend image gains `pypdf` (pure Python).

### Club open-training windows

Apply `backend/migrations/add_calendar_open_training.sql` **after** the
calendar migrations and **before** deploying the backend that ships it
(additive, idempotent). Without it, `/calendar/clubs/{id}/training-openings`
and `/calendar/events/{id}/training-openings` answer 503 and the rest of the
calendar keeps working unchanged. No flag beyond `CALENDAR_ENABLED`, no
worker, no nginx/proxy change, and no Mac service. Keep the additive table on
app rollback.

### Photos mirror (default off)

Apply `backend/migrations/add_photos_mirror_imports.sql` **before**
`ci/ship.sh server` (additive, idempotent; keep the table on rollback, because
it is what stops sync from turning a Photos copy into a second dive). Then
`ci/ship.sh mac`. The Mac feature stays `off` until `photos_mirror.mode` is
set in its `config.yaml`; follow [the runbook](PHOTOS_MIRROR.md).
Shared album targets also need `backend/migrations/add_photos_mirror_targets.sql`
**before** the server that ships them (additive, idempotent; the previous
backend keeps working on the migrated table).

### Save my dives to Photos

Apply `backend/migrations/add_photos_autosave.sql` **before** deploying the
backend (additive, idempotent). The setting is on by default: the first run
gives every existing account a row starting at migration time, so older clips
are never queued; new accounts start at their creation; a re-run backfills
nothing. Without the migration the setting reads as unavailable and Shortcut
links answer 404.

The iPhone Shortcut has no session, so the public Funnel proxy needs the
`/api/v1/photos-autosave/shortcut/` and `/shortcuts/` exceptions in
`ops/tailscale/nginx.conf`; the server deploy recreates that proxy. This
change also edits `nginx/`, so recreate the LAN front door once after the
deploy (see the table above). Then run `python3 ops/tailscale/check_guest_routes.py https://dive-analyser.tail32dd14.ts.net`
(404 for an unknown link, 200 for the Shortcut file). No flag, worker or Mac
service.

Personal links carry their secret in the URL path (`…/shortcut/dph_…`):
both nginx configs keep that prefix out of the access log (by original URI,
so X-Accel-served clips too) and the error log, and the backend redacts it
from uvicorn's access log and the slow-request log. Each link only reads and acknowledges
its owner's pending clips. The signed file is
`frontend/public/shortcuts/Dive Analyser Photos.shortcut`; to change it, edit
`frontend/scripts/build-photos-shortcut.py`, then rebuild and sign it on a Mac
(commands in the script). Keep the tables on rollback.

### Clip triage telemetry

Apply `backend/migrations/add_clip_triage_events.sql` **before** deploying the
backend that records triage events (additive, idempotent). Without it the
events endpoint drops events with a warning and triage keeps working. No Mac
service or worker is required. Event schema and queries:
[triage telemetry](TRIAGE_TELEMETRY.md).

### Personal dive series

Apply `backend/migrations/add_dive_series.sql` **before** deploying the
backend and frontend for this feature. Startup does not create this table.
The calendar schema is optional for standalone sheets. No Mac service or
worker is required. Details: [series implementation](design/series/IMPLEMENTATION.md).

### Opt-in Photos cleanup

Post-ingest cleanup needs both the backend eligibility endpoint and the Mac
worker, plus explicit UI grants/Keychain setup for unattended operation. Keep
cleanup off during deployment; use dry-run first. No SQL migration is needed.
See [setup, activation and rollback](PHOTOS_CLEANUP_PERMISSIONS.md). Optional
automation dependencies and permissions are not installed by `ship.sh`.

### Notification unread index (2026-11)

Apply `backend/migrations/add_notifications_unread_index.sql` **before** the
deploy that ships it (additive partial index on the unread keyset probes;
`CREATE INDEX CONCURRENTLY` — a single-statement psql call, no BEGIN/COMMIT
wrapper; idempotent). The previous backend keeps working with or without it.
Details: docs/audits/ux-fixes/feedback-reliability.md.

### Technique history

Apply `backend/migrations/add_technique_history.sql` **before** deploying the
backend and frontend for this feature (the new backend selects
`dives.history_occurred_at`, which only the migration provides). The file is
additive and idempotent: it backfills the immutable occurrence key once from
the existing occurrence date, adds one context index, creates the private
history/preference tables, and installs an INSERT/UPDATE trigger so later
display-date edits cannot silently reorder history. No Mac service, nginx
change or automatic migration is required. On backout, restore the previous
images and keep all additive tables, keys, trigger and revision records.
Details: [implementation](design/TECHNIQUE_HISTORY_IMPLEMENTATION.md).

### Two-phase letters follow the score

Apply `backend/migrations/backfill_two_phase_composite_grade.sql` **after**
the backend deploy that ships it (idempotent; re-run it if Photos synced
two-phase dives between the deploy and the first run). It realigns stored
letters of two-phase dives with their 0–10 score. Rollback needs nothing: the
previous backend reads any letter. Contract: [SCORING.md](SCORING.md).

### Synchro participants

Apply `backend/migrations/add_dive_sync_pairs.sql` before deploying the backend.
The private review import is separate and defaults to dry-run. Deploy Mac after
backend for the new cleanup revision checks. See [rollout](SYNC_PARTICIPANTS.md).

### Shared sessions (default off)

Spec and implementation: [SHARED_SESSIONS.md](features/SHARED_SESSIONS.md).

1. **Before** `ci/ship.sh server`, apply in order
   `backend/migrations/add_session_videos.sql` (idempotent, additive; needs
   `add_dive_sharing.sql`), then `backend/migrations/add_shared_sessions_v2.sql`
   (adds the `AppUser` preference column the new backend selects even with the
   flag off), then `backend/migrations/add_session_calendar.sql` (additive
   only: new columns and partial identities; keeps legacy date uniqueness so
   the running backend's uploads keep working), and
   `backend/migrations/add_session_clip_triage.sql` (additive: detection runs,
   triage candidates, and GT match tables for session clip triage). The tables are
   migration-only: startup never creates them. Previous backends keep working
   with this schema.
2. **After** the new backend is verified, apply
   `backend/migrations/add_session_calendar_drop_legacy.sql` (drops the legacy
   global date uniqueness; same-date calendar sessions become possible). The
   previous backend's plain `ON CONFLICT (date)` upsert has no matching
   constraint past this point, so do not roll back to it afterwards — use a
   forward fix. Never apply this file before the deploy.
3. Create `~/.config/diveanalyzer/sessions.env` on deb-serv (mode `600`,
   loaded by `ci/ship.sh` for deploy and rollback, wired in
   `docker-compose.yml`):
   `SHARED_SESSIONS_ENABLED=true`, `SHARED_SESSIONS_OWNER_EMAIL` (Maxime's
   account), `SESSIONS_B2_KEY_ID` / `SESSIONS_B2_KEY_SECRET` (a **read-only**
   key — `listFiles`, `readFiles` — scoped to `diveanalyzer-sessions`; never
   the prefix-locked `B2_UPLOAD_*` media key), optional
   `SESSIONS_B2_REGION` (default `eu-central-003`), `SESSIONS_B2_EVENT_SECRET`
   (the rule's signing secret), `SESSIONS_TELEGRAM_BOT_TOKEN` /
   `SESSIONS_TELEGRAM_CHAT_ID` (same values as `/etc/dive-funnel-watchdog.env`;
   empty = no Telegram). `APP_PUBLIC_URL` (email.env) builds the links.
   A same-SHA activation needs `--force`.
4. Reload the Funnel proxy (new public route
   `/api/v1/session-videos/b2-events`):
   `ci/ship.sh proxy --dry-run`, then `ci/ship.sh proxy`,
   then `python3 ops/tailscale/check_guest_routes.py https://dive-analyser.tail32dd14.ts.net`.
5. In the B2 console, bucket `diveanalyzer-sessions` → Event Notifications →
   new rule: event types `b2:ObjectCreated:*` (Upload, MultipartUpload, Copy),
   prefix `inbox/`, target
   `https://dive-analyser.tail32dd14.ts.net/api/v1/session-videos/b2-events`,
   with an HMAC-SHA256 signing secret equal to `SESSIONS_B2_EVENT_SECRET`.
   Use “Test rule” (expects 200). Without the rule, the 10-minute
   reconciliation still ingests every upload.
6. No Mac service, no timer: the reconciliation runs inside the backend.
   Rollback: set `SHARED_SESSIONS_ENABLED=false` and redeploy with `--force`;
   keep the tables.

### Shared-session calendar

After the calendar and shared-session migrations, apply
`backend/migrations/add_session_calendar.sql` before updating backend and
frontend (expand phase: additive only, previous backend keeps working).
After the new backend is verified, apply
`backend/migrations/add_session_calendar_drop_legacy.sql`, which replaces
global session-date uniqueness with fallback-day uniqueness. It preserves
RSVP history and adds occurrence identity plus notification progress. No Mac
service or new timer/secrets are needed. Keep the schema/data
on backout; A's backend cannot safely handle multiple session rows per date,
and the pre-drop backend cannot run past the drop (plain `ON CONFLICT (date)`
upsert). Roll back forward only.
See [PR C operations](features/SHARED_SESSIONS.md#pr-c--implementation-and-operations).

### Signed media configuration and verification

The backend and both front doors must share `MEDIA_SIGNING_SECRET` (64 lowercase
hex characters). The production key and `MEDIA_SIGNED_URLS_ENABLED=true` live in
`~/.config/diveanalyzer/browser-upload.env` (0600), already sourced by server
deployment. Never generate a replacement key for a proxy recreation. The public
proxy has its own Compose project; a direct Compose invocation does not load this
protected file and now refuses a missing key instead of starting broken playback.

Use `ci/ship.sh proxy --dry-run`, then `ci/ship.sh proxy` for runtime-only public
proxy recreation. This uses the server deployment lock, loads the protected key
and leaves the deployed source/images unchanged. Server deployments perform this
recreation automatically before swapping app containers. No SQL migration, Mac
worker change or new credential is required for these safeguards.

After deployment, `ci/check-media-delivery.py` mints a tiny disposable artifact
using the running backend and verifies byte ranges through LAN HTTPS, local
Funnel and public HTTPS, plus 403 for a modified signature. It removes the artifact
and never logs the signed URL. API health alone is insufficient. Signed media
being disabled explicitly skips this probe. A failed probe fails deployment and
triggers app rollback; proxy configuration remains on the protected shared key.
Runtime-only verification on the server:

```sh
python3 ci/check-media-delivery.py --base https://127.0.0.1:6443 \
  --base http://127.0.0.1:6091 --base https://dive-analyser.tail32dd14.ts.net
```

### Session clip auto-detection & triage

Requires `SHARED_SESSIONS_ENABLED=true` and `backend/migrations/add_session_clip_triage.sql`
applied against Postgres **before merging to `master`** (merges auto-deploy via
`ops/auto-deploy.sh`; the migration is additive only so the prior backend continues
working on the migrated schema). Background cutting of kept clips requires:

1. Server B2 upload credentials (`B2_UPLOAD_KEY_ID`, `B2_UPLOAD_KEY_SECRET`,
   `B2_UPLOAD_REGION`, `B2_UPLOAD_ENVIRONMENT=prod`) in
   `~/.config/diveanalyzer/browser-upload.env` (0600) so cut clips are persisted
   and roundtrip-verified in B2 before publishing into `dives`.
2. `ci/ship.sh mac` to deploy the updated `mac-agent` clip-cut worker (`mac-media-01`
   with an active leasing `MediaAgent` key).
3. For `tools/push_clip_candidates.py`, target the LAN/Tailscale-private HTTPS front
   door (e.g. `https://deb-serv:6443`) or local loopback; the public Funnel proxy
   requires a browser session cookie and does not forward machine API keys.

### Whole-session dive detection

Apply `backend/migrations/add_session_detection_jobs.sql` before merging the
feature. Provision the private detector bundle on the Mac through the standard
ship command:

```bash
DIVE_DETECTOR_ASSETS=/path/to/private/bundle ci/ship.sh mac --dry-run
DIVE_DETECTOR_ASSETS=/path/to/private/bundle ci/ship.sh mac
```

The bundle contains `camera_references.npz` and `crossing_model.npz`. The
deploy validates both against the target commit's `assets.sha256`. Keep the
bundle in private storage. Subsequent code-only deploys retain the installed
bundle, and the worker only accepts jobs when its installed hashes match.

After the Mac is healthy, add `SESSION_DETECTION_ENABLED=true` to deb-serv's
protected `~/.config/diveanalyzer/sessions.env`, then run
`ci/ship.sh server --dry-run --force --backend-only` and
`ci/ship.sh server --force --backend-only`.
Owners and admins can start a scan from a session recording. The media worker
leases one scan at a time when the cut queue is idle. Set the flag to false and
redeploy the backend to disable queuing and claiming.

**Automatic start and progress.** With detection enabled, every newly ingested
session video is queued automatically (`SESSION_DETECTION_AUTO_START`, default
`true`); the owner gets one notification once all the session's videos have
settled. To return to manual-only scans, add `SESSION_DETECTION_AUTO_START=false`
to the same `sessions.env` and redeploy the backend. Apply
`backend/migrations/add_session_detection_progress.sql` (additive, idempotent)
**before merging** the progress-bar change: the backend reads its columns. Re-run
`backend/migrations/add_media_backbone_tables.sql` (idempotent, picks up the new
`ix_media_revisions_video_uuid_id` probe index) in the same hand-applied pass. The
same migration adds the retry marker for settlement notifications so a worker
restart between scan completion and notification creation can be recovered. The
progress percentage needs the matching Mac deploy (`ci/ship.sh mac`); until then
scans show a time estimate from the measured scan speed. The same Mac deploy
brings the lighter clip cut encoding (CRF 23, 10 Mbps at ≤1080p, 25 Mbps above).
The compose passthrough needs no extra proxy step: the server ship recreates
the backend container (picking up the new default) and reloads both proxies.

**Camera recognition.** The detector matches three opening frames against the
bundle and checks up to 24 positions across the recording. It recalibrates the
crossing zones for each movement confirmed by nearby frames. During the scan,
it skips proposals whose crossing zones stay obscured around the event. A
recording with no supported view ends as `unsupported`. A new preset needs its
own reference frame, crossing lines and a labelled check before it ships in the
bundle. After a Mac deploy that improves recognition, re-queue earlier
`unsupported` scans from the recording's retry button.

The tilted SNMT and water-level INSEP views require the updated private bundle.
When updating or rolling back across a bundle revision, use
`DIVE_DETECTOR_ASSETS` with the bundle that matches the target commit. A Mac
deploy with incompatible installed assets stops before changing the worker.
The [calibration benchmark](science/SESSION_DETECTOR_CALIBRATION.md) documents
the replay and decision criteria.

### Multi-diver clip assignment and dive details

Before merging the assignment and details update to `master`, apply
`backend/migrations/add_session_clip_assignments.sql` after
`add_session_clip_triage.sql`. Verify that `add_dive_sync_pairs.sql` has also
been applied before enabling synchro publication. The assignment migration is
additive and can stay in place on rollback. The existing Mac cut worker
processes the new assignments with the current lease API.

For smoother triage playback, deploy the backend and Mac worker. The worker
renders previews for both assignment and dive details, preserving the source
frame rate up to 60 fps. The backend regenerates previews from the older
format as review clips become eligible. No additional SQL migration is needed.

### Club library sharing

Apply `backend/migrations/add_library_sharing.sql` before deploying the
backend. The historical publication is a separate operator action after
members have been notified. See [the rollout](features/CLUB_LIBRARY_SHARING.md).

### For You recommendations

Apply [add_reels.sql](../backend/migrations/add_reels.sql), then
[add_reels_listing_indexes.sql](../backend/migrations/add_reels_listing_indexes.sql)
with `psql -v ON_ERROR_STOP=1 -f` (no BEGIN/COMMIT: `CREATE INDEX
CONCURRENTLY`), before shipping the backend
and frontend. Both are idempotent. The first adds private visit history,
impressions, hides and distribution preferences; the second bounds each page's
reads of `dives`, the viewer's synchro partner lookup and recent viewer activity. Check all seven
indexes are valid before merge. The
[rollout notes](design/reels/OPERATIONS.md) cover the check, smoke tests,
retention and rollback. No media worker change is needed. Backend startup
creates `reel_watches` (watched-clip exclusion) without copying anything; new
visits then copy the last 30 days of playback after their first page commits, in
batches of at most 100 visits and 1,100 impressions, and
the exclusion starts once the copy is done. It needs no SQL step.

### Dives public by default

Every dive with a diver is visible to signed-in members unless its diver made
it private. There is no account-level opt-out any more, and pending deposits
and dives of divers without an account follow the same rule. Deploy the
backend and frontend, then apply
`backend/migrations/dives_public_by_default.sql` once. It turns every private
dive public, because the old default and a diver's own choice were stored the
same way, and keeps the flipped ids in `dives_visibility_backfill_2026_12`.
That table also marks the migration as done: running it again changes nothing.
The backout statement at the top of the file only restores dives nobody has
edited since the migration.

### Judge Room retired

Deploy the backend and frontend without the Judge Room first. Then dump its
three tables and drop them:

```sh
docker exec dive-analyser-postgres-1 pg_dump -U diving -d diving_analyzer_db \
  -t judge_room_ratings -t judge_room_results -t judge_shadow_preferences \
  > ~/backups/judge_rooms_$(date +%F).sql
docker exec -i dive-analyser-postgres-1 psql -U diving -d diving_analyzer_db \
  -v ON_ERROR_STOP=1 < backend/migrations/drop_judge_rooms.sql
```

To roll the code back, deploy the previous images. On startup they recreate
the tables empty. The dump restores the old data if anyone needs it.

### Retired personal clip suggestions

DiverID sorting replaced the "Mes clips probables" shortlist. Its endpoints,
worker job and page are gone. The `personal_clip_suggestions` table and
`backend/migrations/add_personal_clip_suggestions.sql` stay until the table is
dropped after a dump. An older Mac worker logs a delivery warning until it is
updated. `~/.diveanalyzer/personal-clip/` on the worker can then be removed.

### DiverID automatic sorting

Apply `backend/migrations/add_session_clip_identities.sql` before or after the
backend deploy. The table is additive. Until it exists, the worker gets no
identity jobs and nothing is sorted.

The session's DiverID bar reads the worker's latest results. Apply
`backend/migrations/add_session_clip_identity_pace_index.sql` with
`psql -v ON_ERROR_STOP=1 -f` (it cannot run inside a transaction), before or
after the backend deploy; the bar is correct without it, only slower to read.

Deploy backend and frontend, then the Mac worker. The worker computes nothing
until both model files exist in `~/.diveanalyzer/diver-identity/`. See
[the worker's install steps](../mac-agent/docs/mac-media-node-operations.md).
The Operations page shows how automatic assignments held up under review.

Every worker must hold the same two model files: copy them from one export,
do not export again per Mac. The backend remembers the digest of the first
worker's files (`.diver-identity-assets-<model id>` on the shared media volume) and gives
no vector work to a worker holding other files; it logs a warning instead.
If the first files were broken, install the right ones on every Mac and delete
that marker file: the next poll registers them. To
change the export on purpose, change the model id in backend and worker.

Sorting needs no user setting: the backend assigns a clip when its vector
arrives, and the review page after each answer. A late automatic write never
replaces a reviewer's name, skip, rejection or Undo. The owner's
ready-to-triage alert waits up to 45 minutes after the last scan for the
vectors, only while a worker asked for vector work in the last 10 minutes
(a marker file on the shared media volume, so both web processes agree).
The hold is checked when the worker polls and at each periodic session
reconcile, so the alert can follow the last vector, or the end of the hold, by
a few minutes. On a
session's first scan the alert rarely shows a sorted count: nothing is sorted
before a reviewer has named a diver twice.

To turn it off, set `DIVER_IDENTITY_ENABLED=false` in the backend environment
(Compose passes it through) and restart the backend. Jobs, likeness and automatic assignments stop at once. Removing the model
files only stops new vectors. Assignments already made stay as they are.

The first run computes a vector for every kept or still-pending clip of every
recording (skipped clips are left out), newest first. Those older vectors teach
the likeness; clips are assigned on arrival only for recordings uploaded in the
last 14 days, and by the review page when a reviewer works on a session. Only
recordings that display as 1080 x 1920 give crops; others get no vector.
Cost: about 9 seconds of idle Mac time per clip. The worker
reads a retained local original when it has one, else an 11-second window from
B2 per clip. Vectors run one clip at a time and only when the Mac has no cut or
package work, so they wait while a media migration keeps it busy. A recording
that cannot be read is offered again; after three lost leases the clip is tried
again a day later. The projection is refitted in the background every 15
minutes from at most 6,000 named clips, a few tens of MB per web process.

Each row holds a 1280-number vector derived from take-off pictures of a diver.
It is deleted with its clip. Vectors of deleted recordings are never read. To
remove them all: `DELETE FROM session_clip_identities;` (the worker then
recomputes unless the switch is off). Deleting a recording in the app keeps
its rows until its clips are purged; to remove one recording's vectors at
once: `DELETE FROM session_clip_identities WHERE candidate_id IN (SELECT id
FROM session_clip_candidates WHERE session_video_id = <id>);`.

### Official team messages

Admins can start an official conversation from a member’s profile or from the
team inbox in Messages. Admins share the same inbox and team read receipts.
The app records the actual sender while the member sees Équipe Dive Analyser.
Personal conversations still require participation.

To send an official DM with the API, use
`POST /api/v1/messages/official/send` with a signed-in admin session or a
dedicated bearer token. Example JSON body:

```json
{"user_id": 42, "client_id": "674c86b8-497d-4870-8c82-c0ec4a8f3d9b", "body": "Bienvenue sur Dive Analyser !"}
```

The response includes the message and conversation IDs. Reuse the same
`client_id` and sender identity when retrying the same send. A fresh message
needs a fresh UUID. Members can reply in the same conversation.

For unattended sends, set `OFFICIAL_MESSAGE_API_TOKEN` to an independently
generated high-entropy secret and `OFFICIAL_MESSAGE_API_ACTOR_ID` to the active
admin account accountable for those sends in deb-serv’s protected
`~/.config/diveanalyzer/sessions.env`. Use the LAN or private Tailnet HTTPS API
with `Authorization: Bearer <token>`. The public Funnel requires a session.
The token authorizes this send endpoint only. Remove it and recreate the
backend to disable token-based sends. Session-based sends remain available.
The backend creates the shared receipt table at startup.

### Admin copy of member emails

Apply `backend/migrations/add_sent_emails.sql` **before** deploying the backend
that ships it (additive, idempotent). Without it, emails still go out and only
the copy is skipped. The email cron (`ops/send-batch-emails.sh`) then runs
`scripts/send_admin_email_digest.py`. Administrators get one digest an hour, or
sooner after a failure. Each digest carries the originals with the members'
personal link tokens replaced. `ADMIN_EMAIL_MIRROR=off` disables it.
`scripts/send_club_emails.py --preview-to <admin id>` sends the club emails due
now to that administrator only, even while `SESSION_EMAIL_ENABLED` is off.

Member emails beyond the batch email are off by default. Set them in
`~/.config/diveanalyzer/email.env` on deb-serv, then redeploy: `ci/ship.sh` loads
that file for Compose. `WEEKLY_EMAIL_ENABLED=true` sends only the Monday "Ta
semaine" email (from 08:00 Paris time). `SESSION_EMAIL_ENABLED=true` turns on
every member email: the session recap, the vote, its result, the next session,
"avant / maintenant" and the weekly email.

### Firsts, smacks and the monthly admin recap

Apply `backend/migrations/add_reels_smack_index.sql` and
`backend/migrations/add_dive_moments_indexes.sql` with
`psql -v ON_ERROR_STOP=1 -f` (no BEGIN/COMMIT: `CREATE INDEX CONCURRENTLY`).
Both are additive and idempotent. Without them, For You and the profile stay
correct but read more rows per page, so apply them before the backend when you
can. Check `pg_index.indisvalid` for `ix_dives_reels_smacks`,
`ix_dives_moments_code` and `ix_dives_moments_start`.

The email cron runs `scripts/send_admin_recap.py`. From the 1st of the month,
after 08:00 Paris time, it mails administrators last month's figures once
(recorded in `sent_emails`, so apply `add_sent_emails.sql` first).
`--dry-run` shows what would be sent. `--month YYYY-MM --to <admin id>` sends one
month to one administrator as a preview.

### Merging a diver's duplicate profiles

Back up the tables first. Then run `python -m scripts.merge_divers --list` in the
backend container, then `--keep <id> --drop <id>` (a dry run), then add `--apply`.
The dropped name becomes an alias of the kept profile. A merge across two
accounts, of the primary diver, or one that would pair a diver with themself is
refused.

### Support diagnostics and processing

The support API is under `/api/v1/admin/support`. It accepts an admin session.
For operator access without a browser session, set `SUPPORT_API_ACTOR_ID` to an
active app-admin account and configure independent high-entropy
`SUPPORT_READ_API_TOKEN` and `SUPPORT_REPAIR_API_TOKEN` values in deb-serv’s
protected `~/.config/diveanalyzer/sessions.env`. Use the LAN or private Tailnet
HTTPS API and send the relevant token as `Authorization: Bearer <token>`.
The read key authorizes GET requests and the repair key authorizes POST requests
only on these routes. The public Funnel still requires a browser session.
A backend deployment picks up these settings. Existing recording and detection
feature flags and their migrations apply.

Run the normal server deployment through `ci/ship.sh server` after previewing
it with `--dry-run`. Verify that both nginx front doors reload after the
backend is recreated. The ship command performs this step and rolls back if
it fails. This Compose change adds backend environment variables, so the
reload applies the upstream change. The generic proxy recreation warning
also covers changes to nginx mounts or configuration, which require a separate
proxy recreation.

| Question | GET path |
|---|---|
| Which account and diver profile? | `/accounts?q=NAME`, then `/accounts/{user_id}/profiles` |
| Which dive? | `/dives?diver_id=ID&code=101B` |
| Can this account see, manage or play it? | `/accounts/{user_id}/dives/{dive_id}` |
| Which video preparation attempts ran? | `/dives/{dive_id}/media-jobs` |
| What happened to a browser import? | `/accounts/{user_id}/imports` or `/accounts/{user_id}/imports/{import_id}` |
| What happened to a session recording? | `/recordings?session_id=ID` or `/recordings/{video_id}` |
| What happened to a cut? | `/recordings/{video_id}/clips` or `/recordings/{video_id}/clips/{candidate_id}` |

List pages accept `limit` (maximum 50) and `before`. Pass `next_before` as
`before` with the same filters, until it is null. Browser imports and
recordings also accept a `status` filter. Diagnosis distinguishes
Community and My dives without browser-specific filters. It checks local
playback files and distinguishes storage-advertised remote media from verified
local files. It does not open a playback session or test the member's device.

To preview a repair, POST to the appropriate path with the JSON shown:

| Repair | POST path | Preview |
|---|---|---|
| Share one accepted dive with the club | `/accounts/{user_id}/dives/{dive_id}/repair` | `{"action":"share_with_club"}` |
| Requeue an eligible video preview | same | `{"action":"retry_preview"}` |
| Restart recording ingest after automatic retries are exhausted | `/recordings/{video_id}/retry-ingest` | `{}` |
| Requeue a recording scan | `/recordings/{video_id}/retry-detection` | `{}` |
| Requeue a failed kept clip | `/recordings/{video_id}/clips/{candidate_id}/retry-extraction` | `{}` |

Check `outcome` and `reason`. For `ready`, add the returned `revision` to the
same JSON and POST again. A changed or blocked operation returns 409. An
applied operation records the operator and returns the new state. Repeating an
already satisfied operation is a no-op. After an asynchronous repair, poll the
corresponding GET until the job settles. Use the existing club administration
API for group changes. Browser imports whose staged bytes have been removed
must be resubmitted by the uploader. A stale local cache record may need
storage recovery. Sharing never publishes a deposit its owner has not accepted.
