#!/bin/bash
# Replace app containers without a gap in service.
#
#   ci/rollout.sh <service>...     backend and/or frontend, in that order
#   ci/rollout.sh --reload         reload the proxies only
#   ci/rollout.sh --default-routes route both services to their real
#                                  containers and remove any bridge
#
# `docker-compose up --force-recreate` stops the old container before the new
# one is up: the backend then takes ~40 s to answer again, and users see
# errors. Instead, for each service:
#
#   1. start a temporary "bridge" container from the image the service now
#      points at (same config, no published ports, no service alias);
#   2. once it answers, point both proxies at it and reload them (a reload
#      is graceful: requests in flight on the old container finish);
#   3. recreate the real container (Compose stops the old one gracefully);
#   4. once the new one answers, point the proxies back at the service name;
#   5. stop the bridge gracefully and remove it.
#
# The proxies include their server lines from /etc/nginx/upstreams/*.conf,
# which nginx/upstreams-entrypoint.sh resets to the service names at every
# proxy start. A proxy without that directory (config not recreated yet) is
# only reloaded, which gives the old behaviour for that proxy.
#
# A failure leaves traffic on whatever container answers (the bridge, or the
# untouched old container) and exits non-zero; ci/deploy.sh then rolls back
# through this same script. Stale bridges are removed by the next run.
#
# Environment (defaults match production; tests and rehearsals override):
#   DIVE_DEPLOY_ROOT         compose directory (default ~/dive-analyser)
#   DIVE_COMPOSE_CMD         compose command (default docker-compose)
#   DIVE_COMPOSE_PROJECT     compose project (default dive-analyser)
#   DIVE_PROXIES             proxy containers to route and reload
#   DIVE_ROLLOUT_TIMEOUT     seconds to wait for a container to answer (180)
#   DIVE_ROLLOUT_MIN_AVAIL_KB  below this much free memory, replace the
#                            backend in place instead (default 900000)

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=ci/lib.sh
. "$SCRIPT_DIR/lib.sh"
set +e   # every step below is checked explicitly

COMPOSE_DIR="${DIVE_DEPLOY_ROOT:-$HOME/dive-analyser}"
COMPOSE="${DIVE_COMPOSE_CMD:-docker-compose}"
PROJECT="${DIVE_COMPOSE_PROJECT:-dive-analyser}"
PROXIES="${DIVE_PROXIES:-dive-analyser-nginx-1 dive-funnel-funnel-proxy-1}"
TIMEOUT="${DIVE_ROLLOUT_TIMEOUT:-180}"
MIN_AVAIL_KB="${DIVE_ROLLOUT_MIN_AVAIL_KB:-900000}"
BRIDGE_LABEL="dive.analyser.rollout"

compose() { ( cd "$COMPOSE_DIR" && $COMPOSE "$@" ); }

service_port() {
    case "$1" in
        backend) echo 8000 ;;
        frontend) echo 80 ;;
        *) return 1 ;;
    esac
}

# Probe from inside the container, so the answer comes from that container
# and not from whatever a published port or alias happens to reach.
probe() {
    local container="$1" service="$2"
    case "$service" in
        backend)
            docker exec "$container" python -c \
                "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=5)" \
                >/dev/null 2>&1 ;;
        frontend)
            docker exec "$container" wget -q -O /dev/null http://127.0.0.1/ >/dev/null 2>&1 ;;
    esac
}

wait_ready() {
    local container="$1" service="$2" started deadline
    started="$(date +%s)"
    deadline=$(( started + TIMEOUT ))
    while [ "$(date +%s)" -lt "$deadline" ]; do
        if [ "$(docker inspect -f '{{.State.Running}}' "$container" 2>/dev/null)" != true ]; then
            ci_err "$container is not running"
            docker logs --tail 15 "$container" 2>&1 | sed 's/^/    /'
            return 1
        fi
        if probe "$container" "$service"; then
            ci_ok "$container answers ($(( $(date +%s) - started )) s)"
            return 0
        fi
        sleep 1
    done
    ci_err "$container did not answer within $TIMEOUT s"
    docker logs --tail 15 "$container" 2>&1 | sed 's/^/    /'
    return 1
}

