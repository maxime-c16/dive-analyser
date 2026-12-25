#!/bin/bash
# dive-analyser CI gate.
#
# Why this exists in this shape
# ----------------------------
# GitHub is the authoritative gate; the local pre-push hook defaults to fast.
# Each hosted runner runs one tier, or one part of it; local/deploy gates stay
# serial unless told otherwise:
#   DIVE_CI_WORKERS=4   test processes at once (frontend, backend, postgres, agent)
#   DIVE_CI_PART=2/5    only that part of the suite (ci/shard.py splits it)
#
# The host is small (2 CPU, ~1.9 GB free RAM, production stack co-resident),
# so checks are ordered by cost and the cheap ones run first. A typo should
# fail in seconds, not after the three-minute backend suite.
#
# Usage:
#   ci/gate.sh                    # fast + frontend + backend + agent
#   ci/gate.sh fast               # static guards only (~1s)
#   ci/gate.sh frontend           # single-worker vitest + production build
#   ci/gate.sh backend            # isolated pytest, zero failures
#   ci/gate.sh agent              # portable Mac-agent tests
#   ci/gate.sh images             # docker build of the deployable images
#   ci/gate.sh all                # everything
#   ci/gate.sh tiers -- <paths>   # print the tiers needed for those changed paths
#
# Exit code is 0 only if every selected tier passed.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=ci/lib.sh
. "$SCRIPT_DIR/lib.sh"

ROOT="$(ci_repo_root)"
export CI=true NO_COLOR=1
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
export NODE_OPTIONS="${NODE_OPTIONS:---max-old-space-size=768}"

# git exports GIT_DIR/GIT_INDEX_FILE (and friends) into hook environments.
# Child commands that run `git` with an explicit `-C <path>` (release-notes
# scoring against temp fixture repos, backend/git-spawning tests) inherit
# those vars, which override -C and silently redirect staging/commits into
# the real repository. Gate children always operate on explicit PATHs, so
# the hook's plumbing vars are dropped environment-wide here.
unset GIT_DIR GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES \
      GIT_WORK_TREE GIT_COMMON_DIR GIT_PREFIX GIT_QUARANTINE_PATH GIT_GRAFT_FILE \
      GIT_INDEX_VERSION GIT_SHARED_REPOSITORY 2>/dev/null || true

# Path selection is shared with GitHub through ci/select-tiers.py.

