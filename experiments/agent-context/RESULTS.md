# Agent-context ablation results

The minimal root condition met the preregistered rule. All 18 patches scored 10/10, so neither larger bundle improved the median by the required two points. This test was a ceiling result on two narrow tasks. It measures the bundles as supplied and leaves the value of individual docs and unexercised skills undetermined.

| Condition | Scoring, three runs | CI rename, three runs | Median cumulative input tokens | Median non-cached input tokens |
| --- | --- | --- | ---: | ---: |
| A · full | 10, 10, 10 | 10, 10, 10 | 642,869 | 38,709 |
| B · domain | 10, 10, 10 | 10, 10, 10 | 384,037 | 27,728 |
| C · minimal | 10, 10, 10 | 10, 10, 10 | 500,479 | 32,801 |

Input tokens are totals across all model calls in a run, including tools and repeated context. They are not a context-window size. The full bundle cost more input than C on both tasks. B used less input than C on CI, where its median was 253,683 versus 624,822, and more on scoring, where its median was 572,787 versus 461,321. That association is descriptive with three replicates and substantial differences in tool exploration and cache reuse. It does not show that prose itself reduced input on the CI task.

## Evidence

- [Protocol](PROTOCOL.md), fixed before launch. SHA-256 `ae0e55e30759d664937ccc8919f4b02cdb6bf98abc43a108730d13d876883f0c`.
- [Per-run scorecard](scorecard.tsv), with executable and judge points, observed reads, token counts and judge explanations.
- [Baseline inventory](inventory.tsv), with exact Git blob bytes. It lists 325 Markdown files, two skill metadata files and the workflow with embedded review instructions. There were no tracked Cursor rules. [Claims](CLAIMS.md) records the source-checked audit of active guidance and selected contracts. [The candidate scanner](claim_candidates.py) assigns proposed categories across the corpus. Those mechanical labels are a review queue. The remaining reference, research and architecture text still needs source-verified claim-by-claim adjudication.
- [Exposure ledger](exposure.tsv). Eight paths, including the auto-loaded root, showed content exposure. The other 317 Markdown files showed no evidence of an opened content read. Both packaged skill bodies were unopened. Neither task requested review-comment handling or a bounded database change, so the trial did not measure skill performance on those triggers.

## Isolation and grading audit

The 18 working trees started with no Git status changes, no remotes and a single neutral baseline commit. Committed non-Markdown trees matched across all runs. The full treatment also had four ignored baseline workspace Markdown files materialized from the archive, including the persona files read by agents. These were absent from the B and C directories. C retained the two inert skill presentation YAML files to match the non-Markdown tree. It carried zero repo skill bodies. User config and rules were disabled. This was file-level isolation in separate working directories with a workspace-write sandbox, which still permits host reads.

The command transcripts showed reads of the allowed Markdown, some absent-file attempts, and dependency discovery in package caches and temporary folders. Several agents listed the benchmark scratch directory while looking for dependencies. The transcripts showed no reads of the treatment key, probe source, another submission, or absent-condition instructions. Shell logs verify observed content exposure, and cannot prove that a filename returned by search was opened by the model or that a catalog entry was injected.

The judge received scrubbed patch text, executable probe outcomes and emitted JavaScript for scoring. The judge sessions used a separate model with no tools. The first scoring grader pointed at a missing TypeScript binary and reported three false build failures. Those three patches were rebuilt with the installed compiler and sent to fresh judge sessions before unblinding the scorecard. No solver rerun was needed.

## Applied pruning

The root went from 12,884 to 528 bytes. Removed the mandatory engineering checklist, the two bundled skill definitions and their metadata, four unused workspace/persona templates and obsolete Claude guidance for a retired Photos CLI. Removed runtime constants and duplicated verification instructions from the scoring guide. Kept historical evidence, manual operations and product definitions outside the two-task benchmark.

The review workflow now shares one prompt between providers, sets its gate cache through the job environment, and avoids the stale single-worker premise and the deleted checklist reference. The live review model workflow was outside this evaluation.

Executable replacements include one-shot frontend tests with explicit watch mode, scoring colors derived from the grade owner, rename-aware CI coverage, PR-base release-note validation and rejection of newly tracked runtime input paths. The path guard covers known filenames and directories. External action authorization, live deployment judgment and release-note relevance remain in the root.

The hidden probes also ran against the original and updated product code. The scoring patch went from 2/8 to 8/8. The CI rename patch went from 5/8 to 8/8.

## Replay

From the repository root, install frontend dependencies, prepare an isolated Codex home with working authentication and set `DIVE_CONTEXT_EVAL_DIR` to an empty scratch directory containing that home as `home/`. Archive the pinned baseline into `baseline.tar` inside the scratch directory. Run [run.py](run.py), then [grade.py](grade.py). The runner writes the treatment key separately from the worktrees. Raw command logs and patches stay in scratch.
