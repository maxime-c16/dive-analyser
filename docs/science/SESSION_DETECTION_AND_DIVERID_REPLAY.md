# Session detection and DiverID replay

Local development measurements on 17 December 2026. No live assignments or media were changed.

## Detection

The default Mac scanner now overlaps two independent calibration probes, uses float32 SIFT matching, prefers four software decoder threads for common AVC formats through 1080p, and drops unused frames before GPU download for unrotated HEVC Main 10. Standard decoder fallbacks remain available. The pixel format matters. Synthetic tests with GPU scaling produced different grey frames, so scaling still uses the original filter.

A paired replay ran each detector CLI once per window in separate processes, alternating baseline and fast order. The baseline was ad6c7899. Both used the same older camera bundle from the calibration lab and five 45-second 480 × 480 AVC transcodes from one recording. Times include process startup, probing, calibration and scanning. They exclude upload, fetching the source and generating review clips. Other tests ran concurrently for part of the final replay.

| Mode | Wall time for 225 s | Proposals | Marked moments matched |
| --- | ---: | ---: | ---: |
| Baseline | 27.08 s | 25 | 18/21 |
| Fast | 14.00 s | 25 | 18/21 |
| Fast with independent lanes | 14.99 s | 27 | 19/21 |

All five default output JSON objects matched the baseline, including scores. The label comparison used a one-to-one pairing within one second. The labels are selected review moments and include a near-simultaneous pair counted as one. They cannot establish precision, full-session recall or performance on full-resolution originals.

The optional lane pass keeps the combined proposals and looks for additional peaks with distinct lane evidence. An extra proposal can still be a duplicate or foreground motion. It merges peaks closer than eight frames, and the audio model was trained on the combined gate. The worker leaves this mode off. To inspect added events, use the local CLI from the Mac agent directory with the matching private bundle.

```sh
python3 -m src.dive_detector "$VIDEO" --assets "$ASSETS" --independent-lanes
```

The optional proxy benchmark runs from the repository root. Keep sources, manifests, caches, labels and raw scorer artifacts outside the checkout. See [the calibration protocol](SESSION_DETECTOR_CALIBRATION.md) for private label format. A manifest can map label keys to file paths. Use the same keys in both files.

```sh
python3 experiments/core_detection/benchmark_detection_proxy.py \
  --assets "$ASSETS" --manifest "$MANIFEST" --labels "$LABELS" \
  --profiles 320p-15fps --encoder libx264 --crf 16 --reuse-runs 1
```

A separate run on the five transcodes during development matched all 25 proposal times. The source took 12.36 s, proxy creation took 3.03 s and the first proxy scan took 11.82 s. Building a new proxy for one scan cost extra time. The benchmark reports first invocation and repeated invocation separately. It does not flush operating system caches. Agreement with the source says nothing about missed dives.

## DiverID

For solo assignments, after confirmation the next clip can come from the same likely group. With no such match the queue prioritizes ambiguous turns. Nothing is assigned on the strength of a rotation prediction.

The solver uses the loaded pending clips on one session clock and visible solo confirmations. It estimates the cycle in seconds and in turns, then passes transition evidence forward and backward. Grouping requires a local majority of confirmations, repeated evidence for the diver, timing support and a score margin. These heuristics have no probability calibration. Pagination, skipped clips and missing roster entries can all affect the result. This rotation solver uses no visual feature; the appearance vectors described under "In the product" are a separate signal.

The offline replay runs the UI solver with Node 24+ and Python. It reveals only reviewer-selected labels, then evaluates both rankers on the same remaining clips. The optional appearance comparison uses foreground histograms from the same recording. Missing tracks remain in the evaluation. The replay has access to a complete list of eligible turns, while the app only has a loaded page and its surrounding context.

```sh
python3 experiments/diver_id/session_replay.py --synthetic --seed 1301 --batches 10
python3 experiments/diver_id/session_replay.py --labels "$PRIVATE_CSV"
python3 experiments/diver_id/session_replay.py --labels "$PRIVATE_CSV" --features "$PRIVATE_JSONL"
```

