#!/usr/bin/env bash
# Tell the operator when clip triage breaks, before a reviewer does.
#
# Cron on deb-serv (docs/TRIAGE_TELEMETRY.md):
#   */15 * * * * /home/mcauchy/dive-analyser/ops/triage-health.sh >>/home/mcauchy/.cache/dive-ci/triage-health.log 2>&1
#
# backend/scripts/triage_health.py finds the problems. This script remembers
# what was already reported: one message when a problem starts, one when the
# previews are back. Stalls are only seen while someone reviews, so silence does
# not prove a fix: no "solved" message, and a new report at most every 12 h.
set -euo pipefail

LIVE="$(cd "$(dirname "$0")/.." && pwd)"
STATE="${DIVE_TRIAGE_STATE:-$HOME/.cache/dive-ci/triage-health}"
REPEAT_STALLS_MIN=720
FAILED_CHECKS_BEFORE_ALERT=3   # a deploy or a restart can cost one check

mkdir -p "$STATE"
# Recorded only once Telegram accepted it, so a lost message is sent again.
report() { # <key> <text>
    [[ -e "$STATE/$1" ]] && return 0
    echo "$(date -u +%FT%TZ) $1: $2"
    "$LIVE/ops/notify.sh" "Dive Analyzer triage: $2" && : >"$STATE/$1"
}

if ! found="$(timeout 120 docker exec dive-analyser-backend-1 python scripts/triage_health.py)"; then
    failures=$(($(cat "$STATE/failures" 2>/dev/null || echo 0) + 1))
    echo "$failures" >"$STATE/failures"
    if ((failures >= FAILED_CHECKS_BEFORE_ALERT)); then
        report check "the health check itself failed $failures times in a row (ops/triage-health.sh on the server)." || true
    fi
    exit 0
fi
rm -f "$STATE/failures" "$STATE/check"

find "$STATE" -name stalls -mmin "+$REPEAT_STALLS_MIN" -delete
while IFS=$'\t' read -r key text; do
    [[ -z "$key" ]] || report "$key" "$text" || true
done <<<"$found"

if [[ -e "$STATE/previews" ]] && ! grep -q '^previews' <<<"$found"; then
    "$LIVE/ops/notify.sh" "Dive Analyzer triage: the missing previews are back." && rm -f "$STATE/previews" || true
fi
