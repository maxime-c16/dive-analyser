#!/bin/bash
# Pull-based CD: deploy origin/master to the live stack once it advances.
#
# Runs from cron on deb-serv (see docs/CD.md). Idempotent and quiet when there
# is nothing to do. Reuses ci/ship.sh's deploy lock, so it can never overlap a
# manual `ci/ship.sh server` or another tick of itself.
#
# A version is only deployed after the release workflow has tagged the commit
# (.github/workflows/release.yml), so the app's "what's new" version is always
# populated. A target without a tag waits for the next tick.
#
# A version that fails MAX_FAILURES times is left alone until master moves, and
# the operator gets one Telegram message (ops/notify.sh). Before that, one bad
# commit was rebuilt all night with nobody told (2026-12-17: five attempts of
# 15 min each). To try it again: `ci/ship.sh server`, or delete the state file.

set -uo pipefail

LIVE="${DIVE_LIVE_DIR:-$HOME/dive-analyser}"
LOG="$HOME/.cache/dive-ci/auto-deploy.log"
FAILURES="$HOME/.cache/dive-ci/auto-deploy.failures"   # "<sha> <count>"
MAX_FAILURES=2
UNSENT="$HOME/.cache/dive-ci/auto-deploy.unsent"   # the failure message, until Telegram takes it

mkdir -p "$HOME/.cache/dive-ci"

log() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >>"$LOG"; }

cd "$LIVE" 2>/dev/null || { log "live dir $LIVE missing"; exit 0; }

git fetch --quiet --prune --tags origin 2>/dev/null \
    || { log "fetch failed - cannot reach GitHub"; exit 0; }

target="$(git rev-parse origin/master 2>/dev/null || true)"
current="$(git rev-parse HEAD 2>/dev/null || true)"
[ -n "$target" ] || { log "no origin/master ref"; exit 0; }

failed_sha="" failed_count=0
[ -f "$FAILURES" ] && read -r failed_sha failed_count <"$FAILURES"
[ "$failed_sha" = "$target" ] || failed_count=0
if [ "${failed_count:-0}" -ge "$MAX_FAILURES" ] && [ "$target" != "$current" ]; then
    # Given up on this version. Only its message may still have to go out.
    [ -f "$UNSENT" ] && "$LIVE/ops/notify.sh" "$(cat "$UNSENT")" 2>/dev/null && rm -f "$UNSENT"
    exit 0
fi

if [ "$target" = "$current" ]; then
    exit 0   # already deployed; keep cron logs small
fi

if ! git describe --tags --exact-match --match 'v*' "$target" >/dev/null 2>&1; then
    log "target ${target:0:7} has no release tag yet - waiting for the next tick"
    exit 0
fi

# Optional release window (server local time), e.g. DIVE_CD_WINDOW="02:00-05:00"
# in the crontab line. Unset = deploy any time (previous behaviour). Outside
# the window the target simply waits for the next tick, so merges made during
# the day ship together in the nightly release. Full rationale: docs/CD.md.
if [ -n "${DIVE_CD_WINDOW:-}" ]; then
    window_min() {
        local hhmm="$1"
        printf '%d' $(( (10#${hhmm%%:*} * 60) + 10#${hhmm#*:} ))
    }
    now_min=$(( 10#$(date +%H) * 60 + 10#$(date +%M) ))
    if [ "$now_min" -lt "$(window_min "${DIVE_CD_WINDOW%%-*}")" ] \
        || [ "$now_min" -ge "$(window_min "${DIVE_CD_WINDOW#*-}")" ]; then
        log "outside deploy window $DIVE_CD_WINDOW - target ${target:0:7} waits"
        exit 0
    fi
fi

# In window mode a deploy must be a commit the nightly staging gate
# validated green (ops/nightly-staging.sh records that SHA in
# nightly-staging.state on success and removes it on failure). A commit
# merged after the nightly smoke waits for the next gate, so the tested
# commit is literally the shipped one. Without a window the poller keeps
# the previous always-deploy behaviour.
if [ -n "${DIVE_CD_WINDOW:-}" ]; then
    STAGE_STATE="$HOME/.cache/dive-ci/nightly-staging.state"
    if [ ! -f "$STAGE_STATE" ]; then
        log "no green nightly staging record - target ${target:0:7} waits"
        exit 0
    fi
    staged="$(cat "$STAGE_STATE" 2>/dev/null)"
    if [ "$staged" != "$target" ]; then
        log "target ${target:0:7} not staged green (last green: ${staged:0:7}) - waiting for the next gate"
        exit 0
    fi
fi

# A staging run takes the same deploy.lock while it builds. If one died
# without releasing it (SIGKILL, power loss), clear it here so a dead staging
# run can never block releases. `unlock` only removes locks whose recorded
# staging owner is provably gone; a live staging run or a production deploy
# keeps its lock and ship.sh below reports it as usual.
if [ -d "$HOME/.cache/dive-ci/deploy.lock" ] && [ -d "$HOME/.cache/dive-ci/staging.lock" ] \
    && [ -x "$LIVE/ci/staging.sh" ]; then
    DIVE_STAGING_GIT_ROOT="$LIVE" "$LIVE/ci/staging.sh" unlock >>"$LOG" 2>&1 || true
fi

log "deploying ${current:0:7} -> ${target:0:7}"
# Pin the exact tagged SHA we just verified. Without --ref, ship.sh re-resolves
# origin/master and could ship a newer, untagged commit if master advances.
output="$(mktemp "${TMPDIR:-/tmp}/dive-auto-deploy.XXXXXX")" || { log "no temporary file"; exit 0; }
trap 'rm -f "$output"' EXIT
"$LIVE/ci/ship.sh" server --ref "$target" 2>&1 | tee "$output"
rc=${PIPESTATUS[0]}
log "deploy finished (rc=$rc)"

if [ "$rc" -eq 0 ]; then
    [ "$failed_count" -gt 0 ] && "$LIVE/ops/notify.sh" "Dive Analyzer: ${target:0:7} is live after $failed_count failed attempt(s)."
    rm -f "$FAILURES" "$UNSENT"
    exit 0
fi

# Someone else is deploying or testing: that says nothing about this version.
if grep -qE 'another deploy holds|another CI gate is running' "$output"; then
    exit 0
fi

failed_count=$((failed_count + 1))
printf '%s %s\n' "$target" "$failed_count" >"$FAILURES"
if [ "$failed_count" -ge "$MAX_FAILURES" ]; then
    reason="$(grep -E '✗|not deployed' "$output" | sed -E $'s/\x1b\\[[0-9;]*m//g; s/^[[:space:]]+//' | head -n 3 | cut -c1-200)"
    printf '%s\n' "Dive Analyzer: ${target:0:7} ($(git log -1 --format=%s "$target" | cut -c1-100)) failed to deploy $failed_count times. Still running ${current:0:7}. No more attempts until master moves.
$reason" >"$UNSENT"
    "$LIVE/ops/notify.sh" "$(cat "$UNSENT")" && rm -f "$UNSENT"
    # Last line on purpose: cron pauses 9 min after a "deploy finished (rc=1)"
    # line, and the fix for this version must not wait for that.
    log "gave up on ${target:0:7} after $failed_count failures - waiting for a new commit"
fi
exit 0