Use the [existing export](../../experiments/diver_id/export.sql) and [feature extraction instructions](../../experiments/diver_id/SELF.md). The replay excludes rejected, multi-assignment child and synchronized clips and duplicate timestamps. It prints aggregate metrics only.

The following results come from 100 **simulated** sessions with variable cadence, adjacent swaps, skipped turns and departures. The simulation assumes correct human answers, no false detections, and five to eight initial divers. It does not validate real-world identification.

| Confirmed budget | Remaining | Rotation first | DiverID first | Rotation top three | DiverID top three | Correct / grouped |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 20% | 7,008 | 18.29% | 19.78% | 54.24% | 55.81% | 0/0 |
| 50% | 4,380 | 28.31% | 43.11% | 79.27% | 85.37% | 74/90 |
| 80% | 1,781 | 63.90% | 79.62% | 96.63% | 98.88% | 310/347 |

At the last checkpoint, 310 of 1,781 remaining clips were grouped correctly, giving 17.41% grouping recall and 89.34% precision. The correct diver appeared in the first three suggestions on 1,761 clips. Those are different outcomes. A separate replay on 14 real sessions produced the following results on the remaining labeled solo clips. This suggestion replay excludes rejects.

| Confirmed budget | Remaining | Rotation first | DiverID first | Rotation top three | DiverID top three | Correct / grouped |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 20% | 864 | 21.64% | 22.45% | 56.25% | 55.90% | 0/0 |
| 50% | 541 | 28.65% | 33.64% | 77.08% | 74.12% | 3/5 |
| 80% | 220 | 48.64% | 52.73% | 87.27% | 86.36% | 10/14 |

The real sessions favor the new first choice and the existing top three. Keep the queue change opt-in.

## Automatic review with no same-day confirmations

The private snapshot covered 14 recording dates, 1,061 confirmed solo dives and 199 rejected clips. The final three dates supplied 194 dives and three rejects. For each of these dates, the historical gallery includes only dives recorded **and confirmed** before that day. It excludes the test session across cameras and dates. Earlier test days can contribute to a later gallery once a human has confirmed those dives. No predicted identity enters training.

Each diver gets a binary classifier against the other confirmed divers. Each profile searches the entire query batch. The strongest profile competes with the runner-up for each clip. Provisional grouping requires at least three examples, a score of 0.60, a lead of 0.35, two of three nearest neighbors, cosine similarity above 0.15, positive separation and the same winner in at least four of five refits dropping different examples. Scores are uncalibrated. All grouping results below are offline simulations.

| Historical evidence | Scored / 197 | First / 194 | Top three / 194 | Correct / grouped | Precision | Recall | Grouped / 197 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Most frequent prior identities | 197 | 30 | 78 | — | — | — | — |
| Strobe images, color, motion and DINOv2 | 185 | 49 | 90 | 10/16 | 62.50% | 5.15% | 8.12% |
| Mac worker track colors | 74 | 11 | 23 | 7/24 | 29.17% | 3.61% | 12.18% |
| Learned pair scores | 185 | 26 | 55 | 0/0 | Undefined | 0% | 0% |

Recall divides correct assignments by all confirmed dives. Coverage divides all assignments by all evaluated candidates. Missing features, abstentions and unseen divers remain in the denominators. The pair model trained on three earlier dates available before the holdout and used two more for calibration. No tested cutoff yielded even 20 error-free assignments across 126 calibration queries. That screening rule alone could not establish 99% precision.

The strobe library contained 1,032 usable descriptors, all from kept clips. It can overstate performance on an unreviewed queue. On 47 held-out dives from one date with both library images and cached previews, the historical profiles put the correct person first on 6 library images and 7 previews. Top-three counts were 12 and 10. Only 1 of 3 provisional library assignments and **0 of 4** preview assignments were correct. All three held-out rejected clips lacked usable features. Wrong assignment rates on scored false detections remain unknown.