# ===========================================================================
# Tier: fast — static guards. Only dependency: pinned ruff (cached venv).
# ===========================================================================
tier_fast() {
    ci_step "fast: static guards"
    local failures=0 warns=0
    if ci_ruff; then
        ci_run python-lint "$CI_RUFF" check --no-cache --ignore-noqa "$ROOT" || failures=$((failures+1))
    else
        failures=$((failures+1))
    fi
    # Only the pre-push hook turns these off, for a push that cannot break them.
    if [ "${DIVE_CI_SELF_TESTS:-1}" = 1 ]; then
        DIVE_CI_RUFF="$CI_RUFF" ci_run gate-self-tests python3 "$ROOT/ci/run-tests.py" || failures=$((failures+1))
    fi
    set -- validate
    if [ -n "${DIVE_CI_PR_BASE:-}" ]; then
        set -- "$@" --base "$DIVE_CI_PR_BASE"
        ci_run source-inputs python3 "$ROOT/ci/check-source-inputs.py" "$DIVE_CI_PR_BASE" || failures=$((failures+1))
    fi
    ci_run release-notes python3 "$ROOT/ci/release-notes.py" "$@" || failures=$((failures+1))
    local note rc

    # -- shell syntax of every script the pipeline depends on --------------
    note="shell scripts parse"
    rc=0
    local s
    while IFS= read -r s; do
        bash -n "$ROOT/$s" 2>/dev/null || { rc=1; ci_err "syntax error: $s"; }
    done < <(git -C "$ROOT" ls-files '*.sh' | grep -vE '^(\.git|node_modules)/')
    if [ "$rc" -eq 0 ]; then
        ci_ok "$note"
    else
        ci_err "$note"; failures=$((failures+1))
    fi

    # -- compose file still resolves ---------------------------------------
    note="docker-compose.yml resolves"
    if ( cd "$ROOT" && ci_compose config -q ) >/dev/null 2>&1; then
        ci_ok "$note"
    else
        ci_err "$note — 'ci_compose config' failed"; failures=$((failures+1))
    fi

    # Compose's resolved build definitions must point at existing Dockerfiles.
    note="compose build contexts exist"
    local config_file
    config_file=$(mktemp)
    if ci_compose config >"$config_file" 2>/dev/null &&
       python3 - "$config_file" "$ROOT" <<'PYCODE'
import sys
from pathlib import Path
import yaml
with open(sys.argv[1]) as stream:
    doc = yaml.safe_load(stream)
for service in doc["services"].values():
    build = service.get("build")
    if build:
        context = build if isinstance(build, str) else build.get("context", ".")
        dockerfile = "Dockerfile" if isinstance(build, str) else build.get("dockerfile", "Dockerfile")
        path = Path(sys.argv[2]) / context / dockerfile
        if not path.is_file():
            raise SystemExit(f"missing compose Dockerfile: {path}")
PYCODE
    then
        ci_ok "$note"
    else
        ci_err "$note (requires Python PyYAML)"; failures=$((failures+1))
    fi
    unlink "$config_file"

    # -- no TLS private keys or real .env files tracked in git -------------
    # frontend/.env is intentionally tracked (VITE_* build-time constants,
    # no secrets) so it is allowlisted.
    note="no secrets tracked in git"
    rc=0
    local leaked
    leaked="$(git -C "$ROOT" ls-files \
        | grep -vE '(\.env\.example$|^frontend/\.env$)' \
        | grep -E '(^|/)\.env$|^nginx/ssl/' || true)"
    if [ -n "$leaked" ]; then
        while IFS= read -r leaked; do ci_err "tracked: $leaked"; done <<<"$leaked"
        rc=1
    fi
    if [ "$rc" -eq 0 ]; then
        ci_ok "$note"
    else
        ci_err "$note"; failures=$((failures+1))
    fi

    # -- known wart, reported but not blocking ----------------------------
    # The root Dockerfile COPYs package*.json but there is no package.json at
    # the repo root, so it cannot build. Nothing references it as a build
    # context; flagging rather than failing so the gate can go green today.
    note="root Dockerfile is buildable"
    if [ -f "$ROOT/Dockerfile" ] && [ ! -f "$ROOT/package.json" ] \
       && grep -qE '^\s*COPY\s+package\*?\.json' "$ROOT/Dockerfile"; then
        ci_warn "root Dockerfile cannot build (COPY package*.json with no package.json at repo root) — known issue, not blocking"
        warns=$((warns+1))
    else
        ci_ok "$note"
    fi

    if [ "$failures" -gt 0 ]; then
        ci_record fast FAIL "$failures check(s) failed"
        return 1
    fi
    ci_record fast PASS "static guards clean${warns:+ (${warns} known warning(s))}"
    return 0
}

# The files of this runner's part, one per line; everything when unsplit.
part_of() {
    if [ -n "${DIVE_CI_PART:-}" ]; then
        python3 "$SCRIPT_DIR/shard.py" "$1" "$DIVE_CI_PART"
    else
        printf '%s' "${2:-}"
    fi
}

