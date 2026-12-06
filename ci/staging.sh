#!/bin/bash
# Staging stack: test an exact commit on deb-serv BEFORE merging it to users.
#
#   ci/staging.sh up    [--ref <ref>] [--data full|schema|none] [--down-after-smoke] [--force]
#                       [--i-trust-this-code]
#   ci/staging.sh smoke                       re-run health probes on a running stack
#   ci/staging.sh down    [--purge]           stop it (purge: also drop DB, images, staged code)
#   ci/staging.sh status
#   ci/staging.sh logs    [backend|frontend|postgres|nginx]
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
# overlaps `ci/ship.sh server` and vice versa.
#
# Memory: the stack adds ~0.7-0.8 GB while up. `up` refuses to start it when
# the host has less than DIVE_STAGING_MIN_AVAIL_KB (default 1200000 kB)
# available and staging is not already running — deb-serv is small and already
# busy. Run `ci/staging.sh down` when you are done.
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

usage() { sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'; }

cmd="${1:-}"; [ $# -gt 0 ] && shift
case "$cmd" in
    up|down|smoke|status|logs) ;;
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
            "SHIP_FROM=$(printf '%q' "$SHIP_FROM") DIVE_COMPOSE_CMD=$(printf '%q' "${DIVE_COMPOSE_CMD:-}") DIVE_STAGING_ROOT=$(printf '%q' "${DIVE_STAGING_ROOT:-}") DIVE_STAGING_MIN_AVAIL_KB=$(printf '%q' "${DIVE_STAGING_MIN_AVAIL_KB:-}") DIVE_STAGING_LAN_IP=$(printf '%q' "${DIVE_STAGING_LAN_IP:-}") DIVE_CI_TIMEOUT=$(printf '%q' "${DIVE_CI_TIMEOUT:-}") LOG_TAIL=$(printf '%q' "${LOG_TAIL:-}") bash -s -- $quoted" <<<"$script"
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
# the invoking checkout (up and smoke need them). Guarded: down/status/logs
# work without it. NEVER source anything under src/ — that tree may contain
# unmerged, untrusted code.
if [ -f "$STAGE_ROOT/ci/lib.sh" ]; then
    . "$STAGE_ROOT/ci/lib.sh"
    set +e
fi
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
memory_guard() {
    local want_force="${1:-0}" avail
    avail="$(awk "/MemAvailable/{print \$2}" /proc/meminfo 2>/dev/null || echo 999999999)"
    if [ "$want_force" != 1 ] \
        && ! staging_stack_running \
        && [ "$avail" -lt "${DIVE_STAGING_MIN_AVAIL_KB:-1200000}" ]; then
        echo "✗ only ${avail} kB MemAvailable — the staging stack needs ~800 MB."
        echo "  Free memory first (e.g. ci/staging.sh down --purge, or stop big containers),"
        echo "  or pass --force to start it anyway."
        exit 3
    fi
    [ "$want_force" = 1 ] \
        && echo "! --force: starting below the memory guard (${avail} kB available)"
    return 0
}

sub="$1"; shift
case "$sub" in
    acquire)
        # Taken by the client BEFORE streaming, so a concurrent up can never
        # replace the staged tree (or build it under another run) and label
        # one SHA with commits from another. Released by the up branch EXIT
        # trap, or by `release` when the client dies in between.
        SLOCK="$STATE/staging.lock"; LOCK="$STATE/deploy.lock"
        mkdir "$SLOCK" 2>/dev/null || { echo "✗ another staging run holds $SLOCK (remove it if stale)"; exit 3; }
        mkdir "$LOCK" 2>/dev/null \
            || { echo "✗ a production deploy holds $LOCK — retry when it finishes"; rmdir "$SLOCK"; exit 3; }
        echo "locks held"
        exit 0
        ;;
    release)
        rmdir "$STATE/staging.lock" 2>/dev/null
        rmdir "$STATE/deploy.lock" 2>/dev/null
        exit 0
        ;;
    up)
        sha="$1"; short="$2"; data_mode="$3"; down_after="$4"; force="$5"; creds="$6"; door="$7"; locked="$8"
        LOCK="$STATE/deploy.lock"; SLOCK="$STATE/staging.lock"
        if [ "$locked" = 1 ]; then
            # The client acquired both locks before streaming (acquire):
            # verify they still exist so a cleared lock is caught early.
            [ -d "$SLOCK" ] && [ -d "$LOCK" ] \
                || { echo "✗ staging locks vanished mid-run — aborting"; exit 3; }
        else
            mkdir "$SLOCK" 2>/dev/null || { echo "✗ another staging run holds $SLOCK (remove it if stale)"; exit 3; }
            # Serialize with production deploys: never build/serve staging while a
            # prod deploy swaps containers (and never let a deploy rebuild under us).
            mkdir "$LOCK" 2>/dev/null \
                || { echo "✗ a production deploy holds $LOCK — retry when it finishes"; rmdir "$SLOCK"; exit 3; }
        fi
        cleanup() { rmdir "$LOCK" 2>/dev/null; rmdir "$SLOCK" 2>/dev/null; }
        trap cleanup EXIT

        [ -d "$STAGE_ROOT/src/backend" ] || { echo "✗ staged code missing at $STAGE_ROOT/src"; exit 3; }
        [ -f "$STAGE_ROOT/docker-compose.staging.yml" ] || { echo "✗ trusted docker-compose.staging.yml missing at $STAGE_ROOT (stream it from a checkout that has ci/staging.sh)"; exit 3; }
        [ -f "$STAGE_ROOT/nginx/staging.conf" ] || { echo "✗ trusted nginx/staging.conf missing at $STAGE_ROOT"; exit 3; }
        memory_guard "$force"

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
        run_on_server "$staging_server_script" acquire \
            || ci_die "could not acquire the staging locks (see message above)"
        # Release the server locks if the client dies between acquire and the
        # up run; the up branch's own EXIT trap releases them afterwards.
        trap 'run_on_server "$staging_server_script" release >/dev/null 2>&1 || true' EXIT
        git -C "$ROOT" archive --format=tar "$SHA" \
            | pipe_to_server 'set -e; R="$HOME/dive-staging"; rm -rf "$R/src.incoming"; mkdir -p "$R/src.incoming" && LC_ALL=C tar -x -C "$R/src.incoming" && rm -rf "$R/src.old" && { [ ! -d "$R/src" ] || mv "$R/src" "$R/src.old"; } && mv "$R/src.incoming" "$R/src" && rm -rf "$R/src.old"' \
            || ci_die "could not stage $SHORT on the server"
        # Trusted configuration and helpers, streamed from the INVOKING
        # checkout (not the staged ref): the compose file, the nginx front
        # door and ci/lib.sh (sourced by the server script for
        # ci_run/ci_wait_http) stay under operator control even when staging
        # unmerged PR code. Runtime secret mounts (nginx/ssl) live outside
        # the staged tree.
        COPYFILE_DISABLE=1 tar -cf - -C "$ROOT" docker-compose.staging.yml nginx/staging.conf ci/lib.sh \
            | pipe_to_server 'set -e; mkdir -p "$HOME/dive-staging/nginx" "$HOME/dive-staging/ci" && tar -x -C "$HOME/dive-staging"' \
            || ci_die "could not stream the trusted staging configuration"
        run_on_server "$staging_server_script" up "$SHA" "$SHORT" "$DATA_MODE" "$DOWN_AFTER_SMOKE" "$FORCE" "$CREDS_MODE" "$DOOR_MODE" 1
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
esac
