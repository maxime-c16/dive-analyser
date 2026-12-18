# Staging stack (`ci/staging.sh`)

Test an exact commit on `deb-serv` **before** merging it to `master` and
reaching users, using the same image pipeline as production deploys — plain
Docker, no Kubernetes. Rationale: `deb-serv` has 2 vCPUs and ~8 GB RAM, runs
the production stack plus the rest of the homelab, and already carries several
GB in swap. A k3s/k3d cluster plus a duplicated app stack would need ~2 GB
just to boot; an isolated compose project doing the same job needs ~0.8 GB and
nothing while idle.

## What runs

Project `dive-staging`, fully isolated from production (`dive-analyser`):
own network, own volume, own ports, own DB credentials.

| Service | Port (host) | Note |
|---|---|---|
| `nginx` | **6445 (HTTPS)**, 6095 (HTTP, redirects) — bound LAN for merged refs, loopback-only for unmerged refs | staging front door, config in `nginx/staging.conf` |
| `frontend` | 127.0.0.1:6004 | static bundle from `frontend/Dockerfile.deploy` |
| `backend` | 127.0.0.1:6003 | 2 uvicorn workers, source bind-mounted from the staged tree |
| `postgres` | 127.0.0.1:5434 | fresh volume, reseeded on every `up` |

Memory while up: ~0.7–0.8 GB (postgres 512M cap, backend 768M, rest small).
Idle: zero (nothing runs until you call `up`).

