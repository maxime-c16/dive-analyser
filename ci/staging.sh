#!/bin/bash
# Staging stack: test an exact commit on deb-serv BEFORE merging it to users.
#
#   ci/staging.sh up    [--ref <ref>] [--data full|schema|none] [--down-after-smoke] [--force]
#                       [--i-trust-this-code]
#   ci/staging.sh smoke                       re-run health probes on a running stack
#   ci/staging.sh down    [--purge]           stop it (purge: also drop DB, images, staged code)
#   ci/staging.sh status
#   ci/staging.sh logs    [backend|frontend|postgres|nginx]
#   ci/staging.sh unlock                      clear locks left by a staging run that died
#
# `up` reseeds a fresh staging database from production (full copy by default,
# 121 MB — fast, stays on this box), builds the same SHA-labelled images as
# ci/deploy.sh from the staged commit, starts an isolated compose project
# (dive-staging, HTTPS on port 6445, port 80 redirects), and health-checks it
# like a production deploy. Nothing user-facing can fire from staging: SMTP,
# web push, uploads, B2 uploads, sessions and Telegram are pinned off in
# docker-compose.staging.yml.
#
# Unmerged refs are treated as untrusted code: --data full is refused without
# --i-trust-this-code, and production B2 playback credentials are withheld
# unless that flag is set (or the commit is merged). See docs/STAGING.md.
#
# Runs from any checkout that can fetch GitHub (the laptop, or deb-serv itself
# for the nightly gate via ops/nightly-staging.sh). It serializes against
# production deploys through the shared deploy.lock, so a staging run never
# overlaps `ci/ship.sh server` and vice versa. The server-side `up` process
# takes and releases both locks itself and tags them with a run token: no
# other process (not even this client) can remove them, and a lock it does
# not own is never touched. Locks left by a run that died are cleared by the
# next `up`, by `unlock`, or by ops/auto-deploy.sh before a release.
#
# Memory: the stack adds ~0.7-0.8 GB while up. `up` refuses to start it when
# the host has less than DIVE_STAGING_MIN_AVAIL_KB (default 2000000 kB)
# available and staging is not already running, or when the host is already
# stalling on memory or disk (PSI "full" avg60 >= DIVE_STAGING_MAX_PRESSURE,
# default 20 %) — deb-serv is small and already busy, and production shares
# it. The Funnel watchdog stops a running stack while the public URL is down.
# Run `ci/staging.sh down` when you are done.
#
# Full docs: docs/STAGING.md

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=ci/lib.sh
. "$SCRIPT_DIR/lib.sh"
set +e   # lib.sh enables errexit; this script checks every step explicitly

SERVER_SSH="${DIVE_SERVER_SSH:-diveanalyzer-server}"
SERVER_HOSTNAME="${DIVE_SERVER_HOSTNAME:-deb-serv}"
GITHUB_SLUG="maxime-c16/dive-analyser"
BACKEND_IMAGE="${DIVE_BACKEND_IMAGE:-dive-analyser-backend}"
FRONTEND_IMAGE="${DIVE_FRONTEND_IMAGE:-dive-analyser-frontend}"

usage() { sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; }

cmd="${1:-}"; [ $# -gt 0 ] && shift
case "$cmd" in
    up|down|smoke|status|logs|unlock) ;;
    __server) ;;   # test hook (ci/tests/test_staging_locks.py): run the embedded server script here
    -h|--help|help|"") usage; exit 0 ;;
    *) ci_die "unknown command: $cmd (try: ci/staging.sh --help)" ;;
esac

REF="origin/master"
DATA_MODE="full"
DOWN_AFTER_SMOKE=0
FORCE=0
PURGE=0
TRUST_CODE=0
IS_MERGED=0
LOG_SERVICE=""
LOG_TAIL="${DIVE_STAGING_LOG_TAIL:-100}"

SERVER_ARGS=()
if [ "$cmd" = __server ]; then SERVER_ARGS=("$@"); set --; fi

while [ $# -gt 0 ]; do
    case "$1" in
        --ref) [ $# -ge 2 ] || ci_die "--ref needs a value"; REF="$2"; shift ;;
        --data) [ $# -ge 2 ] || ci_die "--data needs a value"
                case "$2" in full|schema|none) DATA_MODE="$2" ;; *) ci_die "--data must be full, schema or none" ;; esac
                shift ;;
        --down-after-smoke) DOWN_AFTER_SMOKE=1 ;;
        --force) FORCE=1 ;;
        --purge) PURGE=1 ;;
        --i-trust-this-code) TRUST_CODE=1 ;;
        -*) ci_die "unknown option: $1" ;;
        *) [ -z "$LOG_SERVICE" ] || ci_die "logs takes one service"; LOG_SERVICE="$1" ;;
    esac
    shift
done

ROOT="${DIVE_STAGING_GIT_ROOT:-$(ci_repo_root)}"
[ -d "$ROOT/.git" ] || [ -f "$ROOT/.git" ] || ci_die "no git checkout at $ROOT"