### Searching from a profile

Count each known diver once per date where they have a confirmed dive. Across 17 such searches, historical strobe profiles returned a correct clip first 7 times and within three results 11 times. Track profiles produced rankings for 9 of the 17 searches and a correct first result for 5. Neither route grouped a clip under any of the 44 profiles without a confirmed dive on that date, counting each profile separately per date. On the smaller preview subset, 3 of 4 present profiles found a correct clip within three results, and 1 of 18 profiles absent from the subset received an incorrect assignment. These absences apply only to labeled clips. A person could be in the unreviewed footage.

### Open-set checks

Eight dives came from two people with no previous confirmation at the time of review. Even a perfect classifier restricted to previously confirmed identities could recover at most 186/194 (95.88%). Requiring an available strobe descriptor for both query and profile reduces that ceiling to 178/194 (91.75%). Reaching 99% across all participants requires a way to enroll new people or ask for their first confirmation.

For a separate stress test, take each represented diver in turn and remove all their references before fitting the scaler, classifiers, neighbors and stability checks. Search again on that person's clips. Every assignment in this test is an error. Each clip counts once within each scenario.

| Scenario | Eligible dives | Scored | Wrong assignments | Wrong / scored |
| --- | ---: | ---: | ---: | ---: |
| Naturally unseen, historical strobe | 8 | 7 | 1 | 14.29% |
| Naturally unseen, historical track | 8 | 5 | 1 | 20.00% |
| Withheld identity, historical strobe | 186 | 178 | 11 | 6.18% |
| Withheld identity, historical track | 118 | 52 | 13 | 25.00% |
| Withheld identity, preview subset | 40 | 40 | 4 | 10.00% |
| Withheld identity, local track at 50% | 188 | 50 | 11 | 22.00% |

For the historical track route, another 68 dives had prior human labels but no usable earlier track for their diver. It scored 17 and assigned 6 incorrectly. Naturally unseen cases are few and repeated dives from the same person are correlated. None of these rates certify performance on new sessions.

### Learning within one recording

Only eight recordings had a version-matched worker track for at least one labeled dive. This separate simulation reveals the earliest fraction of reviewed candidates per recording, then evaluates the rest. The session mix and denominators differ from the historical test. At halfway, the remaining 230 candidates included five rejects, 12 dives from unseen people and 25 dives whose diver had no usable reference track. None of those three subsets received a score. A zero assignment count on them provides no evidence of discrimination.

| Fraction revealed | Remaining | With tracks | Scored | Correct / grouped | Precision | Recall | Coverage |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 25% | 345 | 135 | 88 | 17/22 | 77.27% | 5.06% | 6.38% |
| 50% | 230 | 89 | 58 | 14/18 | 77.78% | 6.22% | 7.83% |
| 75% | 117 | 46 | 44 | 7/9 | 77.78% | 6.09% | 7.69% |

### Reproduction and safeguards

Use a private working directory outside the checkout with mode 0700 and a restrictive umask. The [read-only query](../../experiments/diver_id/review_export.sql) supplies candidate metadata. Use one consistent export time zone. The Mac observation JSON is an array containing id, video, candidate and features, with the last two encoded as JSON strings. The loader checks the video, ETag, revision, cut window and hit time. It uses the final 123 palette coordinates. The [offline extractor](../../experiments/diver_id/track_gallery.py) can also produce this format from cached preview windows and local ONNX weights. Optional person embeddings are separate from the palette evaluation.

For library and preview inputs, keep one numeric clip ID per WebP filename in separate private directories. For previews use the chrono output of [animated_visuals.tile](../../backend/app/services/animated_visuals.py) on the matching cached window. Ordinary still sequences are ineligible. Tile archives are keyed by ID only, so regenerate them for each snapshot and never reuse them for revised clips. Extraction needs local DINOv2 ViT-S/14 source and weights, PyTorch, OpenCV, Pillow and NumPy. Evaluation needs NumPy, scikit-learn and threadpoolctl.