The door is **HTTPS with the same certificate production uses** (mounted
read-only from the live checkout's `nginx/ssl`), so Secure cookies stay
enabled — the app's own contract allows insecure cookies only for a plain-HTTP
local test environment — and login passwords are never sent over plaintext
WiFi/ethernet. `ci/staging.sh up` builds SHA-labelled images with the exact
`docker build` invocations of `ci/deploy.sh` (APP_SHA cache fence included),
verifies them with the same three health probes as a production deploy
(backend, front door → API, frontend), and appends a line to
`~/.cache/dive-ci/staging.log`.

## Usage

```bash
ci/staging.sh up                                   # stage origin/master, full DB copy
ci/staging.sh up --ref pull/253/head --data schema # stage a PR branch before merge
ci/staging.sh up --ref origin/master --data schema # schema only, no user data
ci/staging.sh status | smoke | logs backend
ci/staging.sh down                                 # stop (keeps images)
ci/staging.sh down --purge                         # also drop DB, images, staged code
```

Options for `up`: `--ref <ref>` (default `origin/master`; unmerged commits are
the point and are labelled as such), `--data full|schema|none` (default
`full`), `--down-after-smoke` (tear the stack down after the checks pass —
used by the nightly gate), `--force` (skip the host guard below),
`--i-trust-this-code` (see below).

The database is a full `pg_dump` from the production container streamed into
the staging one (121 MB, seconds). Full data means you can log into the
staging UI with a real account and see real dives. It stays on the same box
under the same credentials — nothing leaves the host. Secure cookies are
enforced (HTTPS door).

**Cookies across same-host origins.** Cookies ignore ports but not
hostnames, and the isolation runs in *both* directions:

- The staging cookie name (`da_staging`) differs from production's, so a
  staging login never clobbers a production session in the same browser.
- The reverse direction matters more: a browser visiting
  `https://192.168.1.57:6445` still **sends** the production `da_session`
  cookie (scoped to host `192.168.1.57`) to the staging backend, where
  unmerged code could read it from the `Cookie` header. For **unmerged
  refs** the door is therefore bound to loopback only
  (`STAGING_DOOR_BIND=127.0.0.1:`) — the only way in is a tunnel, and
  browsing via `https://localhost:6445` sends only `localhost`-scoped
  cookies, never the production ones:

  ```bash
  ssh -L 6445:127.0.0.1:6445 diveanalyzer-server   # then open https://localhost:6445
  ```

  The staging certificate names `192.168.1.57`, so the browser shows a
  hostname-mismatch warning once per browser — same class of warning as the
  prod LAN door. Byte-range HLS playback through the tunnel may be blocked
  by the B2 bucket CORS rule (it lists the LAN origins, not `localhost`);
  add the tunnel origin to the bucket rule if you need playback while
  testing an unmerged ref. Merged refs (and the nightly gate) keep the LAN
  door.

## Unmerged refs are untrusted code

A PR head is arbitrary code, and staging gives that code the production
database contents. Two rules apply whenever `--ref` points at a commit that is
not on `origin/master`:

- `--data full` is **refused** unless you also pass `--i-trust-this-code`
  (for commits you wrote and reviewed). `--data schema` (no user rows) and
  `--data none` always work.
- Production B2 playback credentials are **withheld** (staging playback via
  B2 is degraded) unless `--i-trust-this-code` is set or the commit is
  already merged.

Long-term fix, not yet wired: create a second B2 application key scoped
read-only to a dedicated staging bucket (or an isolated prefix) and store it
in `~/.config/diveanalyzer/staging.env`; staging would then always use
staging-only credentials and this rule could relax.

## What comes from where (trust boundary)

The staged ref controls exactly one thing: the **backend and frontend code**
(built into the images — that is the code being tested) and nothing else.
Everything the server-side script **executes or sources** — the compose file,
the nginx front-door configuration and `ci/lib.sh` (for the
`ci_run`/`ci_wait_http` helpers) — is streamed from the checkout that invoked
`ci/staging.sh`, never from the staged ref, so unmerged PR code cannot alter
the mounted nginx config, the port bindings, the secret mounts (the TLS key
mount lives outside the staged tree entirely) or the tooling that runs as the
operator. Run `ci/staging.sh` from a checkout you trust (e.g. `master`); the
nightly gate runs it from the live checkout, which only ever holds merged
commits.

## What staging cannot do (by design)

Everything that could reach a real user is pinned off in
`docker-compose.staging.yml`, not just left unset: no SMTP email, no web push
(VAPID), no B2 uploads, no deposit emails, no session Telegram, no calendar
pilot, no mac-agent API keys, no media auto-import. Read-only B2 **playback**
credentials are passed through (sourced from the server's
`~/.config/diveanalyzer/browser-upload.env` by `ci/staging.sh`), so video
playback can be tested against the same B2 bucket as production.

Also unlike production: no signed-media byte serving through nginx, no
adminer, and the door is on its own port (6445) with the shared certificate.
Production's hardened nginx config is untouched; `nginx/staging.conf` is a
separate minimal file.

## Nightly release loop

Two pieces, both opt-in, on `deb-serv`'s crontab:

```cron
# 02:30: stage origin/master on the staging stack, smoke it, tear it down.
30 2 * * * /home/mcauchy/dive-analyser/ops/nightly-staging.sh >> /home/mcauchy/.cache/dive-ci/nightly-staging.log 2>&1

# The regular CD poller, restricted to a release window (server local time):
# the window opens AFTER the nightly gate normally finishes (02:30 + a few
# minutes), so the tested commit is the shipped one.
7,17,27,37,47,57 * * * * DIVE_CD_WINDOW="03:00-05:00" PATH=/usr/local/bin:/usr/bin:/bin /home/mcauchy/dive-analyser/ops/auto-deploy.sh >>/home/mcauchy/.cache/dive-ci/auto-deploy.log 2>&1
```

With the window set, merges made during the day wait until 03:00. The gate
stages `origin/master` green at ~02:35 and records that SHA in
`~/.cache/dive-ci/nightly-staging.state`; the poller only deploys inside the
window when the target matches that record, so a commit merged after the
nightly smoke waits for the next night's gate — the tested commit is
literally the shipped one. If the nightly gate fails, the state file is
removed and window-mode deploys pause until staging is green again (manual
`ci/ship.sh server` deploys stay available for hotfixes, same lock).

Without `DIVE_CD_WINDOW` the poller keeps deploying any time (default,
unchanged). `nightly-staging.sh` is idempotent: an unchanged `origin/master`
that already staged green is skipped.

## Safety model

- `up` takes the shared `deploy.lock`, so a staging run can never overlap a
  production deploy (and production deploys wait for staging to finish —
  auto-deploy retries on its next tick).
- Staging only ever removes locks it took. The server-side `up` process
  acquires `staging.lock` and `deploy.lock` itself, drops a run token into
  both, and releases them from its own exit handler; the client holds
  nothing, so a closed laptop or dropped ssh session cannot release a lock
  under a running build. A `deploy.lock` without that token (a production
  deploy) is never touched.
- A staging run that died without cleanup (SIGKILL, power loss) is detected
  from the recorded pid, process start time and boot id. The next `up`,
  `ci/staging.sh unlock`, or `ops/auto-deploy.sh` before a release clears
  exactly that run's locks. `ci/staging.sh status` shows who holds what. A
  lock with no owner record is never guessed stale: check that nothing is
  running, then `rmdir` it.
- `up` refuses to start when the host is already stalling: memory or disk
  PSI `full avg60` at or above `DIVE_STAGING_MAX_PRESSURE` (default 20 %;
  normal on deb-serv is under 10 % memory, under 20 % disk). It also refuses
  when free RAM is below `DIVE_STAGING_MIN_AVAIL_KB` (default 2000000 kB) and
  staging is not already running. `--force` overrides both. On 2026-12-18 a
  full-data staging run on a normally loaded deb-serv (~2.8 GB available)
  pushed it into thrashing and kept the public URL down ~3 h.
- While the public URL is down, the Funnel watchdog (`ops/funnel-watchdog.sh`)
  stops a running staging stack and says so in its recovery message. Bring
  it back with `ci/staging.sh up` once the server is calm.
- Everything is bounded: builds run niced under `timeout` (like all CI jobs),
  health checks use the shared `ci_wait_http` deadline helper, and the nightly
  job tears the stack down after a green smoke test.
- Production is untouched on any staging failure: images are separate tags,
  the seed reads from the production DB, the compose project has its own
  volume and network.

## Files

- `ci/staging.sh` — orchestrator (client + embedded server-side script)
- `docker-compose.staging.yml` — the isolated stack
- `nginx/staging.conf` — staging front door
- `ops/nightly-staging.sh` — cron wrapper for the nightly gate
- `ops/auto-deploy.sh` — gained the optional `DIVE_CD_WINDOW` release window
