# Dive Analyser

Work in a branch or worktree off `origin/master`, never in the live checkouts
(see the [operator runbook](docs/REPO_WORKFLOW.md)). Avoid bare `git stash`:
worktrees share it. Keep private data (media, `runs/`, weights, `.env`) out of
Git and out of shared output.

## What you can do without asking

Read anything, including the app server and the Mac worker over SSH
(`ci/checkhost.sh`, logs, status, read-only queries). Run tests, gates and
benches. Create branches, commit, push your branch and open a PR.

## Save time

- Run the tests you touched with `ci/python.sh backend -m pytest tests/<file>`
  (or `agent`). It installs the right Python and dependencies itself.
- Send jobs over about ten minutes (renders, training, sweeps) to
  qwokka-runner with `tools/on-runner.sh`: the MacBook sleeps when its lid
  closes, and freezes every job and agent with it.
- The review bot is advisory. Fix its Critical and High findings. Answer the
  others once, in one comment, and only push for those worth fixing. After its
  second round, stop: a repeated finding needs no new answer.
- A council or a second reviewer is one round. Run a second one only if the
  first found a blocker, and never a third.
- Clip triage broke seven times in three weeks, each time for a new reason.
  Before you call a triage fix done, replay a real sitting with
  `frontend/scripts/triage-lab` and name the check in
  `backend/app/services/triage_health.py` that would have caught it, or add it.

## What needs Maxime's go in the current task

- Merging to `master`, since a merge deploys, except as described below.
- `ci/ship.sh` without `--dry-run`, and any change to data or config on the
  servers. Deploy only through `ci/ship.sh`, dry run first, and follow the
  runbook for migration order and rollback.
- Deleting data.

A request to babysit, fix or finish a PR covers the PR, not the merge or the
deploy, unless the next section applies.

## Merge when green

In this repo, this replaces the general rule of asking before a merge. If
Maxime asked for the change itself (a fix, a feature), merge your own PR
without another go when all of these hold on its latest commit:

- `gate` and every `playback` check are green, and no Critical or High finding
  is open;
- you checked the result yourself, on a screenshot if it can be seen;
- it needs nothing by hand: no migration, server setting, `ci/ship.sh mac` or
  proxy step;
- it does not touch sign-in, permissions, who can see a dive, emails or
  messages sent to people, deletion of data, or this file and `ci/`, `ops/`
  and `.github/`.

Then follow the deploy until it is live and say so. In every other case, or if
Maxime asked to see it first, stop at the green PR and ask once, with
everything that waits for an answer in the same question.

## Release notes and UI copy

Choose release notes based on user-visible impact and the services needed
(`docs/RELEASE_NOTES.md`). Keep UI copy to what users need to act or understand
the current state.