```sh
umask 077
python3 experiments/diver_id/profile_tiles.py "$LIBRARY" "$PRIVATE/history.npz" --dino "$SOURCE" "$WEIGHTS"
python3 experiments/diver_id/profile_tiles.py "$PREVIEWS" "$PRIVATE/query.npz" --dino "$SOURCE" "$WEIGHTS"
python3 experiments/diver_id/automatic_review.py --rows "$PRIVATE/rows.csv" \
  --history "$PRIVATE/history.npz" --previews "$PRIVATE/query.npz" \
  --observations "$PRIVATE/observations.json" --output "$PRIVATE/review.json"
python3 experiments/diver_id/review_folders.py --snapshot "$PRIVATE/review.json" \
  --current "$PRIVATE/refreshed.csv" --clips "$PRIVATE/windows" --output "$PRIVATE/sorted"
```

Only aggregate measures go to stdout. The 24-hour private snapshot stores local and historical ranked searches separately. Only accepted same-recording hits can enter provisional folders, subject to a veto from a conflicting strong pair score. Materialization rechecks pending state and clip version against the refreshed export, copies available previews into a new directory and leaves the originals untouched. Local files persist after the snapshot expires.

In the private queue, 65 of 106 eligible candidates had features for a historical search across 22 profiles. Local profiles scored 40. Eight clips went to four provisional folders, 58 to unresolved and 40 had no available preview file. All eight groupings lack ground truth. These scripts have no publication or database-write path. Keep human confirmation for every assignment.

## Second recognition replay

This exploratory comparison reuses the same held-out dates, so it needs independent replication. The new [adaptive replay](../../experiments/diver_id/adaptive_review.py) subtracts each recording's median when six or more unlabeled examples are available. It weights color quantiles, hue histograms and optional DINOv2 embeddings equally. This requires a batch and can use later images in the same recording. No query identities enter normalization. A proposed assignment must beat the best matching negative reference for that profile, have three examples, lead by at least 0.10 and win at least two feature families. The negative reference check uses the training gallery and gives no statistical precision guarantee.

### No confirmations on the test day

The historical strobe search still got 49 first choices right out of 194 dives. Top-three hits fell from 90 to 88. The new gate abstained on all 197 candidates and all 178 scorable withheld-identity trials. Precision is undefined. With real previews it got 5 first choices and 11 top-three hits out of 47, with zero assignments. The gate removed the four earlier errors on previews by removing every assignment.

### Learning during review

The chronological worker test uses the same eight recordings as before. After revealing half of each recording, only 58 of 230 candidates could be scored. The baseline assigned 14 correctly and 4 incorrectly. The adaptive route assigned 9 correctly and 5 incorrectly. Requiring both models to agree assigned 8 correctly and 3 incorrectly, with 6 false acceptances across 53 scored withheld-identity trials. Keep the existing worker unchanged.

In a separate experiment, use only examples from the test day and strobe images. With 98 chronological confirmations across three days the remaining 99 dives yielded 63 top-three hits and 13 correct assignments out of 18. Two of five naturally unseen dives were misassigned. Hiding each represented person in turn gave 9 false acceptances from 88 scores.

Selecting 98 visually diverse, time-spaced examples instead yielded 16 correct assignments out of 25, with 96 dives and 3 rejects left. One unseen dive remained. The withheld-person test gave 14 false acceptances from 87 scores. Selection changes the remaining population. The strobe archive also disproportionately represents kept dives, so these results cannot be transferred directly to an unreviewed queue.

### Tracking and cross-checks

Starting with the same cached person detections for 114 previews from one recording, 78 had tracks. Single-frame gap interpolation and backward optical flow with a forward consistency check extended 54 tracks. The total rose from 470 to 581 box positions. These positions have no independent localization labels. Of 47 labeled previews, the first 23 provided human examples. The remaining 24 included nine without tracks.

