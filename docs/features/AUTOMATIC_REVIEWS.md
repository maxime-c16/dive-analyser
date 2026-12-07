# Automatic community reviews

The daily selection is the default entry in Evaluations. Public dives attributed
to a diver can participate if that diver has an active owner or has no owner
binding. Dives bound only to inactive owners, unattributed dives, private dives
and clips excluded in Community scores are ineligible.

The API accepts a selection size from 1 to 20, with a default of 5. A selection
may contain fewer playable dives or be empty. Each owner account gets its first
candidate before a second candidate from any owner. Unbound divers each get
their own group. Within a group, candidates prioritize fewer automatic votes,
then recent dives, then ID. Shared-owner bindings use the lowest active owner
account ID for distribution. Every binding applies to self-review exclusion.

Daily selections are created lazily on the first POST and keyed by UTC date.
On-demand selections use a client UUID. Both are stored transactionally;
PostgreSQL serializes allocations per reviewer. They do not reserve media from
other reviewers. An unconsumed selection excludes its items from other
selections for 24 hours. Skips cool down seven days; submitted automatic votes
exclude a dive permanently for that account. Daily retries do not replace
items, including an empty selection. Returning to a stack revalidates all
items. Media warm-up is limited to three unavailable candidates per new stack
POST and uses the existing idempotent media job preparation; GETs create no jobs.

Automatic votes and requested evaluations use separate tables. A reviewer
can submit one vote per dive across both circuits. A second vote through the
other circuit returns `409 RATING_ALREADY_SUBMITTED`. Ratings snapshot video
identity and dive context. Votes and scores never overwrite official scores,
DD or analytics. Community scores
are per dive, count distinct reviewers, and are always labelled experimental
and provisional. There is no cross-diver leaderboard. A mean alone cannot
correct reviewer severity, collusion, footage quality or sparse coverage.

All automatic endpoints require active browser authentication and mutation
origin checks. Media URLs remain authenticated and are reauthorized on every
request. No private notes or download URLs enter a stack. Visibility, exclusions,
owner binding/activity and self-review are checked again on votes and media.
Owner exclusions and votes lock the dive row on PostgreSQL. Exclusions retain
historical votes; deletion of a dive cascades its automatic records.

## Deploy

Apply `backend/migrations/add_automatic_reviews.sql` against server PostgreSQL
before `ci/ship.sh server` (after its required dry run). The SQL is additive and
idempotent. Missing tables return 503 from automatic endpoints, leaving manual
evaluations available. No Mac worker code changes are required. App rollback
can leave these additive tables in place.

## Validation

API integration tests cover access, unbound divers, configurable sizes, daily and
on-demand retry identity, skips, immutable votes, cross-circuit duplicate
rejection, withdrawal and disabled owners. Frontend tests cover automatic routing,
finite stacks, resumption and opt-out controls; the existing jury state-machine
suite continues to exercise the shared immersive stage.

Historical automatic votes remain immutable. Votes by a current owner are
excluded from community aggregates and selection priorities, including votes
submitted before account binding.

Automatic playback can use the verified original backbone through the existing authenticated playback route after checking automatic-review eligibility. Cached 720p/original remains available; proxy-only clips trigger preparation and the player polls for HQ for up to 90 seconds. The normal playback route continues to enforce storage integrity and authorization.
