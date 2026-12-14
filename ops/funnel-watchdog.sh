#!/usr/bin/env bash
# Tailscale Funnel watchdog for the public Dive Analyzer URL.
# Scheduled by ops/systemd/dive-funnel-watchdog.timer (installation is an
# explicit operational step: ops/tailscale/README.md).
#
# After an internet drop, tailscaled reconnects the tailnet on its own but the
# public Funnel ingress can stay dead until Funnel is re-announced
# (2026-10-26: ~35 min outage, fixed by `funnel off` + `funnel --bg`).
#
# One run = one small public request (the static /login page), resolved via
# public DoH so it takes the real internet path instead of MagicDNS. Repairs
# are escalating and rate-limited, then the watchdog gives up and only waits
# for recovery:
#   2 consecutive failures -> re-announce Funnel
#   still down 5 min later -> restart tailscaled, re-announce Funnel
#   still down 15 min later -> stop repairing, notify once
# Each repair is recorded and announced before it runs, and every tailscale
# call has its own time limit: on 1.106 the Funnel commands can take 1-2 min,
# and a run killed by systemd mid-repair used to lose the repair, so the next
# run waited another 15 min and repeated it (2026-12-14: two ~40 min outages,
# each ended by a tailscaled restart).
# Nothing is repaired while the server has no internet at all. Telegram is
# unreachable then too: the outage is recorded and reported, with any message
# that failed to send, on the first run after the connection returns.
set -euo pipefail

PUBLIC_URL="${PUBLIC_URL:-https://dive-analyser.tail32dd14.ts.net/login}"
FUNNEL_TARGET="${FUNNEL_TARGET:-http://127.0.0.1:6091}"
DOH_URL="${DOH_URL:-https://1.1.1.1/dns-query}"
STATE_DIR="${STATE_DIR:-/var/lib/dive-funnel-watchdog}"
FAILS_BEFORE_REPAIR=2
# Wait after the Funnel re-announce before restarting tailscaled, then after
# the restart before giving up.
REANNOUNCE_SETTLE_SECONDS=300
RESTART_SETTLE_SECONDS=900
TAILSCALE_CMD_TIMEOUT=60

mkdir -p "$STATE_DIR"
exec 9>"$STATE_DIR/lock"
flock -n 9 || exit 0

read_state() { cat "$STATE_DIR/$1" 2>/dev/null || echo "${2-0}"; }
write_state() { echo "$2" >"$STATE_DIR/$1"; }
log() { echo "funnel-watchdog: $*"; }

send_telegram() {
    [[ -n "${TELEGRAM_BOT_TOKEN:-}" && -n "${TELEGRAM_CHAT_ID:-}" ]] || return 0
    curl -fsS -o /dev/null --max-time 15 \
        "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" \
        --data-urlencode "chat_id=${TELEGRAM_CHAT_ID}" \
        --data-urlencode "text=$1" 2>/dev/null
}

# Undelivered messages are queued and resent, oldest first, by the next run.
notify() {
    log "$1"
    send_telegram "$1" && return 0
    log "telegram unreachable; queued"
    echo "[$(date +%H:%M)] $1" >>"$STATE_DIR/pending"
}

flush_pending() {
    [[ -s "$STATE_DIR/pending" ]] || return 0
    if send_telegram "Delayed:"$'\n'"$(cat "$STATE_DIR/pending")"; then
        rm -f "$STATE_DIR/pending"
    fi
}

internet_returned() {
    local since
    since=$(read_state net_down_since "")
    if [[ -n "$since" ]]; then
        rm -f "$STATE_DIR/net_down_since"
        notify "Server internet was down ~$(((now - since) / 60)) min (since $(date -d "@$since" +%H:%M))."
    fi
    flush_pending
}

probe() {
    local code
    code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 20 \
        --doh-url "$DOH_URL" "$PUBLIC_URL" 2>/dev/null) || true
    [[ "$code" == 200 ]]
}

internet_up() {
    curl -sS -o /dev/null --max-time 10 https://controlplane.tailscale.com/ 2>/dev/null
}

reannounce_funnel() {
    timeout --kill-after=10 "$TAILSCALE_CMD_TIMEOUT" tailscale funnel --https=443 off >/dev/null 2>&1 || true
    timeout --kill-after=10 "$TAILSCALE_CMD_TIMEOUT" tailscale funnel --bg --yes --https=443 "$FUNNEL_TARGET" >/dev/null ||
        log "funnel re-announce did not finish"
}

# Saved before the slow repair starts, so a run that is killed still counts it.
record_repair() {
    write_state repairs $((repairs + 1))
    write_state last_repair "$now"
}

now=$(date +%s)
fails=$(read_state fails)
repairs=$(read_state repairs)
last_repair=$(read_state last_repair)
down_since=$(read_state down_since)

if probe; then
    internet_returned
    if ((repairs > 0)); then
        notify "Dive Analyzer is public again (down ~$(((now - down_since) / 60)) min, $repairs repair(s))."
    fi
    rm -f "$STATE_DIR"/{fails,repairs,last_repair,down_since}
    exit 0
fi

if ! internet_up; then
    [[ -f "$STATE_DIR/net_down_since" ]] || write_state net_down_since "$now"
    log "public URL down but server has no internet; waiting"
    exit 0
fi
internet_returned

((fails == 0)) && write_state down_since "$now" && down_since=$now
fails=$((fails + 1))
write_state fails "$fails"
log "public URL probe failed ($fails in a row)"

((fails < FAILS_BEFORE_REPAIR)) && exit 0
case "$repairs" in
0) settle=0 ;;
1) settle=$REANNOUNCE_SETTLE_SECONDS ;;
*) settle=$RESTART_SETTLE_SECONDS ;;
esac
((now - last_repair < settle)) && exit 0

down_min=$(((now - down_since) / 60))
case "$repairs" in
0)
    record_repair
    notify "Dive Analyzer public URL down ~${down_min} min. Re-announcing Tailscale Funnel."
    reannounce_funnel
    ;;
1)
    record_repair
    notify "Dive Analyzer still down after Funnel re-announce (~${down_min} min). Restarting tailscaled."
    timeout --kill-after=10 "$TAILSCALE_CMD_TIMEOUT" systemctl restart tailscaled || log "tailscaled restart did not finish"
    sleep 20
    reannounce_funnel
    ;;
2)
    record_repair
    notify "Dive Analyzer still down after restarting tailscaled (~${down_min} min). Watchdog stopped repairing; check: sudo tailscale funnel status, docker ps."
    ;;
*)
    exit 0
    ;;
esac