# ===========================================================================
# Tier: frontend — vitest, then tsc and the production bundle. A split run
# leaves those two to the `bundle` tier, on its own runner.
# ===========================================================================
tier_frontend() {
    ci_step "frontend: vitest${DIVE_CI_PART:+ (part $DIVE_CI_PART)}"
    local report list
    report="$(ci_cache_dir)/logs/frontend-junit.xml"

    if ! ci_have npm; then ci_record frontend FAIL "npm not installed"; return 1; fi
    list="$(part_of frontend)" || { ci_record frontend FAIL "cannot split the suite"; return 1; }

    ci_frontend_ready || ci_frontend_install

    # `npm test` is `vitest` in watch mode and would hang forever, so always
    # invoke the non-watch binary.
    #
    # This must run with CWD=frontend/: vitest resolves vite.config.ts,
    # setupFiles and the test glob relative to CWD, not to --prefix. Running
    # from the repo root silently collects the wrong files and skips
    # src/test/setup.ts.
    if [ -n "${DIVE_CI_WORKERS:-}${DIVE_CI_PART:-}" ]; then
        local workers="${DIVE_CI_WORKERS:-1}"
        rm -f "$report"
        # Test file names hold no spaces: the list is meant to split.
        # shellcheck disable=SC2086
        ( cd "$ROOT/frontend" && ci_run frontend-vitest npx vitest run \
            --maxWorkers="$workers" --minWorkers="$workers" \
            --reporter=default --reporter=junit --outputFile.junit="$report" $list ) \
            || { ci_record frontend FAIL "vitest failed"; return 1; }
        # vitest ignores a file name it does not find.
        if [ -n "${DIVE_CI_PART:-}" ]; then
            python3 "$SCRIPT_DIR/shard.py" frontend "$DIVE_CI_PART" --check "$report" \
                || { ci_record frontend FAIL "some test files did not run"; return 1; }
            ci_record frontend PASS "unit tests clean (part $DIVE_CI_PART)"
            return 0
        fi
    else
        ci_run frontend-vitest \
            bash -c 'cd "$1" && CI=true NO_COLOR=1 npm run --silent test:ci' \
            _ "$ROOT/frontend" \
            || { ci_record frontend FAIL "vitest failed"; return 1; }
    fi

    ci_run frontend-build \
        bash -c 'cd "$1" && NO_COLOR=1 npm run --silent build' \
        _ "$ROOT/frontend" \
        || { ci_record frontend FAIL "production build failed"; return 1; }

    ci_record frontend PASS "unit tests + TypeScript + production bundle clean"
    return 0
}

# `npm run build` in two halves at the same time (hosted runners only).
tier_bundle() {
    ci_step "bundle: TypeScript + production bundle"
    if ! ci_have npm; then ci_record bundle FAIL "npm not installed"; return 1; fi
    ci_frontend_ready || ci_frontend_install
    cd "$ROOT/frontend" || return 1
    local types rc=0
    # tsc checks again only what changed since the file it finds here, by content.
    ci_run frontend-types npx tsc --incremental --tsBuildInfoFile test-results/types/tsc.json &
    types=$!
    ci_run frontend-bundle npx vite build || { rc=1; ci_err "production bundle failed"; }
    wait "$types" || { rc=1; ci_err "TypeScript failed"; }
    # Hosted Macs split the player specs without asking Playwright.
    npx playwright test --config playwright.playback.config.ts --list | python3 "$SCRIPT_DIR/shard.py" --listed \
        || { rc=1; ci_err "ci/shard.py and Playwright disagree on the player specs"; }
    if [ "$rc" -ne 0 ]; then ci_record bundle FAIL "TypeScript, production bundle or player spec list failed"; return 1; fi
    ci_record bundle PASS "TypeScript + production bundle clean"
}

# ===========================================================================
# Tier: backend — all portable API/service tests. No failure baseline.
# ===========================================================================

