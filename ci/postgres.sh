#!/bin/bash
# PostgreSQL SQL, migration parity and concurrency checks.
#
#   CALENDAR_TEST_DATABASE_URL=postgresql://.../calendar_test_ci ci/postgres.sh
#   ci/postgres.sh --disposable    # in its own throwaway container (Docker)
#
# Never uses the application DB: calendar fixtures require calendar_test_*.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/lib.sh"
ROOT="$(ci_repo_root)"

tests=(
    tests/test_postgres_reels.py
    tests/test_postgres_media_startup_lot1.py
    tests/test_postgres_media_startup_lot2.py
    tests/test_postgres_media_startup_lot3.py
    tests/test_postgres_activity.py
    tests/test_technique_history_postgres.py
    tests/test_postgres_notifications_unread_index.py
    tests/test_leaderboard_bounds.py
    tests/test_postgres_media_cutover.py
    tests/test_postgres_media_derivatives_d1.py
    tests/test_postgres_derivative_publisher_d3b1.py
    tests/test_postgres_derivative_read_d5.py
    tests/test_postgres_playback_network_transaction.py
    tests/test_postgres_media_job_fencing_d2.py
    tests/test_postgres_web_package_fenced_slots_d3b2.py
    tests/test_postgres_automatic_packages.py
    tests/test_postgres_media_migration.py
    tests/test_postgres_canary_budget_d3b2.py
    tests/test_postgres_canary_admit_lock_d3b2.py
    tests/test_postgres_canary_probe_plan.py
    tests/test_calendar_domain.py::test_postgres_migration_matches_models
    tests/test_calendar_domain.py::test_database_constraints
    tests/test_calendar_domain.py::test_concurrent_manager_demotions_cannot_orphan_club
    tests/test_calendar_task03.py::test_concurrent_retries_create_one_event
    tests/test_calendar_task04.py::test_concurrent_applies_of_one_preview_change_once
    tests/test_calendar_task05.py::test_two_workers_deliver_each_key_once
    tests/test_calendar_steps.py
    tests/test_session_calendar_postgres.py
)
if [ -n "${DIVE_CI_PART:-}" ]; then
    list="$(printf '%s\n' "${tests[@]}" | python3 "$SCRIPT_DIR/shard.py" postgres "$DIVE_CI_PART")"
    # Test names hold no spaces: the list is meant to split.
    # shellcheck disable=SC2206
    tests=($list)
fi

# The server the deployment runs, on memory and without durability: nothing in
# it outlives this script. No JIT, whose compile time on tiny queries only adds
# noise. It starts in the background, and the tests wait for it once imported
# (ci/pytest_fork.py). One file encodes a real animation: fetch ffmpeg for it
# where a Linux host has none.
disposable() {
    local image name port ffmpeg_dir
    image="$(python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["services"]["postgres"]["image"])' \
        "$ROOT/docker-compose.yml")"
    port="$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"
    name="dive-ci-postgres-$$"
    trap 'docker rm -fv "'"$name"'" >/dev/null 2>&1 || true' EXIT
    docker run -d --quiet --name "$name" --tmpfs /var/lib/postgresql/data -p "127.0.0.1:$port:5432" \
        -e POSTGRES_USER=ci -e POSTGRES_PASSWORD=ci -e POSTGRES_DB=calendar_test_ci "$image" \
        -c fsync=off -c synchronous_commit=off -c full_page_writes=off -c jit=off \
        -c shared_buffers=512MB -c max_wal_size=4GB -c max_connections=300 >/dev/null &
    export CALENDAR_TEST_DATABASE_URL="postgresql://ci:ci@127.0.0.1:$port/calendar_test_ci" DIVE_CI_POSTGRES_WAIT=90
    case "${tests[*]}" in *test_postgres_media_startup_lot3*) ;; *) return 0 ;; esac
    if ! ci_have ffmpeg && [ "$(uname -s)" = Linux ]; then
        ffmpeg_dir="$(mktemp -d)"
        docker create --quiet --name "$name-ffmpeg" mwader/static-ffmpeg:7.1 >/dev/null
        docker cp -q "$name-ffmpeg:/ffmpeg" "$ffmpeg_dir/" && docker cp -q "$name-ffmpeg:/ffprobe" "$ffmpeg_dir/"
        docker rm "$name-ffmpeg" >/dev/null
        export PATH="$ffmpeg_dir:$PATH"
    fi
}
if [ "${1:-}" = --disposable ]; then disposable; fi

: "${CALENDAR_TEST_DATABASE_URL:?Set a disposable calendar_test_* PostgreSQL URL}"
export MEDIA_STARTUP_TEST_DATABASE_URL="$CALENDAR_TEST_DATABASE_URL"
export TECHNIQUE_TEST_DATABASE_URL="$CALENDAR_TEST_DATABASE_URL"
export AUTO_IMPORT=false DB_TEST=0
export PYTHONPATH="$ROOT:$ROOT/backend"
mkdir -p "$(ci_cache_dir)/logs"
ci_backend_python
# Check URL before running any fixture that resets the disposable schema.
"$CI_BACKEND_PYTHON" -c 'import os; from sqlalchemy.engine import make_url; u=make_url(os.environ["CALENDAR_TEST_DATABASE_URL"]); assert u.get_backend_name()=="postgresql" and (u.database or "").startswith("calendar_test_"), "Disposable calendar_test_* PostgreSQL database required"'
cd "$ROOT/backend"
ci_run postgres-pytest "$CI_BACKEND_PYTHON" -m pytest "${tests[@]}" \
    --junitxml="$(ci_cache_dir)/logs/postgres-junit.xml" -p ci.pytest_fork \
    --strict-markers --asyncio-mode=auto -q --tb=short