| Method | First / 24 | Top three / 24 | Correct / assigned | False accepts / scored when withheld |
| --- | ---: | ---: | ---: | ---: |
| Original track with DINOv2 | 9 | 14 | 4/7 | 4/15 |
| Extended track with DINOv2 | 4 | 14 | 3/6 | 3/15 |
| Extended track with color alone | 4 | 12 | 3/6 | 6/15 |
| Original with extended-track veto | 9 | 14 | 3/6 | 3/15 |
| Original with preview strobe veto | 9 | 14 | 3/4 | 2/15 |

A veto requires the second view to rank the same identity first. The additional track positions hurt first-choice accuracy. Keep tracking opt-in. The strobe veto is promising only as a review aid. All methods fall short of the unattended sorting targets.

### Reproduce

For new paired archives run the track extractor twice on identical aligned inputs with the same weights and execution provider. Use the same private snapshot throughout. This replay reused cached full and zoom detector paths before applying the two crop strategies. New detector inference may vary. Each archive contains one 123-value palette and 384-value embedding per track. The replay rejects mismatched track sets.

```sh
umask 077
python3 experiments/diver_id/track_gallery.py --rows "$PRIVATE/rows.csv" --clips "$PRIVATE/windows" \
  --weights "$ONNX" --dino "$SOURCE" "$WEIGHTS" --output "$PRIVATE/base.json" --archive "$PRIVATE/base.npz"
python3 experiments/diver_id/track_gallery.py --rows "$PRIVATE/rows.csv" --clips "$PRIVATE/windows" \
  --weights "$ONNX" --dino "$SOURCE" "$WEIGHTS" --output "$PRIVATE/extended.json" --follow --archive "$PRIVATE/extended.npz"
python3 experiments/diver_id/adaptive_review.py --rows "$PRIVATE/rows.csv" \
  --history "$PRIVATE/history.npz" --previews "$PRIVATE/query.npz" --observations "$PRIVATE/observations.json" \
  --original "$PRIVATE/base.npz" --followed "$PRIVATE/extended.npz" \
  --enrollment-output "$PRIVATE/enrollment.json" --budget 8
```

The optional enrollment file contains versioned pending candidates for human review, with no identity selected. It grants no permissions and writes nothing to the app. Refresh eligibility before using it. Eight candidates matched the refreshed private export. They remain unconfirmed.

## Learned pair similarity, rotation and active review

The [combined replay](../../experiments/diver_id/fusion_review.py) fits a [visual pair model](../../experiments/diver_id/pair_metric.py) on 301 earlier confirmed clips, then trains a separate ranking model on repeated masks of 141 later development candidates. All development labels were available before the three test days. Repeated masks supply different review contexts for the same footage. The test dates have been used in prior experiments and are exploratory.

The ranking model combines nearest visual examples, regularized profiles fitted to confirmed session clips, [turn timing](../../experiments/diver_id/rotation_metric.py), competitor margins and recent cadence. It abstains for a query within two seconds of a confirmation in the same session. The [simple comparison](../../experiments/diver_id/fusion_baseline.py) uses centered visual similarity and votes based on a typical number of turns, with the same ranking procedure.

### Identical queries

| Mask | Dives | Simple first | Learned first | Simple top three | Learned top three |
| --- | ---: | ---: | ---: | ---: | ---: |
| Historical profile search only | 194 | 36 | 17 | 75 | 61 |
| Historical profile search on cached previews | 47 | 3 | 2 | 11 | 8 |
| Chronological first half confirmed | 99 | 32 | 30 | 64 | 72 |
| Half confirmed across the session | 97 | 37 | 36 | 74 | 78 |
| Chronological first half on cached previews | 24 | 8 | 6 | 16 | 14 |