tier_backend() {
    ci_step "backend: isolated pytest (zero failures required)${DIVE_CI_PART:+ (part $DIVE_CI_PART)}"
    local list
    list="$(part_of backend tests/)" || { ci_record backend FAIL "cannot split the suite"; return 1; }
    ci_backend_python
    local result="$(ci_cache_dir)/logs/backend-results.json" rc=0
    mkdir -p "$(dirname "$result")"
    # Overwrite stale results before launching; a crashed run cannot reuse a pass.
    printf '{}' >"$result"
    ( cd "$ROOT/backend" &&
      export DATABASE_URL="sqlite:///:memory:" AUTO_IMPORT=false DB_TEST=0
      export PYTHONPATH="$ROOT:$ROOT/backend" DIVE_CI_RESULT_FILE="$result"
      # shellcheck disable=SC2086 # test file names hold no spaces
      ci_run backend-pytest "$CI_BACKEND_PYTHON" -m pytest $list \
        --junitxml="$(ci_cache_dir)/logs/backend-junit.xml" \
        -p ci.pytest_results -p ci.pytest_fork -m "not performance" -q --tb=short \
        --strict-markers --asyncio-mode=auto \
        -W error::pytest.PytestUnhandledCoroutineWarning
    ) || rc=$?
    "$CI_BACKEND_PYTHON" "$ROOT/ci/check-results.py" "$result" "$rc" \
        || { ci_record backend FAIL "failures or incomplete run"; return 1; }
    ci_record backend PASS "zero failures; complete run"
}

# Portable agent logic: no Photos library, credentials, network or transcodes.
tier_agent() {
    ci_step "agent: caption parsing, sync, ingest and source-vault safety"
    ci_agent_python
    ( cd "$ROOT/mac-agent" &&
      export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"
      ci_run agent-pytest "$CI_AGENT_PYTHON" -m pytest tests/ -q --tb=short -p ci.pytest_fork \
        --junitxml="$(ci_cache_dir)/logs/agent-junit.xml" \
        --strict-markers --asyncio-mode=auto \
        -W error::pytest.PytestUnhandledCoroutineWarning
    ) || { ci_record agent FAIL "portable agent tests failed"; return 1; }
    ci_record agent PASS "agent tests clean with isolated native boundaries"
}

# Hosted Macs keep Playwright, WebKit and the clips as one disk image
# (DIVE_CI_DEPS_IMAGE): mounting it takes a second, unpacking its files ten.
# Without it, or if it does not mount, the tier installs them.
deps_attach() {
    [ -f "$DIVE_CI_DEPS_IMAGE" ] || return 0
    local mount
    mount="$(ci_cache_dir)/deps"
    mkdir -p "$mount"
    if ! hdiutil attach -quiet -nobrowse -readonly -noverify -mountpoint "$mount" "$DIVE_CI_DEPS_IMAGE"; then
        ci_warn "cannot mount $DIVE_CI_DEPS_IMAGE; installing instead"
        return 0
    fi
    ln -s "$mount/node_modules" "$ROOT/frontend/node_modules"
    mkdir -p "$ROOT/frontend/test-results"
    cp -R "$mount/playback-media" "$ROOT/frontend/test-results/"
    export PLAYWRIGHT_BROWSERS_PATH="$mount/ms-playwright"
}

deps_save() {
    local content
    content="$(mktemp -d)"
    mv "$ROOT/frontend/node_modules" "$ROOT/frontend/test-results/playback-media" "$HOME/Library/Caches/ms-playwright" "$content/"
    mkdir -p "$(dirname "$DIVE_CI_DEPS_IMAGE")"
    # Uncompressed (the cache compresses it), and written without mounting it:
    # `hdiutil create` copies file by file, which took minutes.
    hdiutil makehybrid -quiet -hfs -hfs-volume-name dive-ci-deps -o "$DIVE_CI_DEPS_IMAGE" "$content" \
        || ci_warn "cannot save the dependencies; the next run installs them again"
}

# Only Playwright, at the locked version: all a runner needs that gets the page
# from another job.
playwright_install() {
    ci_log "installing Playwright"
    local folder version
    folder="$(mktemp -d)"
    version="$(node -p 'require(process.argv[1]).packages["node_modules/@playwright/test"].version' "$ROOT/frontend/package-lock.json")" \
        && npm install --prefix "$folder" --no-audit --no-fund "@playwright/test@$version" \
        && mv "$folder/node_modules" "$ROOT/frontend/node_modules" || ci_die "cannot install Playwright"
}

