# Club library sharing

> **Superseded (2026-12).** Dives are now visible to every signed-in member
> unless their diver made them private. The Account → Privacy opt-out, private
> pending deposits and sharing on acceptance are gone. See
> [Dives public by default](../REPO_WORKFLOW.md#dives-public-by-default).
> The rest of this page describes the earlier rollout; its
> `scripts/backfill_library_sharing.py` has been removed.

Account → Privacy controls ordinary signed-in club discovery and playback.
Sharing starts on. Switching it off masks the public dives of every diver
profile the account owns. For joint ownership, any owner's off setting masks
the profile for other club members. Owners retain access. Switching it on
restores clips marked visible individually. Guest links and jury requests
keep their own access controls. Signed media URLs already issued remain valid
for their original short lifetime.

New browser uploads and session triage clips preselect sharing with club
members; existing candidates keep their stored choice. Dives published this
way and by the backfill stay out of guest-capable judging rooms
and are excluded from automatic reviews by default. Owners can opt into
automatic reviews separately. Pending third-party deposits remain private.
New session cuts deposited for another member follow the club-sharing
default when accepted, as announced in the deposit email and review page.
Deposits made before this update keep their stored visibility.

Apply `backend/migrations/add_deposit_share_on_accept.sql` before shipping
the backend that introduces sharing on acceptance.

## Rollout

1. Apply `backend/migrations/add_automatic_reviews.sql` (required: browser
   upload and triage publication write `review_exclusions`),
   `backend/migrations/add_library_sharing.sql` and
   `backend/migrations/add_media_cache_playback_lookup.sql` and
   `backend/migrations/triage_public_default.sql` before shipping
   the backend. Ship the backend and frontend. Record the UTC cutoff before
   the new upload default goes live so the backfill cannot pick up new
   private choices.
2. Announce the audience, switch date, and Account → Privacy setting before
   publishing historical dives. Club members can play and download shared
   clips through the existing library controls. Give members time to opt out.
   On a host with app database access, run the following from the backend
   directory.

   ```sh
   PYTHONPATH=. python -m scripts.backfill_library_sharing plan \
     --before '<UTC cutover timestamp with offset>' --output candidates.jsonl
   ```

3. Review the counts and manifest. Keep the header and only the rows cleared
   for club sharing. The database cannot recover whether an old private flag
   was deliberately selected. Exclude any explicit private choices known
   through other records, and any footage whose permissions are unclear.
   The plan also excludes pending deposits, lineups, missing video identities,
   unattributed dives, dives without an active owner, and opted-out owners.
   Keep the manifest outside version control.
4. On the announced date, run against the reviewed manifest.

   ```sh
   PYTHONPATH=. python -m scripts.backfill_library_sharing apply approved.jsonl
   ```

   The command updates at most 200 dives per transaction. It rechecks current
   ownership preferences, eligibility, and each row's planned revision. Rerun
   the same manifest to resume after a failure. Review the reported counts.
5. Verify with a second member that an eligible migrated dive is discoverable
   and playable, an opted-out library and an excluded clip stay private, and
   the migrated dive stays out of automatic reviews and guest room playlists.

## Rollback

Run `PYTHONPATH=. python -m scripts.backfill_library_sharing rollback` to
restore privacy for journaled rows still at the revision written by the
backfill. Review rows skipped because they were edited later. Club-only room
restrictions and review exclusions are retained. Roll forward on the backend
after collecting opt-outs, since older servers do not enforce the account
setting.
