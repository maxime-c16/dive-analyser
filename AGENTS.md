# Dive Analyser

Work in a branch or worktree off `origin/master`, never in the live checkouts
(see the [operator runbook](docs/REPO_WORKFLOW.md)). Avoid bare `git stash`:
worktrees share it. Keep private data (media, `runs/`, weights, `.env`) out of
Git and out of shared output.

## What you can do without asking

Read anything, including the app server and the Mac worker over SSH
(`ci/checkhost.sh`, logs, status, read-only queries). Run tests, gates and
benches. Create branches, commit, push your branch and open a PR.

## What needs Maxime's go in the current task

- Merging to `master`: a merge can deploy automatically.
- `ci/ship.sh` without `--dry-run`, and any change to data or config on the
  servers. Deploy only through `ci/ship.sh`, dry run first, and follow the
  runbook for migration order and rollback.
- Deleting data.

A request to babysit, fix or finish a PR covers the PR, not the merge or the
deploy.

## Release notes and UI copy

Choose release notes based on user-visible impact and the services needed
(`docs/RELEASE_NOTES.md`). Keep UI copy to what users need to act or understand
the current state.