PLAYER_PAGE_BUILD=(node node_modules/vite/bin/vite.js build --config vite.playback.config.ts)

# The page the specs open, on port 5175. DIVE_CI_PLAYER_PAGE names the artifact
# of this workflow run that holds it; otherwise it is built here.
player_page_serve() {
    if [ -z "${DIVE_CI_PLAYER_PAGE:-}" ]; then
        "${PLAYER_PAGE_BUILD[@]}" && exec node node_modules/vite/bin/vite.js preview --config vite.playback.config.ts \
            --host 127.0.0.1 --port 5175 --strictPort
        return 1
    fi
    local tries=0
    until gh run download "$GITHUB_RUN_ID" --repo "$GITHUB_REPOSITORY" --name "$DIVE_CI_PLAYER_PAGE" \
        --dir test-results/playback-page; do
        tries=$((tries+1))
        [ "$tries" -lt 60 ] || return 1
        sleep 1
    done
    exec python3 -m http.server 5175 --bind 127.0.0.1 --directory test-results/playback-page
}

# ===========================================================================
# Tier: page — build that page for the runners of the playback tier.
# ===========================================================================
tier_page() {
    ci_step "page: what the player specs open"
    ci_frontend_ready || ci_frontend_install
    cd "$ROOT/frontend" || return 1
    ci_run player-page "${PLAYER_PAGE_BUILD[@]}" || { ci_record page FAIL "cannot build the player's page"; return 1; }
    ci_record page PASS "player page built"
}

# ===========================================================================
# Tier: playback — the clip player in real WebKit (desktop + iPhone), on media
# synthesized by e2e/fixtures/playbackMedia.ts and a mocked API. ~2 min.
# ===========================================================================
tier_playback() {
    ci_step "playback: WebKit player specs on synthesized media"
    if ! ci_have npm; then ci_record playback FAIL "npm not installed"; return 1; fi
    if [ -n "${DIVE_CI_DEPS_IMAGE:-}" ]; then deps_attach; fi
    if ! ci_have ffmpeg && [ ! -d "$ROOT/frontend/test-results/playback-media" ]; then
        ci_record playback FAIL "ffmpeg not installed (it synthesizes the test clips)"; return 1
    fi

    if [ -n "${DIVE_CI_PLAYER_PAGE:-}" ]; then
        [ -d "$ROOT/frontend/node_modules" ] || playwright_install
    else
        ci_frontend_ready || ci_frontend_install
    fi
    cd "$ROOT/frontend" || return 1
    node -e 'process.exit(require("fs").existsSync(require("@playwright/test").webkit.executablePath()) ? 0 : 1)' \
        || ci_run playback-webkit npx playwright install webkit \
        || { ci_record playback FAIL "cannot install Playwright WebKit"; return 1; }
    # The page gets ready while Playwright and WebKit start.
    local server
    mkdir -p "$(ci_cache_dir)/logs"
    player_page_serve >"$(ci_cache_dir)/logs/playback-page.log" 2>&1 &
    server=$!

    # WebKit decodes in software here, and the specs time what a viewer waits
    # for: DIVE_CI_WORKERS is for machines with nothing else to do.
    local report list
    report="$(ci_cache_dir)/logs/playback-junit.xml"
    set -- node node_modules/@playwright/test/cli.js test --config playwright.playback.config.ts \
        --workers "${DIVE_CI_WORKERS:-1}"
    if [ -n "${DIVE_CI_PART:-}" ]; then
        list="$(ci_cache_dir)/playback-tests.txt"
        python3 "$SCRIPT_DIR/shard.py" playback "$DIVE_CI_PART" >"$list" \
            || { ci_record playback FAIL "cannot split the suite"; return 1; }
        set -- "$@" --test-list "$list"
    fi
    rm -f "$report"
    local rc=0
    PLAYBACK_BASE_URL=http://127.0.0.1:5175 PLAYBACK_JUNIT="$report" ci_run playback-specs "$@" || rc=1
    # Still ours at the end: not some other server on that port.
    if ! kill "$server" 2>/dev/null; then
        tail -20 "$(ci_cache_dir)/logs/playback-page.log"
        ci_record playback FAIL "cannot get or serve the player's page"; return 1
    fi
    if [ "$rc" -ne 0 ]; then
        ci_record playback FAIL "player specs failed (traces: frontend/test-results/playback)"; return 1
    fi
    if [ -n "${DIVE_CI_PART:-}" ]; then
        python3 "$SCRIPT_DIR/shard.py" playback "$DIVE_CI_PART" --check "$report" \
            || { ci_record playback FAIL "some player specs did not run"; return 1; }
    fi
    if [ -n "${DIVE_CI_DEPS_IMAGE:-}" ] && [ ! -f "$DIVE_CI_DEPS_IMAGE" ]; then deps_save; fi

    ci_record playback PASS "player specs pass in desktop and iPhone WebKit"
    return 0
}