Cold search ranks prior identities by mean similarity of the three closest available examples. Eight dives had no prior identity. The learned pair model transferred poorly to historical search. The combined ranker helped shortlists on the strobe library, but the cached preview result did not replicate this gain.

### Review uncertain clips first

Start with a random example from each interval covering roughly 20% of the session in total. Reveal the lowest-confidence clips in batches of up to 10% of the original session, updating profiles and rotation after each batch. Budgets include rejected clips. The table averages ten initial selections, seeds 72 through 81. After the first batch each model can select different queries. These are repeated measurements on the same three dates.

| Human budget | Simple first | Learned first | Simple top three | Learned top three |
| --- | ---: | ---: | ---: | ---: |
| 50% | 39.57% | 40.10% | 72.17% | 77.88% |
| 80% | 61.22% | 53.41% | 78.78% | 83.17% |

The strict rule requires three visual examples, both visual and rotation support, score at least 0.95 and margin at least 0.75. It accepted zero clips across these replays and on 106 pending candidates. Coverage and automatic recall were zero. Precision was undefined.

A diagnostic rule retaining support but using a score of 0.85 without a margin accepted 21 correct out of 30 decisions at halfway and 14 out of 14 at 80%. Those last 14 decisions covered only 12 distinct clips. For the roster stress test remove all current-session confirmations for each diver in turn, retaining the positions as unlabeled turns. The global model stays fixed, so the diver can have been seen in development. At 80% the diagnostic rule falsely accepted 12 out of 405 scored trials across nine distinct clips. At halfway it falsely accepted 13 of 964. Do not enable unattended routing from these scores.

Run each comparison in the private environment. The optional output contains private rankings for human review. Omit it for aggregate-only execution.

```sh
umask 077
python3 experiments/diver_id/fusion_review.py --rows "$PRIVATE/rows.csv" \
  --history "$PRIVATE/history.npz" --previews "$PRIVATE/query.npz" --repeats 10 --baseline
python3 experiments/diver_id/fusion_review.py --rows "$PRIVATE/rows.csv" \
  --history "$PRIVATE/history.npz" --previews "$PRIVATE/query.npz" --repeats 10 \
  --output "$PRIVATE/rankings.json"
```

### Using the unknown-diver state as a veto

The rotation model can now return the share of real-turn probability assigned to a diver outside the roster. This diagnostic is measured before normalizing the known identities. It is unavailable with a singleton roster or degenerate timing. The replay tests whether the share falls below the model's 6% transition prior, withholding a decision if the value is unavailable. The threshold is exploratory and the score is uncalibrated.

| Human review | Diagnostic rule | Correct / assigned | False assignments with identity hidden |
| --- | --- | ---: | ---: |
| 50% | Score at least 0.85 with visual and rotation support | 21/30 | 13/964 |
| 50% | Also require low unknown probability | 18/23 | 7/964 |
| 80% | Score at least 0.85 with visual and rotation support | 14/14 | 12/405 |
| 80% | Also require low unknown probability | 9/9 | 8/405 |

Counts pool ten review masks on the same three dates. The hidden-identity column is a separate stress test. It counts only trials with a ranking. With 80% reviewed, the veto removed five correct assignments from the ordinary replay while preventing four errors under roster removal. It does not justify unattended sorting. Known-diver rankings, all existing diagnostics and the strict rule were unchanged.

## Recognition from full-resolution take-off crops

Every earlier test used 540-pixel previews or strobe tiles, where the diver is about 40 pixels wide. The source recordings are 1080 × 1920, and before take-off the diver is clearly recognisable. This section measures a pipeline built on that. All of it is offline. Nothing was assigned in the app.

### Pipeline

