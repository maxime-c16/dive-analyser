# A feed that learns what matters today

**For You is a separate, signed-in feed.** It uses the existing [ClipViewer](../../../frontend/src/components/clip-viewer/ClipViewer.tsx). Profiles, sessions, Series sheets and filtered library views keep their own order.

The first version uses an [adaptive scoring function](../../../backend/app/services/reels_ranking.py) and [viewer context](../../../backend/app/services/reels_context.py). The [API](../../../backend/app/api/v1/reels.py) serves a stable page at a time. Feedback informs the next page and later visits. Read the [rollout and retention notes](OPERATIONS.md) before enabling it.

The objective, satisfaction survey, randomized experiment and later trained model below describe how to evaluate and improve this version. The current feed uses an explainable rule for each outcome and a reproducible exploration bonus. It does not collect survey responses, train a population model or run an A/B test.

[Try the simulator](simulator.html) with the same 15 fictional attempts. Move practice from an hour before to an hour after. Bring a meet closer, change viewing history, then skip or ask for more. Changing history starts a different viewer. The bar shows the relative influence of five signals on a score. No signal owns any positions. The simulator starts with a known training history and no swipe data. Its feedback lasts only for this simulation.

## What makes a good visit?

A diver may open the app to watch friends and end up studying an entry. Another might look at two clips before practice and leave satisfied. Optimize for **the probability that this viewer found the visit worthwhile**. Sample an occasional optional “Was this worth watching?” at a natural pause, with the same sampling rule in every experiment arm. Measure response rate and results separately. An unanswered question is unknown.

While responses are sparse, use deliberate actions as provisional evidence. Track the share of visits with a deliberate replay, comparison, positive social action or “more like this” in the first five visible clips, counting each visit once and including short visits. Validate this proxy against responses and return on a separate day. Don't ship a winner based on time spent or reaction volume alone. Include passive viewers in satisfaction sampling.

## Retrieve broadly, then decide what to show

Start with bounded queries by recency, viewer history, active codes, calendar links, social interactions and lightly exposed clips. Union by dive ID and deduplicate by underlying video or source segment. These query limits control cost. They must never determine how many clips from a source reach the viewer. Keep an older, relevant reference eligible alongside new arrivals.

| Evidence for this viewer | How to score a candidate | What can go wrong |
|---|---|---|
| Social | Decayed, distinct interactions with this diver across sessions, reviewed synchro partners and recent shared practice. Start weakly from group overlap. | Ten reactions on one clip count as one interaction. Exclude email actions from feed attribution. Don't read message or comment text. |
| Training | Match recent attempts by code including position, height, apparatus and synchro. Before practice prefer clear references. After practice favor newly playable attempts from that session and comparable older attempts. | A possible practice is weak evidence. Never imply attendance. If no clips have arrived, keep references eligible. Avoid calling an ungraded attempt poor. |
| Competition | Match the viewer's own event-linked Series slots by code and height, with less weight for alternatives. Increase smoothly as the meet approaches. | A calendar event alone says little. Ignore blank slots, inaccessible events, declines and cancellations. Stop the preparation boost when the event ends. |
| Discovery | Score unfamiliar divers, groups of dives or apparatus adjacent to demonstrated interests. Learn how much novelty this person likes. | An unseen clip from an unfamiliar athlete needs a chance even with zero likes. Novelty to the viewer differs from uncertainty about a prediction. |
| Entertainment | Learn from voluntary replays, positive reactions and highlights such as a completed session vote. Discount tiny samples and normalize by qualified exposures once available. | Raw likes, difficulty and absolute scores favor the same athletes. Never give failed attempts, injuries or smacks an engagement bonus. |

One 205B from a training partner can score highly on all five dimensions. Store independent features for diver, family, exact code, height and format. Liking that 205B need not imply interest in every back dive or every clip of that person.

After a meet, use the viewer's linked [result rows](../../../backend/app/models/meet_results.py) to retrieve comparable practice by code and height. Present those as practice. A matching result does not identify a video of the competition. Never convert competition points to a training grade. Use [the scoring definitions](../../SCORING.md) and compare improvement only within an athlete's own comparable attempts.

## Rank and adapt

For a first release, use a small, inspectable model in the backend. Estimate each feature on a 0–1 scale. Keep missing evidence neutral and confidence low. For a person without a profile or activity, start with varied playable clips, recent club moments and some unfamiliar divers. Disable unavailable signals. Recompute as evidence arrives.

```text
influence = softmax(prior + personal_history + session_intent + context)
value(clip) = dot(influence, clip_features) + exploration_bonus - repeat_cost
```