# ===========================================================================
# Tier: images — prove the deployable images actually build.
# ===========================================================================
tier_images() {
    ci_step "images: docker build"
    # The daemon, not the client, is what breaks builds. Preflight fails fast
    # with a readable message instead of docker-native errors further down.
    if ! bash "$SCRIPT_DIR/checkhost.sh" --scope images --quiet; then
        ci_record images FAIL "host preflight failed — build on deb-serv (ci/ship.sh) or fix this host (docker daemon/compose/tools)"
        return 1
    fi
    if ! ci_have docker; then ci_record images FAIL "docker not available"; return 1; fi
    # Hosted runners build one image each (DIVE_CI_PART=frontend|backend).
    local rc=0 only="${DIVE_CI_PART:-}" tag
    tag="ci-build-$(git -C "$ROOT" rev-parse --short HEAD)-$$"
    case "$only" in ''|frontend|backend) ;; *) ci_record images FAIL "unknown image '$only'"; return 1 ;; esac

    # Frontend production image. This is the artifact that actually gets
    # deployed (compose references it by tag and has no build section for it),
    # so it is the one whose breakage would actually bite.
    if [ "$only" != backend ]; then
        local proxies
        ci_run proxy-config bash "$SCRIPT_DIR/check-proxies.sh" &
        proxies=$!
        ci_run image-frontend \
            docker build -f "$ROOT/frontend/Dockerfile.deploy" \
            --build-arg "APP_SHA=$(git -C "$ROOT" rev-parse HEAD)" \
            -t "dive-analyser-frontend:$tag" "$ROOT/frontend" \
            || { rc=1; ci_err "frontend image build failed"; }
        wait "$proxies" || { rc=1; ci_err "proxy configuration rejected"; }
    fi

    if [ "$only" != frontend ]; then
        ci_run image-backend \
            docker build -f "$ROOT/backend/Dockerfile" \
            -t "dive-analyser-backend:$tag" "$ROOT/backend" \
            || { rc=1; ci_err "backend image build failed"; }
    fi

    docker image rm "dive-analyser-frontend:$tag" "dive-analyser-backend:$tag" \
        >/dev/null 2>&1 || true

    if [ "$rc" -ne 0 ]; then
        ci_record images FAIL "docker build or proxy check failed"
        return 1
    fi
    ci_record images PASS "${only:-frontend + backend} image builds"
    return 0
}

# ===========================================================================
# tiers subcommand — used by the pre-push hook to skip untouched components.
# ===========================================================================
cmd_tiers() {
    [ "${1:-}" = "--" ] && shift
    python3 "$SCRIPT_DIR/select-tiers.py" "$@"
}

# ===========================================================================