SHIP_FROM="$(whoami)@$(hostname -s)"
export SHIP_FROM

# ------------------------------------------------------------- ssh helpers

run_on_server() {
    local script="$1"; shift
    if [ "$(hostname -s)" = "$SERVER_HOSTNAME" ]; then
        bash -s -- "$@" <<<"$script"
    else
        [ $# -gt 0 ] && quoted="$(printf '%q ' "$@")" || quoted=""
        ssh -o BatchMode=yes -o ConnectTimeout=10 "$SERVER_SSH" \
            "SHIP_FROM=$(printf '%q' "$SHIP_FROM") DIVE_COMPOSE_CMD=$(printf '%q' "${DIVE_COMPOSE_CMD:-}") DIVE_STAGING_ROOT=$(printf '%q' "${DIVE_STAGING_ROOT:-}") DIVE_STAGING_MIN_AVAIL_KB=$(printf '%q' "${DIVE_STAGING_MIN_AVAIL_KB:-}") DIVE_STAGING_MAX_PRESSURE=$(printf '%q' "${DIVE_STAGING_MAX_PRESSURE:-}") DIVE_STAGING_LAN_IP=$(printf '%q' "${DIVE_STAGING_LAN_IP:-}") DIVE_CI_TIMEOUT=$(printf '%q' "${DIVE_CI_TIMEOUT:-}") LOG_TAIL=$(printf '%q' "${LOG_TAIL:-}") bash -s -- $quoted" <<<"$script"
    fi
}

pipe_to_server() {
    local command="$1"
    if [ "$(hostname -s)" = "$SERVER_HOSTNAME" ]; then
        bash -c "$command"
    else
        ssh -o BatchMode=yes -o ConnectTimeout=10 "$SERVER_SSH" "$command"
    fi
}

# ------------------------------------------------------------------ resolve

resolve_ref() {
    git -C "$ROOT" fetch --quiet --prune origin \
        || ci_die "git fetch origin failed — this host cannot reach GitHub"
    case "$REF" in
        pull/*/head)
            n="${REF#pull/}"; n="${n%/head}"
            case "$n" in ""|*[!0-9]*) ci_die "pull refs must look like pull/<N>/head (numeric N)" ;; esac
            git -C "$ROOT" fetch --quiet --no-tags origin "refs/$REF" \
                || ci_die "cannot fetch $REF from GitHub"
            SHA="$(git -C "$ROOT" rev-parse --verify --quiet FETCH_HEAD^{commit})" \
                || ci_die "cannot resolve $REF"
            ;;
        *)
            SHA="$(git -C "$ROOT" rev-parse --verify --quiet "${REF}^{commit}")" \
                || ci_die "cannot resolve ref '$REF' (push it to GitHub first, or use pull/<N>/head)"
            ;;
    esac
    SHORT="${SHA:0:7}"
    if git -C "$ROOT" merge-base --is-ancestor "$SHA" origin/master 2>/dev/null; then
        IS_MERGED=1
        ci_log "staging $SHORT  $(git -C "$ROOT" log -1 --format=%s "$SHA")"
    else
        IS_MERGED=0
        ci_warn "staging UNMERGED commit $SHORT — that is the point; merge only after it tests green"
        ci_log "staging $SHORT  $(git -C "$ROOT" log -1 --format=%s "$SHA")"
    fi
}

# Unmerged code is arbitrary code. It must not run against a full copy of
# user data, and it gets no production B2 credentials, unless the operator
# explicitly vouches for it with --i-trust-this-code.
gate_unmerged() {
    [ "$IS_MERGED" = 1 ] && return 0
    if [ "$DATA_MODE" = full ] && [ "$TRUST_CODE" != 1 ]; then
        ci_die "unmerged code would run against a FULL copy of user data.
    Recommended: --data schema (schema only, no user rows).
    If you wrote and reviewed this code, pass --i-trust-this-code to stage it
    with production data and credentials."
    fi
    if [ "$TRUST_CODE" != 1 ]; then
        ci_log "unmerged ref: production B2 playback credentials are withheld (schema/none seed); see docs/STAGING.md for staging-only credentials"
    fi
}

# ------------------------------------------------------- server-side script
# One embedded script, subcommand in $1 (like ship.sh's heredoc pattern).

staging_server_script='
set -uo pipefail
STAGE_ROOT="${DIVE_STAGING_ROOT:-$HOME/dive-staging}"
STATE="$HOME/.cache/dive-ci"; mkdir -p "$STATE"
# ci_run/ci_wait_http/ci_* helpers come from the trusted copy streamed from
# the invoking checkout and installed by up (up and smoke need them; the
# other subcommands work without it). NEVER source anything under src/ or
# incoming/*/src — those trees may contain unmerged, untrusted code.
load_lib() {
    [ -f "$STAGE_ROOT/ci/lib.sh" ] \
        || { echo "✗ trusted ci/lib.sh missing at $STAGE_ROOT (run ci/staging.sh up first)"; exit 3; }
    . "$STAGE_ROOT/ci/lib.sh"
    set +e
}

# ------------------------------------------------------------------ locks
# staging.lock serializes staging runs; deploy.lock is shared with
# ci/ship.sh (a plain mkdir there). Rules that keep production safe:
#   - Only the process that acquired a lock releases it (EXIT trap of up).
#     No other session, client included, can release on its behalf.
#   - Each run drops a token file (run.<pid>.<time>.<rand>) into both lock
#     directories. Removal goes through that token: delete the token, then
#     rmdir. A deploy.lock without our token (a production deploy, or one
#     an operator recreated) is therefore never removed by staging.
#   - The token in staging.lock records pid, process start time and boot
#     id. A run that died without cleanup (SIGKILL, power loss) is provably
#     dead, and the next up / unlock clears exactly its locks. Reapers claim
#     the token by rename first, so only one of them proceeds.
# Every crash window fails safe: the worst case is an orphan lock that
# needs the manual fix in docs/STAGING.md, never a removed foreign lock.
SLOCK="$STATE/staging.lock"; LOCK="$STATE/deploy.lock"
TOKEN=""; HELD_STAGING=0; HELD_DEPLOY=0
proc_start() { LC_ALL=C ps -o lstart= -p "$1" 2>/dev/null | tr -s " " | sed "s/^ //; s/ \$//"; }
boot_id() { cat /proc/sys/kernel/random/boot_id 2>/dev/null || true; }
holder_file() {
    local f
    for f in "$SLOCK"/run.*; do
        case "$f" in *.reaping) continue ;; esac
        [ -f "$f" ] && { printf "%s" "$f"; return 0; }
    done
    return 1
}
# 0 only when the recorded owner is provably gone. Unreadable records and a
# host where ps cannot even describe this shell count as alive.
owner_dead() {
    local pid start boot now_boot
    pid="$(sed -n 1p "$1" 2>/dev/null)"
    start="$(sed -n 2p "$1" 2>/dev/null)"
    boot="$(sed -n 3p "$1" 2>/dev/null)"
    case "$pid" in ""|*[!0-9]*) return 1 ;; esac
    [ -n "$start" ] || return 1
    now_boot="$(boot_id)"
    if [ -n "$boot" ] && [ -n "$now_boot" ] && [ "$boot" != "$now_boot" ]; then return 0; fi
    [ -n "$(proc_start "$$")" ] || return 1
    [ "$(proc_start "$pid")" != "$start" ]
}
describe_holder() {
    local f
    if f="$(holder_file)"; then
        if owner_dead "$f"; then
            echo "  held by a staging run that is no longer alive (pid $(sed -n 1p "$f"), $(sed -n 4p "$f")) — clear it: ci/staging.sh unlock"
        else
            echo "  held by pid $(sed -n 1p "$f") since $(sed -n 2p "$f") ($(sed -n 4p "$f"))"
        fi
    else
        echo "  no owner record (left by an older ci/staging.sh, or a run that died while taking it)."
        echo "  If no staging run is active: rmdir $SLOCK"
    fi
}
# Drop one token from a lock directory, then the directory if that was ours.
# A directory without the token belongs to someone else and stays.
drop_token() {
    local dir="$1" name="$2"
    [ -n "$name" ] || return 1
    if unlink "$dir/$name" 2>/dev/null; then rmdir "$dir" 2>/dev/null; return 0; fi
    return 1
}
# Clear the locks of a dead staging run. Returns 0 when it cleared them.
reap_stale() {
    local f name pid what
    f="$(holder_file)" || return 1
    owner_dead "$f" || return 1
    name="${f##*/}"; pid="$(sed -n 1p "$f")"; what="$(sed -n 4p "$f")"
    mv "$f" "$f.reaping" 2>/dev/null || return 1
    drop_token "$LOCK" "$name" || true
    drop_token "$SLOCK" "$name.reaping" || true
    echo "! cleared stale staging locks left by a dead run (pid $pid, $what)"
    printf "%s staging locks reaped (dead pid %s, %s) by %s\n" "$(date -u +%FT%TZ)" "$pid" "$what" "${SHIP_FROM:-?}" >>"$STATE/staging.log"
    return 0
}
release_locks() {
    if [ "$HELD_DEPLOY" = 1 ]; then HELD_DEPLOY=0; drop_token "$LOCK" "$TOKEN" || true; fi
    if [ "$HELD_STAGING" = 1 ]; then HELD_STAGING=0; drop_token "$SLOCK" "$TOKEN" || true; fi
    return 0
}
acquire_locks() {
    local what="$1" reaped=0
    until mkdir "$SLOCK" 2>/dev/null; do
        if [ "$reaped" = 0 ] && reap_stale; then reaped=1; continue; fi
        echo "✗ another staging run holds $SLOCK"
        describe_holder
        return 1
    done
    TOKEN="run.$$.$(date +%s).$RANDOM"
    # Written in one step: a reader never sees a partial owner record.
    if printf "%s\n%s\n%s\n%s\n" "$$" "$(proc_start "$$")" "$(boot_id)" "$what" >"$STATE/.staging-owner.$TOKEN" \
        && mv "$STATE/.staging-owner.$TOKEN" "$SLOCK/$TOKEN"; then
        HELD_STAGING=1
    else
        unlink "$STATE/.staging-owner.$TOKEN" 2>/dev/null
        rmdir "$SLOCK" 2>/dev/null
        echo "✗ could not record the staging lock owner in $SLOCK"
        return 1
    fi
    # Serialize with production deploys: never build/serve staging while a
    # prod deploy swaps containers (and never let a deploy rebuild under us).
    if ! mkdir "$LOCK" 2>/dev/null; then
        echo "✗ a production deploy holds $LOCK — retry when it finishes"
        release_locks
        return 1
    fi
    if ! : >"$LOCK/$TOKEN"; then
        # Still ours: we just made it and nothing else writes there.
        rmdir "$LOCK" 2>/dev/null
        release_locks
        echo "✗ could not tag $LOCK with the staging run token"
        return 1
    fi
    HELD_DEPLOY=1
    return 0
}
valid_run_id() { case "$1" in ""|.*|*[!A-Za-z0-9._-]*) return 1 ;; esac; return 0; }
COMPOSE="${DIVE_COMPOSE_CMD:-docker-compose}"
LAN_IP="${DIVE_STAGING_LAN_IP:-192.168.1.57}"
BUILD_TIMEOUT="${DIVE_CI_TIMEOUT:-900}"
BACKEND_IMAGE="dive-analyser-backend"
FRONTEND_IMAGE="dive-analyser-frontend"
PROD_PG="dive-analyser-postgres-1"
STAGE_PG="dive-staging-postgres-1"
STAGE_BACKEND="dive-staging-backend-1"
STAGE_FRONT="dive-staging-frontend-1"
STAGE_NGINX="dive-staging-nginx-1"
compose() { ( cd "$STAGE_ROOT" && $COMPOSE -p dive-staging -f docker-compose.staging.yml "$@" ); }
staging_containers() { docker ps -q --filter "name=dive-staging-" 2>/dev/null | wc -l | tr -d " "; }
# A PARTIAL stack (e.g. postgres-only after a failed seed) is not a running
# staging environment: the next up tears it down and pays full build load, so
# the memory guard must treat it as not running.
staging_stack_running() {
    local c
    for c in dive-staging-postgres-1 dive-staging-backend-1 \
             dive-staging-frontend-1 dive-staging-nginx-1; do
        [ "$(docker inspect -f "{{.State.Running}}" "$c" 2>/dev/null)" = true ] || return 1
    done
    return 0
}
# Whole percent of the last minute in which every task waited on $1 (memory
# or io). 0 when the kernel has no PSI. Normal on deb-serv: p90 7 % memory,
# 16 % io; 2026-12-18 with staging up: ~60-75 % and production unreachable.
host_pressure() {
    local line field
    line="$(grep "^full" "${DIVE_STAGING_PSI_DIR:-/proc/pressure}/$1" 2>/dev/null)"
    for field in $line; do
        case "$field" in avg60=*) field="${field#avg60=}"; echo "${field%%.*}"; return ;; esac
    done
    echo 0
}
memory_guard() {
    local want_force="${1:-0}" avail mem_p io_p max_p
    avail="$(awk "/MemAvailable/{print \$2}" /proc/meminfo 2>/dev/null || echo 999999999)"
    mem_p="$(host_pressure memory)"; io_p="$(host_pressure io)"
    max_p="${DIVE_STAGING_MAX_PRESSURE:-20}"
    if [ "$want_force" != 1 ] && { [ "$mem_p" -ge "$max_p" ] || [ "$io_p" -ge "$max_p" ]; }; then
        echo "✗ the host is already stalling (memory ${mem_p} %, disk ${io_p} % over the last minute; limit ${max_p} %)."
        echo "  Building and running staging now would make production unreachable."
        echo "  Wait until it calms down, or pass --force to start it anyway."
        exit 3
    fi
    if [ "$want_force" != 1 ] \
        && ! staging_stack_running \
        && [ "$avail" -lt "${DIVE_STAGING_MIN_AVAIL_KB:-2000000}" ]; then
        echo "✗ only ${avail} kB MemAvailable — the staging stack needs ~800 MB plus room for production."
        echo "  Free memory first (e.g. ci/staging.sh down --purge, or stop big containers),"
        echo "  or pass --force to start it anyway."
        exit 3
    fi
    [ "$want_force" = 1 ] \
        && echo "! --force: skipping the host guard (${avail} kB available, memory ${mem_p} %, disk ${io_p} %)"
    return 0
}