- **Prior** gives a new member a start. Shrink its effect as independent evidence accumulates. Explicit preferences are durable and editable. A hide or mute removes the item or diver immediately.
- **Personal history** should learn over weeks. Update from multiple independent visits, downweight old observations and shrink sparse estimates toward the population. Do the same for affinity to a diver or code. A single practice binge should have little lasting effect.
- **Session intent** responds within a few swipes. For an initial rule, add a signed reward times the difference between the selected clip's features and the mean of the eligible alternatives. Decay the previous update on each action and clear it after inactivity. This gives little credit to features shared by every option. It's an approximation, since we don't know why a person reacted.
- **Context** combines time to practice, recent footage availability and proximity to a linked meet. Resolve dates in the event timezone. Learn per-person sensitivity to each cue across many comparable visits. If a viewer routinely skips preparation clips before meets, reduce that boost for them. Calendar context expires independently of preferences.
- **Sequence** selects the best remaining clip, then recomputes soft costs for repeating a diver, code or session in the last few swipes. Reduce the relevant cost when the viewer explicitly seeks more. Never show an exact duplicate within the visit. End a depleted feed gracefully.

The simulator uses illustrative history offsets, practice and meet curves, and a session update that retains 83% of the previous signal per action. It models neither cross-visit training nor randomized exploration. These are hypotheses to test. No production weights or engagement lifts have been measured.

When outcomes accumulate, train a regularized model shared across viewers with per-viewer adjustments. Predict deliberate review, social response, quick skip, hide and satisfaction separately. Use held-out satisfaction to calibrate how much each prediction contributes. Include interactions such as viewer × time to practice and replay × code match. Compare with the simple ranker before replacing it. The approach draws on [Meta's description of Instagram Explore retrieval and reranking](https://engineering.fb.com/2023/08/09/ml-applications/scaling-instagram-explore-recommendations-system/) and [TikTok's description of watch and skip signals](https://support.tiktok.com/en/using-tiktok/exploring-videos/how-tiktok-recommends-content). Neither gives us the right weights for this app.

## Feedback that can be trusted

1. **Separate exposure from delivery.** Issue an opaque impression ID per proposed clip. Count exposure only after its first frame is visibly playing in the foreground. Measure active playback, unique fraction watched and deliberate seeks separately. Compare similar durations. Account for 2× and slow motion. Exclude stalls, hidden tabs, automatic loops, time behind sheets and autoplay transitions from intentional actions. A fast swipe after a stalled start is a playback issue.
2. **Distinguish intent.** A deliberate rewind across the entry followed by another viewing is stronger technique evidence than a completion. A heart while watching a teammate is stronger social evidence. Both can contribute. A single fast swipe is weak negative evidence about this item. “Less like this” is stronger. Never turn a skip into a permanent dislike of a diver.
3. **Record minimum data.** Associate authenticated, expiring impression IDs with viewer, candidate, rank, time, policy version, context buckets, displayed alternatives and selection probability. Batch idempotent outcomes, deduplicate retries and reject cross-account or expired IDs. Keep this private store separate from [operational metrics](../../../backend/app/services/playback_metrics.py). No raw media URLs, text, emotions, exact schedules or public watch histories. Define retention, reset and deletion before collecting events.
4. **Learn beyond what already wins.** Among similarly promising candidates, occasionally sample with a known probability weighted toward uncertainty. Decay the bonus as evidence grows. Log the actual conditional probability after exclusions and previous selections. Estimate position bias with randomized near-ties. Correct exposure bias only where logged choices have support. Keep exact hides, privacy and playback eligibility outside the experiment.

## Integration and rollout

- Apply [club visibility and media authorization](../../../backend/app/services/user_access.py) before ranking. Start discovery with attributed public clips that can play. Recheck access on delivery, refresh and playback, invalidate removed items and their buffered copies, and never broaden access via a recommendation. Treat distribution separately from library visibility. Provide a way to opt out of being recommended. Exclude private and unattributed footage from this first version, including for staff.
- Read only the viewer's own [Series](../../../backend/app/api/v1/dive_series.py), [visible occurrences](../../../backend/app/services/calendar_access.py) and personal occurrence links. A shared sheet grants no media or calendar rights. If the optional calendar is off, use history alone. Show only safe reasons such as “Same 3 m dive” or “From your last session”. Never reveal another person's plans, absences, private notes or results links.
- Serve a small stable page of authorized attempt IDs with a viewer-bound cursor. Re-rank future pages from fresh feedback. Keep previous clips navigable and the immediate next clips stable except on a hide or revoked access. The [mobile player](../../../frontend/src/utils/reelsMedia.ts) can download up to 20 clips ahead on a weak connection. Avoid invalidating that work on every swipe.
- Start with a **chronological baseline** using identical eligibility and player behavior. Compare against personalized ranking without timing, then with timing. Use the same viewer assignment across visits. If traffic is sparse, stage the comparisons and collect qualitative feedback. Inspect new viewers, light users, frequent viewers, meet weeks and non-meet weeks separately. Hold out future sessions in offline checks to prevent leakage.
- Before a pilot, test cancellation, overlap, no profile, stale lists, privacy changes, exhausted supply, slow playback, retries and simultaneous sessions. Track hides, repeats, exposure concentrated on a few divers, startup failures and time to first frame. Investigate any access leak immediately. Roll back to the baseline if trust or playback suffers.