main() {
    # `tiers` is a subcommand that reports which tiers a set of paths needs.
    if [ "${1:-}" = "tiers" ]; then
        cmd_tiers "${@:2}"
        return 0
    fi

    # Join *all* arguments. The pre-push hook invokes this as
    # `gate.sh fast backend frontend`, so reading only $1 would silently drop
    # every tier after the first and let an ungated change through.
    local spec
    if [ "${1:-}" = --tier ]; then
        # Exactly these tiers, without the static guards: on GitHub those run
        # in a job of their own, which the required check covers too.
        [ "$#" -ge 2 ] || ci_die "usage: ci/gate.sh --tier fast|frontend|bundle|page|playback|backend|agent|postgres|images..."
        spec="${*:2}"
    else
        spec="${*:-default}"
        case "$spec" in
            fast)     spec="fast" ;;
            frontend) spec="fast frontend" ;;
            playback) spec="fast playback" ;;
            backend)  spec="fast backend" ;;
            agent)    spec="fast agent" ;;
            images)   spec="fast images" ;;
            all)      spec="fast frontend playback backend agent images" ;;
            default)  spec="${DIVE_CI_TIERS:-fast frontend backend agent}" ;;
        esac
    fi

    # PostgreSQL is hosted separately; explicit local runs require a disposable DB.
    # Validate the whole spec before doing any work, so a typo costs a second
    # instead of failing three minutes in.
    local t
    for t in $spec; do
        case "$t" in
            fast|frontend|bundle|page|playback|backend|agent|postgres|images) ;;
            *) ci_die "unknown tier: '$t' in '$spec' (use fast|frontend|playback|backend|agent|postgres|images|all|tiers)" ;;
        esac
    done

    mkdir -p "$(ci_cache_dir)"
    exec 9>"$(ci_cache_dir)/gate.lock"
    # A hosted runner has a single gate, and hosted Macs have no flock.
    if [ -z "${GITHUB_ACTIONS:-}" ] || ci_have flock; then
        # Worktrees share this lock. Refusing at once made every agent write its
        # own wait loop. DIVE_CI_LOCK_WAIT=0 refuses, as deploys do.
        local wait="${DIVE_CI_LOCK_WAIT:-900}"
        if ! flock -n 9; then
            [ "$wait" = 0 ] || printf 'another CI gate is running; waiting for it (up to %ss)\n' "$wait" >&2
            { [ "$wait" != 0 ] && flock -w "$wait" 9; } \
                || ci_die "another CI gate is running; retry when it finishes"
        fi
    fi

    printf '%sdive-analyser CI%s  %s%s CPUs · %s\n' \
        "$C_BLU" "$C_OFF" "$C_DIM" "$(getconf _NPROCESSORS_ONLN)" "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"

    local rc_any=0
    for t in $spec; do
        case "$t" in
            fast)     tier_fast     || rc_any=1 ;;
            frontend) tier_frontend || rc_any=1 ;;
            bundle)   tier_bundle   || rc_any=1 ;;
            page)     tier_page     || rc_any=1 ;;
            playback) tier_playback || rc_any=1 ;;
            backend)  tier_backend  || rc_any=1 ;;
            agent)    tier_agent    || rc_any=1 ;;
            postgres) bash "$SCRIPT_DIR/postgres.sh" ${GITHUB_ACTIONS:+--disposable} || rc_any=1 ;;
            images)   tier_images   || rc_any=1 ;;
            *) ci_die "unknown tier: $t" ;;
        esac
        # Fail fast: no point spending three minutes on the backend suite once
        # a syntax error has already sunk the build.
        if [ "$rc_any" -ne 0 ]; then
            ci_err "aborting remaining tiers — earlier tier already failed"
            CI_RESULTS+=("remaining|SKIP|skipped after failure")
            break
        fi
    done

    ci_summary || rc_any=1
    if [ "$rc_any" -ne 0 ]; then
        ci_err "CI FAILED"
        return 1
    fi
    ci_ok "CI passed"
    return 0
}

main "$@"