1. Fetch a window from the source recording for each reviewed candidate, from 8 s before to 2.5 s after the detector time, by HTTP range. No transcode.
2. [Find the diver](../../experiments/diver_id/takeoff_crops.py). Motion and a gravity fit locate the fall that ends where the session detector usually fires for that recording. A zoomed person detector searches the take-off area. The diver is the upright person of the expected size who is gone after the entry. That person is followed back in time, and the tracker stops instead of switching person. Up to eight native-resolution crops are kept. The index records doubt (`ambiguous`, `loose_scale`, `subject_conf`).
3. [Embed each crop](../../experiments/diver_id/takeoff_embed.py) with pretrained person re-identification models. Weights stay outside the repository.
4. [Train a small club head](../../experiments/diver_id/takeoff_train.py) on the confirmed dives of earlier dates, with identities pooled across days. For a development date, the head trained without that date is used.
5. [Benchmark](../../experiments/diver_id/takeoff_bench.py) and [simulate a review sitting](../../experiments/diver_id/takeoff_review_sim.py).

### Crop yield

The private snapshot has 1,061 confirmed solo dives and 199 rejected candidates on 14 dates. The last three dates (194 dives, 3 rejects) are the test set. They were reused from earlier sections, so results are exploratory.

| Extractor | Confirmed dives with 3+ crops | Test dates | Rejected with 3+ crops | Nearest clip is the same diver, among cropped |
| --- | ---: | ---: | ---: | ---: |
| Person boxes only | 65% | 50% | 20% | 74% |
| Motion, gravity fit and zoom | 82% | 72% | 25% | 87% |
| Same, with relaxed upright views and a second anchor | 89% | 81% | 28% | 88% |

The last column is leave-one-out inside a recording with one pretrained model. In a hand check of the same 42 development clips, wrong-subject clips with three or more crops fell from 6 to 2. The fallback for an unexpected body scale is wrong about one time in three. The review simulation skips those clips. The relaxed extractor adds crops for more dives, and more of the added crops show the wrong person: of 40 newly cropped development clips checked by hand, 33 were right. The combined set below keeps the stricter crops where they exist and uses the relaxed ones only for the other clips.

### Ranking

Test dates, 194 dives. A dive with no crops counts as wrong. Rotation is the timing model from the sections above, with weights fitted on development dates.

| Evidence | 3 confirmations per diver, first choice | Half reviewed, first choice | 80% reviewed, top three | No confirmation that day, first choice |
| --- | ---: | ---: | ---: | ---: |
| Best earlier result in this document | — | 40% | 83% | 25% |
| Pretrained model, vision only | 60% | 60% | 54% | 56% |
| Club head, vision only | 61% | 62% | 54% | 54% |
| Club head with rotation | 66% | 72% | 88% | 54% |

Crops exist for 144 of the 194 test dives, which caps the vision columns at 74%. With every other clip of the day named, the club head puts the right diver first on 92% of the cropped test dives.

### Review sitting with automatic sorting

The simulation names one clip at a time, always the one least like anything already named. After each answer, an unnamed clip is assigned without a tap when its three nearest named clips of one diver average a cosine of at least 0.5 and lead the next diver by 0.4, with at least two named clips for that diver. Only human answers are references, and a clip the extractor doubted is never a reference. Clips the extractor doubted and clips with no crops always go to the reviewer. Rejected candidates stay in the queue as distractors. The two thresholds are the pair that needed the fewest taps on development dates at 99% precision.

| | Candidates | No crops | Named by hand | Sorted automatically | Correct | Precision (95% lower bound) | Rejects assigned |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Stricter crops, development, 11 dates | 1,063 | 234 | 307 | 522 | 517 | 99.0% (97.8%) | 1 |
| Stricter crops, test, 3 dates | 197 | 51 | 51 | 95 | 93 | 97.9% (92.7%) | 0 |
| Combined crops, development | 1,063 | 167 | 392 | 504 | 500 | 99.2% (98.0%) | 2 |
| Combined crops, test | 197 | 29 | 81 | 87 | 86 | 98.9% (93.8%) | 0 |

The combined set runs with `--late-conf 0.5`, which sends relaxed crops with a low subject confidence to the reviewer. Its thresholds were 0.6 and 0.3.

