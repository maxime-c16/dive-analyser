#!/bin/bash
# Shared helpers for the dive-analyser CI/CD scripts.
#
# Design constraints this file encodes:
#   * The host is small (2 CPU, ~1.9 GB free RAM). Nothing here runs in
#     parallel by default, and long jobs are niced so the live dive-analyser
#     stack keeps serving traffic while CI runs.
#   * GitHub splits tiers over separate runners and opts in to parallel tests
#     there (DIVE_CI_PART, DIVE_CI_WORKERS); local/deploy gates stay serial.

set -euo pipefail

# ---------------------------------------------------------------- locations

# Repo root, resolved from wherever we were invoked so the scripts work from
# hooks, from any worktree, and from cron.
ci_repo_root() {
    git rev-parse --show-toplevel 2>/dev/null || {
        echo "fatal: not inside a git repository" >&2
        exit 2
    }
}

# Persistent scratch space. Deliberately outside the worktree so caches
# survive branch switches, worktree removal and `git clean`.
ci_cache_dir() {
    printf '%s' "${DIVE_CI_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/dive-ci}"
}

# ------------------------------------------------------------------- output

if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    C_RED=$'\033[0;31m'; C_GRN=$'\033[0;32m'; C_YEL=$'\033[1;33m'
    C_BLU=$'\033[1;34m'; C_DIM=$'\033[2m';    C_OFF=$'\033[0m'
else
    C_RED=''; C_GRN=''; C_YEL=''; C_BLU=''; C_DIM=''; C_OFF=''
fi

ci_log()  { printf '%s[ci]%s %s\n' "$C_DIM" "$C_OFF" "$*" >&2; }
ci_step() { printf '\n%s==>%s %s%s%s\n' "$C_BLU" "$C_OFF" "$C_BLU" "$*" "$C_OFF"; }
ci_ok()   { printf '  %s✓%s %s\n' "$C_GRN" "$C_OFF" "$*"; }
ci_warn() { printf '  %s!%s %s\n' "$C_YEL" "$C_OFF" "$*" >&2; }
ci_err()  { printf '  %s✗%s %s\n' "$C_RED" "$C_OFF" "$*" >&2; }
ci_die()  { ci_err "$*"; exit 1; }

# Niced + log-to-file wrapper. Long jobs write a full log under the cache dir
# so a failure can be inspected after the fact without re-running.
#
#   ci_run <slug> <command...>
ci_run() {
    local slug="$1"; shift
    local logdir; logdir="$(ci_cache_dir)/logs"
    mkdir -p "$logdir"
    local log="$logdir/${slug}.log"

    printf '%s  log:%s %s\n' "$C_DIM" "$C_OFF" "$log"
    local start elapsed rc
    start=$(date +%s)
    set +e
    # Stock macOS has no timeout; hosted Macs have the job's own limit.
    local limit=()
    if ci_have timeout; then limit=(timeout --signal=TERM --kill-after=10s "${DIVE_CI_TIMEOUT:-900}"); fi
    if command nice -n 10 ${limit[@]+"${limit[@]}"} "$@" >"$log" 2>&1; then rc=0; else rc=$?; fi
    tail -20 "$log"
    set -e
    elapsed=$(( $(date +%s) - start ))

    printf '%s  took:%ss%s\n' "$C_DIM" "$elapsed" "$C_OFF"
    return "$rc"
}

# -------------------------------------------------------------- test result

# Accumulates per-tier outcomes so the caller can print one summary.
CI_RESULTS=()

ci_record() {
    # ci_record <tier> <PASS|FAIL|WARN|SKIP> <message>
    CI_RESULTS+=("$1|$2|$3")
}

ci_summary() {
    local tier rc msg bad=0
    printf '\n%s=== SUMMARY ===%s\n' "$C_BLU" "$C_OFF"
    for row in "${CI_RESULTS[@]:-}"; do
        [ -z "$row" ] && continue
        IFS='|' read -r tier rc msg <<<"$row"
        case "$rc" in
            PASS) printf '  %s✓%s %-10s %s\n' "$C_GRN" "$C_OFF" "$tier" "$msg" ;;
            WARN) printf '  %s!%s %-10s %s\n' "$C_YEL" "$C_OFF" "$tier" "$msg" ;;
            SKIP) printf '  %s·%s %-10s %s\n' "$C_DIM" "$C_OFF" "$tier" "$msg" ;;
            *)    printf '  %s✗%s %-10s %s\n' "$C_RED" "$C_OFF" "$tier" "$msg"
                 bad=1 ;;
        esac
    done
    printf '\n'
    return "$bad"
}

# ------------------------------------------------------- dependency caches

# Python environments, one per requirements file and content: a different set
# gets a fresh one, so nothing removed by another branch is retained, and the
# old one stays for worktrees using that set. The interpreter is in the key.
#
#   ci_venv <label> <requirements file>
#
# The backend image runs Python 3.11 and hosted CI 3.12. When python3 is another
# version, uv provides a 3.12: our pinned packages do not install on Homebrew's
# 3.14 (psycopg) nor on the 3.9 of a bare Mac.
#
# The result is in the global CI_VENV rather than on stdout: command
# substitution would swallow any diagnostics printed on the way.
CI_BASE_PYTHON=""
ci_base_python() {
    [ -z "$CI_BASE_PYTHON" ] || return 0
    CI_BASE_PYTHON="$(command -v python3)"
    if ci_have uv && ! python3 -c 'import sys; sys.exit(sys.version_info[:2] not in ((3, 11), (3, 12)))'; then
        CI_BASE_PYTHON="$(uv python find 3.12 2>/dev/null)" \
            || { uv python install --quiet 3.12 && CI_BASE_PYTHON="$(uv python find 3.12)"; } \
            || { ci_err "no Python 3.12 (uv python install 3.12)"; return 1; }
    fi
}

