#!/bin/bash
# The tests' own Python, ready to use: installs the pinned dependencies on the
# first run (a few seconds with uv), then reuses them in every worktree.
#
#   ci/python.sh backend -m pytest tests/test_reels_api.py -q
#   ci/python.sh agent   -m pytest tests/test_config.py -q
#
# Runs inside backend/ or mac-agent/, with the settings ci/gate.sh uses.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=ci/lib.sh
. "$SCRIPT_DIR/lib.sh"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

# lib.sh finds the checkout from the current directory.
cd "$ROOT"
case "${1:-}" in
    backend)
        ci_backend_python >&2
        python="$CI_BACKEND_PYTHON"
        export DATABASE_URL="sqlite:///:memory:" AUTO_IMPORT=false DB_TEST=0 PYTHONPATH="$ROOT:$ROOT/backend"
        cd backend ;;
    agent)
        ci_agent_python >&2
        python="$CI_AGENT_PYTHON"
        export PYTHONPATH="$ROOT"
        cd mac-agent ;;
    *) sed -n '2,8p' "$0" >&2; exit 2 ;;
esac
shift
exec "$python" "$@"
