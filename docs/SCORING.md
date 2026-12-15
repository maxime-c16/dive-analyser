# Scoring contract

The diver’s personal note, the community jury note and official meet results
use separate data and meanings. Label the measure shown.

## 1. Note perso — the diver's letters

Source: Photos captions (`mac-agent/src/metadata.py`) or the clip editor
(`PUT /api/v1/dives/{id}`). Stored on `dives`.

The personal note comes from single or two-phase letters. The
[backend scoring module](../backend/app/services/performance_scoring.py) owns
the numerical scale, phase weights and bands. The
[contract tests](../backend/tests/test_scoring_contract.py) check parity with
TypeScript and the stored-letter backfill.

- **Synchronized dives (`is_sync` / `sync_partner_id`)**: the `dives` row is
  the primary diver's attempt, linked to `dive_sync_pairs`. Its `performance`
  (and its phases, when set) rate **that diver only**, using the same scoring
  functions as a solo dive. Triage asks one letter per diver and requires both before publishing
  or when replacing the rating: the primary diver's letter goes to
  `performance`, the partner's to `dive_sync_pairs.evidence`
  (`rating_mode: "per_diver"`, `first_diver_performance`,
  `second_diver_performance`). The partner's letter never enters the primary
  diver's score, averages or success rate. Synchro pairs published before
  per-diver ratings keep their single letter; unrelated corrections still save.

The 0–4 ordinal is reserved for legacy storage.

### What people read

A plongeon never shows a number out of ten. It shows the rating word
("Bon"), and for a two-phase rating the two halves ("Départ Bon · Entrée
Moyen"), through `ratingText` / `ratingPhases` / `ratingShort` in
[attemptPresentation](../frontend/src/utils/attemptPresentation.ts). The
0–10 value is the position of a plongeon on charts and in aggregates only.

### Derived metrics

| Label (fr / en) | Definition | Function |
|---|---|---|
| Réussite / Success | letter M or better (score ≥ 3.25) | `is_success`, `isSuccessfulPerformance` |
| G ou mieux / G or better | letter G or P (score ≥ 5.75) | `is_excellent`, `code_summaries.SUCCESS_SCORE` |
| Analyse détaillée "Réussite · seuil X" | letter X or better; the threshold is shown | `dive_analysis_service.summarize` |
| Performance moyenne | mean of 0–10 scores (Sessions, Dashboard, Analytics) | `dive_score_10` |
| Médiane | median of 0–10 scores (code cards, code analysis, leaderboard, community) | `code_summaries`, `codeStats.median` |
| Tendance (code analysis) | median of the last 6 weeks minus median of the 20 weeks before, on one height (height filter, else the latest dive's height); shown only with 8+ graded dives on each side, hidden under a month filter and when a capped newest-window truncates the 20-week baseline | `codeStats.recentTrend` |
| Effet d'un ajustement / adjustment effect | median of up to 20 graded dives in the 6 months before the start → median of graded dives during it (same diver, code, height, apparatus, position, sync; an approximate start's uncertain stretch is excluded); muted below 8 dives per side, unshown when a capped newest-window truncates the 6-month run-up | `TechniqueAdjustments` `effect` |
| Médiane récente (score chart line) | rolling median of graded dives, restarted after a 60-day break | `ScoreChart` `smooth` |

Do not label a G‑or‑better rate "Réussite". Show a mean and a median under
different labels; never swap one for the other on the same metric.

Straight jumps (codes starting 100/200/300/400) are excluded from analytics
(`is_analytics_dive`). Lineup dives are excluded from personal stats.

## 2. Note du jury — other members' votes

Votes are integers in **half steps** (`score_half_steps`, 0–20 → 0–10 by 0.5).

| Circuit | Table | Opened by |
|---|---|---|
| Request (jury) | `evaluation_ratings` via `evaluation_requests` | the owner asks for an evaluation |
| Automatic (community) | `automatic_ratings` | public dive with ready media |
| Judge room (game) | `judge_room_ratings` | live room; feeds the game only, ghosts never count |

`dive_evaluation.context` picks one circuit per dive and viewer; a member
votes once per dive. Owners never vote on their own dives.

The displayed jury note is the mean of votes, one decimal. Known
divergences to fix (one shared aggregate is the target):

- `matchmaking.results` excludes automatic votes cast by an account that
  now owns the dive (`community_vote_clause`); the other aggregates below
  do not.
- `dive_series.rating_totals` pools both circuits, drops votes whose code,
  height or video changed, rounds to 2 decimals, and does not apply
  `community_vote_clause`. Its "best" ordering falls back to the note perso
  when no vote exists — the two notes are compared as if they were one scale.
- `diver_score` pools both circuits without the stale-vote filter.

## 3. Composite indicators (not notes)

These are 0–100 indices. Never show them next to a 0–10 note as if comparable.

- **Score plongeur** (`services/diver_score.py`): account level.
  60 performance (mean received jury note × 6, damped below 5 votes) +
  25 judging (distinct dives judged, cap 10) + 15 community (likes and
  comments, cap 50). Provisional under 3 received votes.
- **Personal Dive Value** (`services/personal_dive_value.py`): one dive of the
  primary diver; review priority from technique × DD, same-dive percentile,
  breakthrough, progression, consistency, novelty. Not an official score.

## 4. Official meet results (not notes)

Source: the meet's published DiveRecorder sheet ("Résultats détaillés" PDF),
imported on a competition calendar event (`services/meet_results_pdf.py`,
tables `meet_result_*`). Judge marks, sum, DD, points, running total, place
and penalty code are stored exactly as printed. The app never recomputes,
averages or re-ranks them, and never shows them next to a note perso or a
note du jury as if they were the same scale.

- Judge marks are stored in half steps (`judge_half_steps`, 0–20), like jury
  votes, but they are a separate table and never enter jury aggregates.
- The import checks the sheet's own arithmetic (points = sum × DD for panels
  of up to 7 judges; running total = previous + points) and reports
  mismatches as warnings. It stores the printed values either way.
- Exit states (`disqualified`, `withdrawn`, `knocked_out`) and guests come
  from the suffix DiveRecorder prints after the club.

If a change alters the meaning of an existing stored letter, plan an idempotent
backfill and document the rollout in the [operator runbook](REPO_WORKFLOW.md).
