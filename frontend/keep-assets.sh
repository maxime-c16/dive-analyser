#!/bin/sh
# Keep the hashed bundles of earlier releases next to this one.
#
# A tab opened before a deploy still names the old chunk files; without them
# its next lazy navigation fails and the page reloads itself. Each frontend
# container adds its assets to the shared volume at start (never overwriting:
# names are content hashes) and drops files first seen over 30 days ago. The
# current release always serves its own copies first, so pruning is safe.
# Without the volume (staging, local runs) this does nothing.
KEPT=/usr/share/nginx/kept
[ -d "$KEPT" ] || exit 0
mkdir -p "$KEPT/assets" || exit 0
cp -n /usr/share/nginx/html/assets/* "$KEPT/assets/" 2>/dev/null || true
find "$KEPT/assets" -type f -mtime +30 -delete 2>/dev/null || true
exit 0
