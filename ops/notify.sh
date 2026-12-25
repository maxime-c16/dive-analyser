#!/usr/bin/env bash
# One Telegram message to the operator, from the scripts cron runs on deb-serv.
#
#   ops/notify.sh "text"
#
# Exit 0 once Telegram accepted it, 1 otherwise. TELEGRAM_BOT_TOKEN and
# TELEGRAM_CHAT_ID come from the environment or from
# ~/.config/diveanalyzer/alerts.env (mode 600; same values as
# /etc/dive-funnel-watchdog.env, which only root can read). Never in Git.
set -euo pipefail

ENV_FILE="${DIVE_ALERTS_ENV:-$HOME/.config/diveanalyzer/alerts.env}"
if [[ -z "${TELEGRAM_BOT_TOKEN:-}" && -f "$ENV_FILE" ]]; then
    # shellcheck disable=SC1090
    . "$ENV_FILE"
fi
if [[ -z "${TELEGRAM_BOT_TOKEN:-}" || -z "${TELEGRAM_CHAT_ID:-}" ]]; then
    echo "notify: Telegram is not configured ($ENV_FILE)" >&2
    exit 1
fi

# The token is part of the URL: passed on stdin so `ps` never shows it, and
# curl's own error text, which can quote the URL, is dropped.
if printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$TELEGRAM_BOT_TOKEN" |
    curl -fsS -o /dev/null --max-time 15 --retry 3 -K - \
        --data-urlencode "chat_id=$TELEGRAM_CHAT_ID" --data-urlencode "text=${1:?message}" 2>/dev/null; then
    exit 0
fi
echo "notify: Telegram did not accept the message" >&2
exit 1
