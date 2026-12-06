#!/bin/bash
# Nightly staging gate: validate origin/master on the staging stack before
# users see the next release.
#
# Runs from cron on deb-serv (docs/STAGING.md). Idempotent: when the target is
# unchanged since the last green run, it exits quietly. On success the staging
# stack is torn down (--down-after-smoke in ci/staging.sh); on failure the
# stack is LEFT UP for debugging and rc=1 is logged — check
# ~/.cache/dive-ci/nightly-staging.log and `ci/staging.sh status`.
#
# Pair it with a deploy window (DIVE_CD_WINDOW in docs/CD.md) so merges
# produced during the day are validated at night and shipped from the same
# commit they were tested against.

set -uo pipefail

LIVE="${DIVE_LIVE_DIR:-$HOME/dive-analyser}"
LOG="$HOME/.cache/dive-ci/nightly-staging.log"
STATE="$HOME/.cache/dive-ci/nightly-staging.state"

mkdir -p "$HOME/.cache/dive-ci"
log() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >>"$LOG"; }

cd "$LIVE" 2>/dev/null || { log "live dir $LIVE missing"; exit 0; }

git fetch --quiet --prune --tags origin 2>/dev/null \
    || { log "fetch failed - cannot reach GitHub"; exit 0; }

target="$(git rev-parse origin/master 2>/dev/null)" || { log "no origin/master ref"; exit 0; }

if [ -f "$STATE" ] && [ "$(cat "$STATE" 2>/dev/null)" = "$target" ]; then
    exit 0   # same master already staged green; keep cron logs small
fi

log "staging ${target:0:7}"
# The live dir serves deploys and must never be modified: ci/staging.sh only
# reads it (git fetch / git archive), never checks anything out in it.
DIVE_STAGING_GIT_ROOT="$LIVE" DIVE_CI_TIMEOUT=1800 \
    "$LIVE/ci/staging.sh" up --ref "$target" --data full --down-after-smoke
rc=$?

if [ "$rc" -eq 0 ]; then
    printf '%s' "$target" >"$STATE"
    log "staging finished (rc=0) - origin/master validated"
else
    rm -f "$STATE"
    log "staging finished (rc=$rc) - staging stack LEFT UP for debugging: ci/staging.sh logs backend"
fi
exit 0
