# Session detector calibration benchmark

The detector uses the landmarks of a known pool view to place its crossing
zones. A sparse survey checks whether those zones have moved. A change must
agree on three nearby frames before the detector uses the new geometry.
Missing landmark matches can come from foreground obstructions, so a failed
probe alone leaves the previous calibration in place.

During the regular decode, a three-frame median provides the reference for
the confirmed view. The obstruction check samples at 5 Hz. It looks for a
near-uniform frame, loss of reference structure across every crossing zone,
or a large foreground component covering at least half of each zone. Evidence
must persist around the proposal. This leaves an optically visible lane
eligible even when another lane is blocked.

## Experiments

- Raising the allowed corner displacement from 96 to 220 pixels and relaxing
  line visibility still left both new views unrecognized on the sampled
  footage. Two dedicated references cover the tilted SNMT view and the
  water-level INSEP view.
- On five 45-second windows from the tilted view, the previous bundle
  recognized none. The new bundle proposed 25 events and matched 18 of 21
  manually marked entries within one second.
- On a controlled cut between two real windows of the tilted view, the second
  window was shifted down by 64 pixels. One global alignment matched 7 of the
  10 marked entries. Recalibration split the recording within 0.4 seconds of
  the cut and matched all 10.
- The water-level recording included people passing close to the camera. The
  foreground test removed two confirmed false candidates and retained all
  11 confirmed dives inspected in its candidate list. A separate recording
  that mostly showed the ceiling stayed unsupported.

### SNMT portrait recordings, December 5

The original bundle rejected all twelve sampled windows from the two
recordings. The portrait views differ in horizontal aim and show different
parts of the pool. Each now uses its own landmark reference and crossing
lines. The visual scorer and obstruction check use the existing scan path.

The replay used six 26-second windows from each recording. The new bundle
recognized all twelve. On eleven annotated windows, the proposals matched
15 of 16 visible entries in the wider view and 12 of 16 in the view aimed
at the boards, allowing one second per match and pairing entries one to
one. The wider view had two unmatched proposals. The boards view had
closely spaced entries from separate boards that the detector still missed.
The twelfth window was checked for camera recognition only.

Four 45-second controls from the previously supported tilted SNMT view
produced identical camera spans, timestamps and scores with both bundles.
Reference descriptors are built from frames near 1,420 s in the wider view
and 850 s in the boards view. Keep the updated reference archive private and
pair it with the unchanged crossing-model archive.

### Raised view behind the railing, December 6

The previous bundle rejected the 30-minute recording. The new reference
comes from the steady view at 540 seconds. The survey recognizes the view
from 10.31 seconds to the end of the recording. The first 120 seconds
include a confirmed dive proposal near 110 seconds. People close to the
camera still generate false proposals in the opening footage. The updated
bundle retains all previous reference descriptors and the crossing model.

## Replay against triage decisions

The private corpus contains 427 accepted and 177 rejected windows across six
recordings. Full scans on three recordings matched 73 of 75 accepted windows
both before and after the change. Two legacy windows were already unmatched.
One of these recordings was also replayed directly from the original iPhone
video. All 31 accepted windows and both rejected matches were retained.

On the other three recordings, the experiment replayed the obstruction check
around every historical detector timestamp directly from the originals. The
selected rule flagged zero of 352 accepted windows and one of 172 rejected
windows. Reducing the foreground coverage requirement from 50% to 35% would
have flagged six rejected windows and one accepted window. The production
rule keeps the 50% threshold. This point replay isolates obstruction filtering.
It does not measure changes in full-session event proposals.

## Replay

Keep originals, detector bundles and triage exports in private storage. Run
the old revision with its own bundle and the new revision with the matching
updated bundle. For an ablation of segment calibration, run the new revision
with `--global-camera` and the same bundle.

```sh
cd mac-agent
python3 -m src.dive_detector /private/video.mov --assets /private/bundle \
  --occlusion-report /private/variant/diagnostics/20.json \
  > /private/variant/20.json
```

Record an exit code of 2 as `{"status":"unsupported"}` in the output file.
Store the triage export as JSON keyed by recording ID, with each recording's
`duration`, `etag`, and `labels`. Each label contains `triage_status`,
`start_s`, and `end_s`. Add the detector timestamp as `t_s` when available,
along with any `trimmed_start_s`, `trimmed_end_s`, and `source_etag`.
Use one label per triage window, including windows accepted through a diver
assignment. The scorer excludes labels with a mismatched source ETag.

```sh
python3 experiments/core_detection/benchmark_session_calibration.py \
  /private/labels.json /private/baseline /private/variant

python3 experiments/core_detection/benchmark_session_calibration.py \
  /private/labels.json /private/baseline /private/variant --ablation foreground
```

The scorer pairs timestamps one-to-one within one second by default. For
legacy clips without a detector timestamp, it checks whether the proposed
clip contains the midpoint of the reviewed window. It reports lost and
recovered accepted labels, matches to explicitly rejected proposals, and
proposals without a matching review decision. The triage data gives coverage
of reviewed decisions. Exhaustive precision and recall require complete
annotation of the recording.