CI_VENV=""
ci_venv() {
    local label="$1" requirements="$2" cache venv stamp reqhash
    cache="$(ci_cache_dir)"
    ci_base_python || return 1
    reqhash="$(ci_python_env_hash "$requirements")"
    venv="$cache/venv-$label-$reqhash"
    stamp="$venv/.requirements.sha256"
    mkdir -p "$cache"
    if [ ! -f "$stamp" ] || [ "$(cat "$stamp")" != "$reqhash" ]; then
        ci_log "installing $label dependencies (first run for this set)"
        # uv installs the same set in seconds. pip stays the fallback, so no
        # host needs it.
        if ci_have uv; then
            [ -x "$venv/bin/python" ] || uv venv --quiet --python "$CI_BASE_PYTHON" "$venv" \
                || { ci_err "$label venv creation failed"; return 1; }
            ci_run "$label-dependencies" uv pip install --quiet --python "$venv/bin/python" -r "$requirements" \
                || { ci_err "$label dependency install failed"; return 1; }
        else
            [ -x "$venv/bin/python" ] || python3 -m venv "$venv" \
                || { ci_err "$label venv creation failed"; return 1; }
            ci_run "$label-dependencies" "$venv/bin/pip" install --quiet --disable-pip-version-check \
                -r "$requirements" || { ci_err "$label dependency install failed"; return 1; }
        fi
        printf '%s' "$reqhash" >"$stamp"
    fi
    [ -x "$venv/bin/python" ] || { ci_err "$label venv has no interpreter at $venv/bin/python"; return 1; }
    CI_VENV="$venv"
}

CI_BACKEND_PYTHON=""
ci_backend_python() {
    ci_venv backend "$(ci_repo_root)/backend/requirements.txt" || ci_die "no backend environment"
    CI_BACKEND_PYTHON="$CI_VENV/bin/python"
}

CI_AGENT_PYTHON=""
ci_agent_python() {
    ci_venv agent "$(ci_repo_root)/ci/requirements-agent.txt" || ci_die "no agent environment"
    CI_AGENT_PYTHON="$CI_VENV/bin/python"
}

# Pinned ruff: the same version on laptops, hosted CI and the deploy host,
# with no global install.
CI_RUFF=""
ci_ruff() {
    ci_venv lint "$(ci_repo_root)/ci/requirements-lint.txt" || return 1
    CI_RUFF="$CI_VENV/bin/ruff"
}

# Frontend node_modules. `npm ci` is the slow part of the frontend tier, so it
# is skipped entirely unless the lockfile moved.
ci_frontend_ready() {
    local root cache stamp lockhash
    root="$(ci_repo_root)"
    cache="$(ci_cache_dir)"
    stamp="$root/frontend/node_modules/.dive-ci.sha256"

    [ -d "$root/frontend/node_modules" ] || return 1
    [ -f "$stamp" ] || return 1

    lockhash="$(ci_frontend_hash "$root")"
    [ "$(cat "$stamp")" = "$lockhash" ] || return 1
    return 0
}

ci_frontend_install() {
    local root cache
    root="$(ci_repo_root)"
    cache="$(ci_cache_dir)"
    [ -d "$cache" ] || mkdir -p "$cache"

    ci_log "installing frontend dependencies (npm ci)"
    ( cd "$root/frontend" && command nice -n 10 npm ci --no-audit --no-fund ) \
        || ci_die "npm ci failed"
    ci_frontend_hash "$root" >"$root/frontend/node_modules/.dive-ci.sha256"
}

# --------------------------------------------------------------- utilities

ci_have() { command -v "$1" >/dev/null 2>&1; }

# Same output either way; stock macOS only has shasum.
ci_sha256() {
    if ci_have sha256sum; then sha256sum "$@"; else shasum -a 256 "$@"; fi
}

# Wait for an HTTP endpoint to answer 200.
#   ci_wait_http <url> <label> [timeout-seconds] [curl extra args...]
ci_wait_http() {
    local url="$1" label="$2" timeout="${3:-60}"; shift 3 || true
    local deadline
    deadline=$(( $(date +%s) + timeout ))
    while [ "$(date +%s)" -lt "$deadline" ]; do
        if curl -fsSk -m 5 "$@" "$url" >/dev/null 2>&1; then
            ci_ok "$label responded 200 ($url)"
            return 0
        fi
        sleep 3
    done
    ci_err "$label never returned 200 within ${timeout}s ($url)"
    return 1
}

ci_frontend_hash() {
    { ci_sha256 "$1/frontend/package-lock.json" "$1/frontend/package.json"; node --version; } | ci_sha256 | cut -d' ' -f1
}

ci_compose() {
    if docker compose version >/dev/null 2>&1; then
        docker compose "$@"
    else
        docker-compose "$@"
    fi
}

# Version the cache scheme so existing in-place environments are not reused.
ci_python_env_hash() {
    { printf 'isolated-venv-v1\n'; cat "$1"; "${CI_BASE_PYTHON:-python3}" -c 'import sys; print(sys.executable); print(sys.version)'; } | ci_sha256 | cut -d' ' -f1
}
