#!/bin/sh
# Default routes for the app upstreams, written at every proxy start.
# ci/rollout.sh rewrites these files during a deploy to send traffic to a
# temporary container while the real one is replaced, then restores them.
# A restarted proxy therefore always starts on the compose service names.
set -eu
mkdir -p /etc/nginx/upstreams
printf 'server backend:8000;\n' >/etc/nginx/upstreams/backend.conf
printf 'server frontend:80;\n' >/etc/nginx/upstreams/frontend.conf
