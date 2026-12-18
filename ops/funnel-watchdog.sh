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
#   still down 15 min later -> stop repairing
# Each repair is recorded before it runs, and every tailscale
# call has its own time limit: on 1.106 the Funnel commands can take 1-2 min,
# and a run killed by systemd mid-repair used to lose the repair, so the next
# run waited another 15 min and repeated it (2026-12-14: two ~40 min outages,
# each ended by a tailscaled restart).
# Nothing is repaired while the server has no internet at all. Telegram is
# unreachable then too: the outage is recorded and reported, with any message
# that failed to send, on the first run after the connection returns.
#
# One Telegram message when an outage starts, one when it is over. "Over"
# means the URL stayed up for RECOVERY_STABLE_SECONDS: a server that flaps
# (2026-12-18: up 5-15 min, down again, ~20 alerts in 3 h) is one outage.
# Escalation, repairs and the give-up only go to the journal.
#
# A running staging stack (ci/staging.sh) is stopped while the public URL is
# down: on 2026-12-18 it pushed deb-serv into memory/disk thrashing and kept
# production unreachable for ~3 h. Production comes first; restart staging
# with `ci/staging.sh up` once the server is calm.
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
RECOVERY_STABLE_SECONDS=900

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
    write_state outage_repairs $(($(read_state outage_repairs) + 1))
}

stop_staging() {
    local ids
    ids=$(timeout 30 docker ps -q --filter label=com.docker.compose.project=dive-staging 2>/dev/null) || return 0
    [[ -n "$ids" ]] || return 0
    log "stopping the staging stack to free memory for production"
    # shellcheck disable=SC2086 # one container id per word
    if timeout --kill-after=10 60 docker stop -t 20 $ids >/dev/null 2>&1; then
        write_state staging_stopped 1
    else
        # Staging may still be running: the recovery message must not say otherwise.
        rm -f "$STATE_DIR/staging_stopped"
        log "staging stop did not finish"
    fi
}

hhmm() { date -d "@$1" +%H:%M; }

now=$(date +%s)
fails=$(read_state fails)
repairs=$(read_state repairs)
last_repair=$(read_state last_repair)
down_since=$(read_state down_since)

outage_since=$(read_state outage_since "")

if probe; then
    internet_returned
    rm -f "$STATE_DIR"/{fails,repairs,last_repair,down_since}
    [[ -n "$outage_since" ]] || exit 0
    up_since=$(read_state up_since "")
    [[ -n "$up_since" ]] || { write_state up_since "$now"; up_since=$now; }
    ((now - up_since >= RECOVERY_STABLE_SECONDS)) || exit 0
    msg="Dive Analyzer is public again since $(hhmm "$up_since") (outage from $(hhmm "$outage_since"), ~$(((up_since - outage_since) / 60)) min, $(read_state outage_repairs) automatic repair(s))."
    [[ -f "$STATE_DIR/staging_stopped" ]] &&
        msg+=" The staging stack was stopped to free memory; restart it with ci/staging.sh up when needed."
    notify "$msg"
    rm -f "$STATE_DIR"/{outage_since,up_since,outage_repairs,staging_stopped}
    exit 0
fi

# Any failed probe restarts the "stable again" countdown of an open outage.
rm -f "$STATE_DIR/up_since"

if ! internet_up; then
    # A thrashing server can fail this check too: from the second run in a
    # row, staging still yields (stopping it needs no internet).
    if [[ -f "$STATE_DIR/net_down_since" ]]; then
        stop_staging
    else
        write_state net_down_since "$now"
    fi
    log "public URL down but server has no internet; waiting"
    exit 0
fi
internet_returned
((fails == 0)) && write_state down_since "$now" && down_since=$now
fails=$((fails + 1))
write_state fails "$fails"
log "public URL probe failed ($fails in a row)"

((fails < FAILS_BEFORE_REPAIR)) && exit 0
stop_staging
if [[ -z "$outage_since" ]]; then
    write_state outage_since "$down_since"
    notify "Dive Analyzer public URL down since $(hhmm "$down_since"). The watchdog is repairing it and will send one message when it is back."
fi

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
    log "down ~${down_min} min: re-announcing Tailscale Funnel"
    reannounce_funnel
    ;;
1)
    record_repair
    log "still down after Funnel re-announce (~${down_min} min): restarting tailscaled"
    timeout --kill-after=10 "$TAILSCALE_CMD_TIMEOUT" systemctl restart tailscaled || log "tailscaled restart did not finish"
    sleep 20
    reannounce_funnel
    ;;
2)
    record_repair
    log "still down after restarting tailscaled (~${down_min} min): stopped repairing; check sudo tailscale funnel status, docker ps"
    ;;
*)
    exit 0
    ;;
esac
