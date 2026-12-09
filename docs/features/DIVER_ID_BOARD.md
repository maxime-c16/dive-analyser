# DiverID board

`/triage/board` shows the unnamed clips of a session one at a time, as a
picture of the diver at take-off, in recording order. Below the picture, one
large button per diver: a tap names the clip and brings the next picture.
"Back" returns to the previous clip to fix its name, "Skip" sets the clip
aside exactly like the classic queue (saved, out of the pile, offered again
at the end of the session), "Not a dive" rejects it. "Several divers" names a
synchro pair or several separate dives in one clip, with the classic queue's
rules. A wide picture, where nobody can be recognised, plays the clip at once.

The pile is the session's unnamed clips that are not set aside, the same
clips as the classic "to assign" queue for that session. Nothing leaves it
without a saved action. Recordings not attached to a session are not on the
board; they stay in the classic queue.

Two earlier layouts were dropped after real use: a grid of cards with
select-then-apply (guessed names read as saved ones), then a grid with
tap-to-name (too much on screen at once). One picture, one decision.

## Why a board and not automatic naming

Measured on 2,278 skips, 705 assignments and 427 published details: naming one
clip costs 4.5 to 6.4 s because each clip is played. Recognising a person on a
sharp full-resolution picture takes well under a second.

Automatic identity was measured on two labelled sessions and is not reliable
enough to write a name without a human:

| Signal | Top-1 inside a session |
|---|---|
| Swimsuit and skin colours by body band | 42–60 % |
| Generic image embeddings (DINOv2), body or head | 60–69 % |
| Rotation order, rest of the session already named | 81 % |
| Rotation order, few names known | 28–52 % |
| Three nearest named cards agree | 77–87 % right, on 3–30 % of clips |

Same club swimsuits, bystanders in frame and divers who skip a turn explain
the ceiling. The board therefore keeps the human decision and makes it cheap.
The only automatic help is a dashed outline on a diver's button when the
three nearest named cards of the same session agree; the reviewer still taps.

## Card

`mac-agent/src/diver_card.py`. Person boxes (YOLO11s, `person.onnx`) at
10 fps from 2.4 s before to 2.2 s after the detection. The diver is the one
who falls: the clearest downward chain of boxes is the flight, and a short
walk back along it reaches the take-off, where the diver is upright and alone
at the board tip. People still standing in place after the take-off are
discarded. About two clips in three get a `diver` card, with the right person
on about 93 % of them. The others get a `wide` frame, or `none` when the
window cannot be decoded.

The window is wide on purpose: some cameras trigger the detector at the
hurdle, others at the entry.

## Flow

1. Backend hands out jobs (`POST /api/v1/media/clip-cards/jobs`): root,
   non-rejected candidates with a detection time and no card for their current
   window, newest recording first.
2. The Mac worker cuts the card after cuts, detection and previews (lowest
   priority, one per poll) and posts it (`POST /media/clip-cards/{id}`).
   It idles without `~/.diveanalyzer/personal-clip/person.onnx`.
3. The card JPEG lives in the media cache (`session-clip-cards/`), its
   descriptor in `session_clip_diver_cards`. Both are disposable and swept with
   the previews.
4. `GET /clip-triage/board/sessions`, `GET /clip-triage/board`,
   `POST /clip-triage/board/apply` (`assign`, `skip`, `reject`, `reset`, at
   most 60 clips). The board returns named clips too, with `diver_ids`; a
   clip set aside in the classic queue is simply unnamed here. Every clip
   goes through `update_candidate`, so rights and extraction behave exactly
   as in single-clip review.

## Deployment

1. Apply `backend/migrations/add_session_clip_diver_cards.sql` (additive).
2. Deploy backend and frontend. The board works at once with numbered blank
   cards and playback.
3. `ci/ship.sh mac`. Cards then fill in, about 15 s per clip.

Rollback: redeploy the previous images. The table and the card files can stay.