With either crop set, about half the queue sorts itself at about 99% precision. On the test dates the reviewer names 102 to 110 clips instead of 197. Both wrong test assignments with the stricter crops were clips whose crops showed a man diving from the far platform at the same moment as the labelled dive. The recognition was right about the picture. The picture was of the wrong person.

Three variations did not move this result. The relaxed crops alone reached 97% at best on development dates. Requiring a second model to agree on the diver added under 4% more automatic assignments at the same precision. Other counts of nearest references were worse.

Pre-sorting from earlier dates before the first tap never met the precision target on development dates, so it is off. The same person in another swimsuit on another day is still too uncertain.

### In the product

The product uses one pretrained model, CLIP-ReID, because the Mac worker has no PyTorch. The [worker](../../mac-agent/src/diver_identity.py) runs the stricter extractor and the model through ONNX and sends one vector per candidate. It learns each recording's fall timing from the recording's first clips. The [backend](../../backend/app/services/clip_identity.py) stores the vectors and serves how alike the clips of a session are. The worker alternates vectors with review previews, so they exist before a reviewer opens the session. The backend applies the rule when a vector arrives, on behalf of the reviewer who named the nearest reference, and the review page applies it after each answer. A clip a reviewer took back is never assigned automatically again.

The backend also fits one projection on every clip a reviewer named, in the background. It shrinks what varies between clips of one diver on one day. It needs 150 such clips and is refitted as answers accumulate. Automatic assignments never teach it.

The table uses the worker's own vectors, with clips of three or more crops. Each date uses a projection fitted on earlier dates only. In the product the projection also sees the few clips already named in the session under review.

| Likeness | Rule (score, margin) | Development: sorted, correct | Test: sorted, correct |
| --- | --- | ---: | ---: |
| Pretrained model alone | 0.4, 0.5 | 378, 378 | 58, 58 |
| With the projection learned from reviewer answers | 0.4, 0.3 | 494, 492 | 82, 82 |

What a reviewer later does with an automatic assignment is recorded as confirmed, changed, rejected or undone. Admins see the totals on the Operations page.

### What limits it

- 15% to 25% of candidates have no usable crops, depending on the crop set. Most are divers tracked without a clean upright view, and one venue with a low wooden ceiling accounts for most of the rest.
- Two dives within a second of each other can attach the wrong person to a clip.
- Test precision rests on fewer than 100 assignments. The lower bound is about 93%. More reviewed dates are needed before any claim of 99%.
- The reviewer's first clips per diver are still needed every day.
- The product path has not run against live recordings yet. Its numbers come from replaying the private windows through the worker's code.

### Reproduce

Keep windows, crops, features and archives in a private directory with mode 0700.

```sh
umask 077
python3 experiments/diver_id/takeoff_crops.py --rows "$PRIVATE/rows.csv" --windows "$PRIVATE/src" \
  --weights "$YOLO" --output "$PRIVATE/crops" --survey 10
python3 experiments/diver_id/takeoff_crops.py --rows "$PRIVATE/rows.csv" --windows "$PRIVATE/src" \
  --weights "$YOLO" --output "$PRIVATE/crops"
for model in siglip2_reid clip_reid personvit_msmt17; do
  python3 experiments/diver_id/takeoff_train.py features --crops "$PRIVATE/crops" --backbone "$model" \
    --output "$PRIVATE/feat/$model.npz" --views 1
done
python3 experiments/diver_id/takeoff_train.py train --rows "$PRIVATE/rows.csv" --feat "$PRIVATE/feat" \
  --crops "$PRIVATE/crops" --backbones siglip2_reid clip_reid personvit_msmt17 --views 1 \
  --output "$PRIVATE/emb/club.npz"
python3 experiments/diver_id/takeoff_review_sim.py --rows "$PRIVATE/rows.csv" --emb "$PRIVATE/emb/club.npz" \
  --index "$PRIVATE"/crops/index-*.jsonl
```
