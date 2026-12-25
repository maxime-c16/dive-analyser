#!/bin/bash
# Run a long job on qwokka-runner, the Mac that never sleeps, instead of the
# MacBook: closing its lid froze jobs and agents mid-work (2026-12-18).
#
#   tools/on-runner.sh start <name> <command...>   copy this checkout, start, return at once
#   tools/on-runner.sh status <name>               running / finished (exit code) + end of the log
#   tools/on-runner.sh fetch <name> <path> <dest>  copy a result back (path inside the checkout)
#   tools/on-runner.sh remove <name>               delete the job's folder there
#
# Example: tools/on-runner.sh start sweep ci/python.sh backend scripts/x.py --all
#
# Only files Git tracks (or would track) are copied: never .env, media or runs/.
# The machine has uv, git and Python; anything else comes with the job.
set -euo pipefail

HOST="${DIVE_RUNNER_SSH:-qwokka-runner-ts}"   # Tailscale; `qwokka-runner` on the office network
usage() { sed -n '2,14p' "$0" >&2; exit 2; }

action="${1:-}" name="${2:-}"
[[ "$name" =~ ^[a-z0-9][a-z0-9-]*$ ]] || usage
dir="dive-jobs/$name"
shift 2

case "$action" in
    start)
        [ "$#" -gt 0 ] || usage
        cd "$(git rev-parse --show-toplevel)"
        # `mkdir` without -p refuses a name already in use.
        ssh "$HOST" "mkdir -p dive-jobs && mkdir $dir $dir/src" || { echo "job '$name' exists: remove it or pick another name" >&2; exit 1; }
        git ls-files -z --cached --others --exclude-standard --deduplicate |
            while IFS= read -r -d '' file; do [ ! -e "$file" ] || printf '%s\0' "$file"; done |
            rsync -a --from0 --files-from=- ./ "$HOST:$dir/src/"
        ssh "$HOST" "git init -q $dir/src"  # ci/ scripts look for a repository
        # A login shell for PATH; the exit code outlives the ssh session.
        printf -v command '%q ' "$@"
        printf 'cd ~/%s/src && export PATH="$HOME/.local/bin:$PATH" && %s\n' "$dir" "$command" |
            ssh "$HOST" "cat >$dir/job.sh; nohup bash -c 'bash $dir/job.sh >$dir/log 2>&1; echo \$? >$dir/exit' >/dev/null 2>&1 </dev/null & echo \$! >$dir/pid"
        echo "started '$name' on $HOST; follow it with: tools/on-runner.sh status $name" ;;
    status)
        ssh "$HOST" "cd $dir && { if [ -f exit ]; then echo \"finished (exit \$(cat exit))\"; elif kill -0 \$(cat pid) 2>/dev/null; then echo running; else echo 'stopped without an exit code'; fi; tail -n 20 log; }" ;;
    fetch)
        [ "$#" -eq 2 ] || usage
        rsync -a "$HOST:$dir/src/$1" "$2" ;;
    remove)
        ssh "$HOST" "cd $dir && if [ ! -f exit ] && kill -0 \$(cat pid) 2>/dev/null; then echo 'still running' >&2; exit 1; fi; cd ~ && rm -rf $dir" ;;
    *) usage ;;
esac
