# Dive Analyser

Work in a development checkout. Ask before external or destructive actions.
Keep private data out of shared output. Avoid bare Git stash in shared worktrees.

Deploy through `ci/ship.sh` after a dry run. Follow the
[operator runbook](docs/REPO_WORKFLOW.md) for live checkout boundaries, migration
order and rollback. A merge to `master` can deploy automatically.

Choose release notes based on user-visible impact and the services needed.
Keep UI copy to what users need to act or understand the current state.