sub="$1"; shift
case "$sub" in
    precheck)
        # Advisory fail-fast for the client, before it streams anything. It
        # takes nothing: the up process acquires the locks itself.
        reap_stale || true
        if [ -d "$SLOCK" ]; then echo "✗ another staging run holds $SLOCK"; describe_holder; exit 3; fi
        if [ -d "$LOCK" ]; then echo "✗ a production deploy holds $LOCK — retry when it finishes"; exit 3; fi
        exit 0
        ;;
    discard)
        # The client lost a run before up started: drop what it streamed.
        valid_run_id "${1:-}" || { echo "✗ bad run id"; exit 3; }
        INCOMING="$STAGE_ROOT/incoming/$1"
        rm -rf "${INCOMING:?}"
        exit 0
        ;;
    unlock)
        if reap_stale; then exit 0; fi
        if [ -d "$SLOCK" ]; then
            echo "✗ $SLOCK is not provably stale — left in place"
            describe_holder
            exit 3
        fi
        if [ -d "$LOCK" ]; then
            echo "✗ $LOCK is held, but not by a staging run — left in place (production deploy; if stale see docs/REPO_WORKFLOW.md)"
            exit 3
        fi
        echo "✓ no staging locks held"
        exit 0
        ;;
    up)
        sha="$1"; short="$2"; data_mode="$3"; down_after="$4"; force="$5"; creds="$6"; door="$7"; run="${8:-}"
        valid_run_id "$run" || { echo "✗ bad run id"; exit 3; }
        # This run streamed its code and trusted config into its own
        # directory, so concurrent clients never write to the same tree. The
        # locks are taken here, by the process that does the work, and its
        # EXIT trap is the only thing that releases them.
        INCOMING="$STAGE_ROOT/incoming/$run"
        cleanup() { release_locks; rm -rf "${INCOMING:?}"; }
        trap cleanup EXIT

        [ -d "$INCOMING/src/backend" ] || { echo "✗ staged code missing at $INCOMING/src"; exit 3; }
        for f in docker-compose.staging.yml nginx/staging.conf ci/lib.sh; do
            [ -f "$INCOMING/trusted/$f" ] \
                || { echo "✗ trusted $f missing at $INCOMING/trusted (stream it from a checkout that has ci/staging.sh)"; exit 3; }
        done
        acquire_locks "up $short by ${SHIP_FROM:-?}" || exit 3
        memory_guard "$force"

        # Install under the lock: staged code, then the trusted configuration
        # and helpers from the invoking checkout.
        rm -rf "${STAGE_ROOT:?}/src.old"
        { [ ! -d "$STAGE_ROOT/src" ] || mv "$STAGE_ROOT/src" "$STAGE_ROOT/src.old"; } \
            && mv "$INCOMING/src" "$STAGE_ROOT/src" \
            && mkdir -p "$STAGE_ROOT/nginx" "$STAGE_ROOT/ci" \
            && mv "$INCOMING/trusted/docker-compose.staging.yml" "$STAGE_ROOT/docker-compose.staging.yml" \
            && mv "$INCOMING/trusted/nginx/staging.conf" "$STAGE_ROOT/nginx/staging.conf" \
            && mv "$INCOMING/trusted/ci/lib.sh" "$STAGE_ROOT/ci/lib.sh" \
            || { echo "✗ could not install the staged tree in $STAGE_ROOT"; exit 3; }
        rm -rf "${STAGE_ROOT:?}/src.old"
        # Streams abandoned by clients that died before up (older than 2 h).
        find "$STAGE_ROOT/incoming" -mindepth 1 -maxdepth 1 -type d -mmin +120 -exec rm -rf {} + 2>/dev/null || true
        load_lib

        echo "==> staging: build images $short"
        if ! ci_run staging-build-backend nice -n 10 docker build \
            -f "$STAGE_ROOT/src/backend/Dockerfile" \
            -t "$BACKEND_IMAGE:staging-$short" \
            --label "dive.analyser/sha=$sha" \
            "$STAGE_ROOT/src/backend"; then
            echo "✗ staging backend image build failed — production untouched"
            exit 3
        fi
        if ! ci_run staging-build-frontend nice -n 10 docker build \
            -f "$STAGE_ROOT/src/frontend/Dockerfile.deploy" \
            -t "$FRONTEND_IMAGE:staging-$short" \
            --label "dive.analyser/sha=$sha" \
            --build-arg "APP_SHA=$sha" \
            "$STAGE_ROOT/src/frontend"; then
            echo "✗ staging frontend image build failed — production untouched"
            exit 3
        fi
        docker tag "$BACKEND_IMAGE:staging-$short" "$BACKEND_IMAGE:staging"
        docker tag "$FRONTEND_IMAGE:staging-$short" "$FRONTEND_IMAGE:staging"
        # Keep the two most recent per-commit staging tags; never touch prod
        # sha-* or :latest images.
        for repo in "$BACKEND_IMAGE" "$FRONTEND_IMAGE"; do
            docker images --format "{{.Repository}} {{.Tag}} {{.CreatedAt}}" "$repo" \
                | awk "\$2 ~ /^staging-[0-9a-f]+$/ {print \$0}" \
                | sort -t" " -k3 -r | tail -n +3 \
                | while read -r repo tag _; do docker image rm -f "$repo:$tag" >/dev/null 2>&1 || true; done
        done

        echo "==> staging: fresh database ($data_mode)"
        compose down -v --remove-orphans >/dev/null 2>&1 || true
        # down -v normally removes the postgres container; remove any lingerer
        # so a fresh volume+container always backs the seed.
        docker rm -f "$STAGE_PG" >/dev/null 2>&1 || true
        compose up -d postgres || { echo "✗ staging postgres failed to start"; exit 3; }
        deadline=$(( $(date +%s) + 120 ))
        until [ "$(docker inspect -f "{{.State.Health.Status}}" "$STAGE_PG" 2>/dev/null)" = healthy ]; do
            [ "$(date +%s)" -lt "$deadline" ] || { echo "✗ staging postgres never became healthy"; exit 3; }
            sleep 3
        done
        if [ "$data_mode" != none ]; then
            dump_flags=""
            [ "$data_mode" = schema ] && dump_flags="--schema-only"
            if [ "$(docker inspect -f "{{.State.Running}}" "$PROD_PG" 2>/dev/null)" != true ]; then
                echo "✗ production postgres ($PROD_PG) is not running — cannot seed (use --data none)"
                exit 3
            fi
            # Stream prod -> staging through the host shell; 121 MB full dump
            # takes seconds. ON_ERROR_STOP makes a partial restore fail loudly.
            # A just-(re)created postgres can briefly answer then report it is
            # shutting down (leftover stop from the previous stack): retry a
            # bounded three times before giving up.
            seed_ok=0
            for attempt in 1 2 3; do
                if docker exec "$PROD_PG" pg_dump -U diving diving_analyzer_db $dump_flags \
                    | docker exec -i "$STAGE_PG" psql -U diving -d diving_analyzer_db -v ON_ERROR_STOP=1 -q; then
                    seed_ok=1
                    break
                fi
                echo "  seed attempt $attempt failed — retrying in 5 s"
                sleep 5
            done
            [ "$seed_ok" = 1 ] || { echo "✗ database seed failed after retries — staging database is not usable"; exit 3; }
        fi

        echo "==> staging: start stack"
        # State dirs for the bind mounts. Docker auto-creates bind sources as
        # root, but the backend container runs as the image non-root user
        # (diver = uid 1000 = the invoking user on this host) and must be able
        # to write logs/audit, media cache and reports there. Fix ownership
        # through docker itself when the host user cannot chown root-owned
        # dirs; nothing here may abort the stack start.
        for d in logs reports media-cache analysis-artifacts; do
            mkdir -p "$STAGE_ROOT/state/$d" 2>/dev/null || true
        done
        chown -R "$(id -u):$(id -g)" "$STAGE_ROOT/state" 2>/dev/null || true
        if [ -n "$(find "$STAGE_ROOT/state" -maxdepth 1 -not -user "$(id -u)" -print -quit 2>/dev/null)" ]; then
            docker run --rm -v "$STAGE_ROOT/state:/mnt/state" postgres:16-alpine \
                chown -R "$(id -u):$(id -g)" /mnt/state >/dev/null 2>&1 \
                || echo "! could not fix staging state ownership — the backend may fail to start"
        fi
        # Read-only B2 playback credentials (the app presigns playback against
        # the same bucket as production). The compose file interpolates ONLY
        # these four names; SMTP/VAPID/upload/session secrets are pinned to
        # empty literals in docker-compose.staging.yml, so exporting the file
        # here cannot leak anything into the staging containers. For unmerged
        # refs the client withholds these credentials entirely: arbitrary PR
        # code must not hold production access.
        UPLOAD_ENV="$HOME/.config/diveanalyzer/browser-upload.env"
        if [ "$creds" = 1 ] && [ -f "$UPLOAD_ENV" ]; then
            set -a
            . "$UPLOAD_ENV"
            set +a
            set +e   # operator-written env files must not change shell behaviour
        fi
        # The door binding: merged refs expose the door on the LAN; unmerged
        # refs keep it loopback-only so the only access is an ssh tunnel and
        # the browser never sends production cookies (scoped to
        # 192.168.1.57) to the PR-controlled backend. The health probes and
        # the nightly smoke run on the server loopback either way.
        if [ "$door" = lan ]; then
            STAGING_DOOR_BIND=""
            door_hint="https://$LAN_IP:6445"
        else
            STAGING_DOOR_BIND="127.0.0.1:"
            door_hint="loopback-only (unmerged code): ssh -L 6445:127.0.0.1:6445 <your deb-serv ssh alias>, then https://localhost:6445"
        fi
        export STAGING_DOOR_BIND
        compose up -d --remove-orphans || { echo "✗ staging stack failed to start"; exit 3; }
        echo "==> staging: verify"
        sleep 3
        ok=1
        ci_wait_http "http://127.0.0.1:6003/api/v1/health" "backend direct" 240 || ok=0
        ci_wait_http "https://127.0.0.1:6445/health" "front door (https)" 60 || ok=0
        ci_wait_http "https://127.0.0.1:6445/api/v1/health" "front door -> backend" 240 || ok=0
        ci_wait_http "https://127.0.0.1:6445/" "frontend serving" 60 || ok=0
        if [ "$ok" != 1 ]; then
            echo "✗ staging verification FAILED — stack left UP for debugging:"
            echo "    ci/staging.sh logs backend   (then: ci/staging.sh down)"
            docker logs --tail 25 "$STAGE_BACKEND" 2>&1 | sed "s/^/    /" | head -30
            printf "%s staging up %s data=%s creds=%s FAILED by %s\n" "$(date -u +%FT%TZ)" "$short" "$data_mode" "$creds" "${SHIP_FROM:-?}" >>"$STATE/staging.log"
            exit 1
        fi
        printf "%s staging up %s data=%s creds=%s door=%s ok by %s\n" "$(date -u +%FT%TZ)" "$short" "$data_mode" "$creds" "$door" "${SHIP_FROM:-?}" >>"$STATE/staging.log"
        echo "✓ staging is up — access: $door_hint"
        echo "  backend sha $short, db: $data_mode, b2 creds: $creds"
        echo "  stop it: ci/staging.sh down   (logs: ci/staging.sh logs backend)"
        if [ "$down_after" = 1 ]; then
            compose down -v --remove-orphans >/dev/null 2>&1
            echo "✓ staging gate passed — stack torn down (--down-after-smoke)"
        fi
        exit 0
        ;;
    down)
        purge="$1"
        if f="$(holder_file)" && ! owner_dead "$f"; then
            echo "✗ a staging run is in progress — wait for it before down"
            describe_holder
            exit 3
        fi
        # Running containers only: a stopped stack consumes no RAM and should
        # not silence the memory guard.
        [ "$(staging_containers)" -gt 0 ] || echo "  staging is not running"
        if [ "$purge" = 1 ]; then
            compose down -v --remove-orphans >/dev/null 2>&1
            docker image rm -f "$BACKEND_IMAGE:staging" "$FRONTEND_IMAGE:staging" >/dev/null 2>&1 || true
            docker images --format "{{.Repository}}:{{.Tag}}" \
                | grep -E "^(dive-analyser-(backend|frontend)):staging-[0-9a-f]+$" \
                | xargs -r docker image rm -f >/dev/null 2>&1 || true
            rm -rf "$STAGE_ROOT"
            echo "✓ staging purged (database, images and staged code removed)"
        else
            compose down --remove-orphans >/dev/null 2>&1
            echo "✓ staging stopped (database kept; use --purge to drop everything)"
        fi
        printf "%s staging down (purge=%s) by %s\n" "$(date -u +%FT%TZ)" "$purge" "${SHIP_FROM:-?}" >>"$STATE/staging.log"
        exit 0
        ;;
    smoke)
        if [ "$(staging_containers)" -eq 0 ]; then echo "✗ staging is not running (ci/staging.sh up)"; exit 3; fi
        load_lib
        ok=1
        ci_wait_http "http://127.0.0.1:6003/api/v1/health" "backend direct" 60 || ok=0
        ci_wait_http "https://127.0.0.1:6445/health" "front door (https)" 30 || ok=0
        ci_wait_http "https://127.0.0.1:6445/api/v1/health" "front door -> backend" 60 || ok=0
        ci_wait_http "https://127.0.0.1:6445/" "frontend serving" 30 || ok=0
        [ "$ok" = 1 ] && { echo "✓ staging smoke passed"; exit 0; }
        docker logs --tail 25 "$STAGE_BACKEND" 2>&1 | sed "s/^/    /" | head -30
        exit 1
        ;;
    status)
        echo "  MemAvailable: $(awk "/MemAvailable/{printf \"%d MB\", \$2/1024}" /proc/meminfo 2>/dev/null)"
        ( cd "$STAGE_ROOT" 2>/dev/null && $COMPOSE -p dive-staging -f docker-compose.staging.yml ps 2>/dev/null ) | sed "s/^/  /"
        for c in "$STAGE_BACKEND" "$STAGE_FRONT"; do
            label="$(docker inspect "$c" --format "{{index .Config.Labels \"dive.analyser/sha\"}}" 2>/dev/null)"
            [ -n "$label" ] && echo "  $c sha: ${label:0:7}"
        done
        if [ -d "$SLOCK" ]; then echo "  staging.lock:"; describe_holder | sed "s/^/  /"; fi
        if [ -d "$LOCK" ]; then
            if f="$(holder_file)" && [ -f "$LOCK/${f##*/}" ]; then echo "  deploy.lock: held by the staging run above"
            else echo "  deploy.lock: held by a production deploy"; fi
        fi
        tail -n 3 "$STATE/staging.log" 2>/dev/null | sed "s/^/  /"
        exit 0
        ;;
    logs)
        svc="$1"
        case "$svc" in
            backend) c="$STAGE_BACKEND" ;;
            frontend) c="$STAGE_FRONT" ;;
            postgres) c="$STAGE_PG" ;;
            nginx) c="$STAGE_NGINX" ;;
            *) echo "✗ service must be backend, frontend, postgres or nginx"; exit 3 ;;
        esac
        docker logs --tail "${LOG_TAIL:-100}" "$c" 2>&1
        exit 0
        ;;
