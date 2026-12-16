# For You rollout

Apply [add_reels.sql](../../../backend/migrations/add_reels.sql) once on the target database **before** the dependent backend starts. When merging to `master` can trigger automatic deployment, apply and verify the migration before merge. Use the [operator runbook](../../REPO_WORKFLOW.md) for staging, backups, dry run and shipping. Deploy the backend before the UI when shipping separately. No worker, media transcode, external service or model download is required. Roll back the frontend then the backend, retaining the additive tables.

## Smoke test with two test accounts

1. Open For You from the library. Verify a ready public clip appears. Verify that private, unattributed and lineup clips do not. Open a filtered library or profile separately and check its original order.
2. On the first account, mark a clip as hidden and start another visit. Verify it stays out. Check that the second account can still see it. Reset the first account's feedback and verify the clip is eligible again.
3. On the second account, opt out of recommending its dives. Check a fresh page on the first account. Public clips belonging to that diver must remain accessible from the library and disappear from recommendations. Check a reviewed synchro pair with the diver as the second participant too.
4. Test with the calendar disabled and with a linked upcoming Series. A cancellation or a lost grant must remove that context at the next ranking. Playback must still enforce the usual member checks.
5. Interrupt a connection while requesting the next page, retry and confirm one copy of each dive. Try a cursor from another account and check for HTTP 410. Confirm no public cache stores the response.

## Stored state

Each visit gets a random ID. Cursor retries replay its ordered impression IDs while rechecking eligibility. New pages use recent feedback. The first request starts a new visit. Only the authenticated account can submit feedback against its IDs, for up to two hours. A batch that spans visit renewal applies only current impressions owned by the viewer. A completely stale batch returns HTTP 410. Explicit choices are sent individually. Repeated signals are idempotent. Hide and Undo share a version for the given impression so delayed retries cannot reverse a later choice. Playback grants remain independent of recommendations.

Visits record the member, creation time and pagination state. Impressions record position, dive, feature values, first exposure, the last reward change and a small set of flags. Neither raw schedules nor comment bodies nor signed URLs are stored here. The ranker reads up to 300 exposed impressions from visits in the past 30 days. New visits purge expired visits for all accounts in bounded batches of 50. Purging is traffic driven, so old rows can remain during inactivity. Explicit hides persist until undo, reset or dive deletion. Undo uses a live impression to remove that dive’s effective hide for the viewer, including hides from other tabs. Expiry preserves the hide. A reset removes this viewer's visits, feedback and hides. It preserves their distribution preference, library, calendar, likes and comments. Those existing records may still inform the next feed.

Opting out affects future recommendations, including the owner's own feed. It does not revoke already delivered media, change library access or invalidate outstanding playback grants. Use the dive's privacy setting to restrict library access. No historical feed data is backfilled.

## Ranking and feedback checks

The player requests five clips and asks for the next page with two left. A skip needs foreground playback shorter than both half the clip and 1.5 media seconds. Longer partial views remain neutral until 85% of distinct playback is covered. Verify that native loops count the last interval, swiping after the entry does not penalize the clip, and a failed like earns no credit. A hide waits for acknowledgement, keeps the most recent Undo available during the visit and can be retried if the network fails.

For query planning, use an isolated PostgreSQL database with representative club data. Inspect first-page and later-page retrieval with `EXPLAIN (ANALYZE, BUFFERS)`. The seeded discovery sample reads at most 512 dive IDs from eight seeded points of the primary-key index, then checks eligibility for those IDs only. When few clips are eligible, it returns fewer candidates instead of scanning the catalog. The recent query still reaches every eligible clip, so a visit only ends when none remain. Monitor recent, newly added and code queries as the catalog grows. Reciprocal social ties are grouped by member and session before the 600-row limit. The PostgreSQL CI test replays the migration and verifies that a history reset serializes with a new ranking for the same viewer.