proxy_running() {
    [ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" = true ]
}

routable() {
    docker exec "$1" test -f "/etc/nginx/upstreams/$2.conf" >/dev/null 2>&1
}

reload_proxies() {
    local c rc=0
    for c in $PROXIES; do
        proxy_running "$c" || continue
        if docker exec "$c" nginx -t >/dev/null 2>&1 && docker exec "$c" nginx -s reload >/dev/null 2>&1; then
            :
        else
            ci_err "could not reload $c — check: docker exec $c nginx -t"
            rc=1
        fi
    done
    return "$rc"
}

# route <service> <host:port>: send new requests for the service there.
# Every proxy validates the change before any reloads. If one refuses it, or
# a reload fails, all get their previous routes back and are reloaded again,
# so no proxy is left pointing at a container the caller is about to remove.
# Returns 1 when the previous routes are back in force, 2 when even that
# reload failed (the caller must then keep the target running).
# Sets ROUTED to the proxies that follow routes (the others are only reloaded).
ROUTED=""
route() {
    local service="$1" target="$2" file="/etc/nginx/upstreams/$1.conf" c ok=1
    ROUTED=""
    for c in $PROXIES; do
        proxy_running "$c" && routable "$c" "$service" && ROUTED="$ROUTED $c"
    done
    for c in $ROUTED; do
        docker exec "$c" rm -f "$file.prev" >/dev/null 2>&1
    done
    for c in $ROUTED; do
        if ! docker exec "$c" sh -c 'cp "$1" "$1.prev" && printf "server %s;\n" "$2" >"$1"' _ "$file" "$target" \
            || ! docker exec "$c" nginx -t >/dev/null 2>&1; then
            ci_err "$c rejects 'server $target;'"
            ok=0
            break
        fi
    done
    [ "$ok" = 1 ] && reload_proxies && return 0
    [ "$ok" = 1 ] && ci_err "a proxy did not reload 'server $target;' — restoring the previous routes"
    for c in $ROUTED; do
        docker exec "$c" sh -c '[ ! -f "$1.prev" ] || mv "$1.prev" "$1"' _ "$file" >/dev/null 2>&1
    done
    # 2 = a proxy may still send traffic to the new target: keep it alive.
    reload_proxies || return 2
    return 1
}

route_default() { route "$1" "$1:$(service_port "$1")"; }

bridges() { docker ps -aq --filter "label=$BRIDGE_LABEL=$1"; }

remove_bridges() {
    local service="$1" ids
    ids="$(bridges "$service")"
    [ -n "$ids" ] || return 0
    # Graceful stop: the proxies no longer send it new requests, and the
    # ones in flight get the same grace period as the real container.
    # shellcheck disable=SC2086
    docker stop -t 30 $ids >/dev/null 2>&1
    # shellcheck disable=SC2086
    docker rm -f $ids >/dev/null 2>&1
}

# Frontend only: add the running release's hashed assets to the shared
# volume before the twin takes traffic (frontend/keep-assets.sh), so tabs
# opened on it keep loading their lazy chunks. The running container may
# predate the volume, so copy through the twin, which has it mounted.
seed_kept_assets() {
    local from="$1" to="$2"
    docker exec "$to" test -d /usr/share/nginx/kept >/dev/null 2>&1 || return 0
    docker exec "$from" test -d /usr/share/nginx/html/assets >/dev/null 2>&1 || return 0
    if docker exec "$from" tar -cf - -C /usr/share/nginx/html assets 2>/dev/null \
        | docker exec -i "$to" sh -c 'd=$(mktemp -d) && tar -xf - -C "$d" && mkdir -p /usr/share/nginx/kept/assets && cp -n "$d"/assets/* /usr/share/nginx/kept/assets/; rm -rf "$d"' >/dev/null 2>&1; then
        ci_ok "kept the running release's assets"
    else
        ci_warn "could not keep the running release's assets — old tabs may reload once"
    fi
}

mem_available_kb() {
    awk '/^MemAvailable:/ {print $2; exit}' /proc/meminfo 2>/dev/null
}

# The old way, used when the host cannot hold two copies at once.
plain_recreate() {
    local service="$1"
    compose up -d --no-deps --force-recreate "$service" || return 1
    wait_ready "$PROJECT-$service-1" "$service" || return 1
    # Twins left by an interrupted deploy go once traffic is back on the
    # service name; if routing fails they may still serve, so keep them.
    route_default "$service" || { reload_proxies; return 1; }
    remove_bridges "$service"
}

rollout() {
    local service="$1" current="$PROJECT-$1-1" bridge avail
    service_port "$service" >/dev/null || { ci_err "unknown service: $service"; return 1; }
    ci_step "rollout: $service"

    # Only a second backend is heavy (~500 MB); a frontend twin is a few MB
    # of nginx, so it always goes through the twin (and keeps old assets).
    avail="$(mem_available_kb)"
    if [ "$service" = backend ] && [ -n "$avail" ] && [ "$avail" -lt "$MIN_AVAIL_KB" ]; then
        ci_warn "only $(( avail / 1024 )) MB free — replacing $service in place (brief outage)"
        plain_recreate "$service"
        return
    fi

    bridge="$PROJECT-$service-bridge-$(date +%s)"
    # No --use-aliases: the bridge must not answer to the service name, so
    # nothing reaches it until it is ready and routed explicitly.
    if ! compose run -d --no-deps --name "$bridge" --label "$BRIDGE_LABEL=$service" "$service" >/dev/null; then
        ci_err "could not start $bridge"
        docker rm -f "$bridge" >/dev/null 2>&1
        return 1
    fi
    if ! wait_ready "$bridge" "$service"; then
        docker rm -f "$bridge" >/dev/null 2>&1
        return 1
    fi
    [ "$service" = frontend ] && seed_kept_assets "$current" "$bridge"
    route "$service" "$bridge:$(service_port "$service")"
    case $? in
        0) ;;
        2) ci_err "proxies may still use $bridge — kept running (ci/rollout.sh --default-routes)"
           return 1 ;;
        *) docker rm -f "$bridge" >/dev/null 2>&1
           return 1 ;;
    esac
    if [ -n "$ROUTED" ]; then
        ci_ok "traffic on $bridge via$ROUTED"
    else
        ci_warn "no proxy follows routes yet (recreate them once) — $service will be briefly unavailable"
    fi

    # Compose stops the old container with its stop_grace_period; it only
    # still serves requests that were already in flight.
    compose up -d --no-deps --force-recreate "$service" >/dev/null 2>&1 \
        || { ci_err "compose could not recreate $service — traffic stays on $bridge"; return 1; }
    wait_ready "$current" "$service" \
        || { ci_err "traffic stays on $bridge"; return 1; }
    route_default "$service" \
        || { ci_err "could not route back to $service — traffic stays on $bridge"; return 1; }
    ci_ok "traffic on $current"
    remove_bridges "$service"
    return 0
}

[ $# -gt 0 ] || { sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }

case "$1" in
    --reload)
        reload_proxies
        exit ;;
    --default-routes)
        rc=0
        for service in backend frontend; do
            route_default "$service" || rc=1
            [ "$rc" = 0 ] && remove_bridges "$service"
        done
        exit "$rc" ;;
esac

for service in "$@"; do
    rollout "$service" || exit 1
done
exit 0