esac
'
# The server script is a single-quoted heredoc: a stray apostrophe in the
# body truncates it silently (bash -n still passes). Assert both ends.
case "$staging_server_script" in
    *"set -uo pipefail"*"esac"*) ;;
    *) ci_die "the embedded server script is truncated — check for an apostrophe in its body" ;;
esac

# ------------------------------------------------------------------- actions

case "$cmd" in
    up)
        resolve_ref
        gate_unmerged
        # Door binding: merged refs open the LAN door; unmerged refs (trusted
        # or not) keep it loopback-only so the browser never sends
        # production cookies to the PR-controlled backend (cookies ignore
        # ports but not hostnames).
        if [ "$IS_MERGED" = 1 ]; then DOOR_MODE=lan; else DOOR_MODE=loopback; fi
        if [ "$IS_MERGED" = 1 ] || [ "$TRUST_CODE" = 1 ]; then CREDS_MODE=1; else CREDS_MODE=0; fi
        ci_step "staging: stream $SHORT to $SERVER_HOSTNAME"
        # Only deploy-relevant trees need to cross; the whole tracked tree is
        # small and keeps build contexts intact (backend/, frontend/, nginx/,
        # docker-compose.staging.yml, .dockerignore files).
        bash "$SCRIPT_DIR/checkhost.sh" --scope ship --target server --brief \
            || ci_warn "preflight FAIL lines above are advisory"
        run_on_server "$staging_server_script" precheck \
            || ci_die "staging cannot start now (see message above)"
        # Each run streams into its own directory on the server; nothing is
        # locked from here. The server-side up process takes the locks,
        # installs this directory under them and releases them itself, so a
        # client that dies (closed laptop, dropped ssh) cannot drop a lock
        # under a build that is still running, nor remove one it does not own.
        RUN_ID="$(date -u +%Y%m%dT%H%M%S)-$$-$RANDOM"
        remote_dir="DIVE_STAGING_ROOT=$(printf '%q' "${DIVE_STAGING_ROOT:-}"); R=\"\${DIVE_STAGING_ROOT:-\$HOME/dive-staging}/incoming/$RUN_ID\"; set -e"
        # Until up starts, a failed stream leaves only this directory behind.
        trap 'run_on_server "$staging_server_script" discard "$RUN_ID" >/dev/null 2>&1 || true' EXIT
        git -C "$ROOT" archive --format=tar "$SHA" \
            | pipe_to_server "$remote_dir; mkdir -p \"\$R/src\" && LC_ALL=C tar -x -C \"\$R/src\"" \
            || ci_die "could not stage $SHORT on the server"
        # Trusted configuration and helpers, streamed from the INVOKING
        # checkout (not the staged ref): the compose file, the nginx front
        # door and ci/lib.sh (sourced by the server script for
        # ci_run/ci_wait_http) stay under operator control even when staging
        # unmerged PR code. Runtime secret mounts (nginx/ssl) live outside
        # the staged tree.
        COPYFILE_DISABLE=1 tar -cf - -C "$ROOT" docker-compose.staging.yml nginx/staging.conf ci/lib.sh \
            | pipe_to_server "$remote_dir; mkdir -p \"\$R/trusted\" && tar -x -C \"\$R/trusted\"" \
            || ci_die "could not stream the trusted staging configuration"
        trap - EXIT   # from here the up process owns the run directory
        run_on_server "$staging_server_script" up "$SHA" "$SHORT" "$DATA_MODE" "$DOWN_AFTER_SMOKE" "$FORCE" "$CREDS_MODE" "$DOOR_MODE" "$RUN_ID"
        ;;
    down)
        run_on_server "$staging_server_script" down "$([ "$PURGE" = 1 ] && echo 1 || echo 0)"
        ;;
    smoke)
        run_on_server "$staging_server_script" smoke
        ;;
    status)
        run_on_server "$staging_server_script" status
        ;;
    logs)
        LOG_TAIL="$LOG_TAIL" run_on_server "$staging_server_script" logs "$LOG_SERVICE"
        ;;
    unlock)
        run_on_server "$staging_server_script" unlock
        ;;
    __server)
        bash -s -- "${SERVER_ARGS[@]}" <<<"$staging_server_script"
        ;;
esac
