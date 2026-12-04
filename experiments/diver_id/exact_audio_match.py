"""Find exports of the same captured audio in already-labelled reference clips."""
import argparse
import base64
import csv
import json

import numpy as np
from scipy.signal import butter, correlate, correlation_lags, sosfiltfilt


def prepare(encoded, rate):
    wave = np.frombuffer(base64.b64decode(encoded), dtype="<i2").astype(float)
    if len(wave) < 3 * rate:
        return None
    filt = butter(4, [90, 1500], fs=rate, btype="bandpass", output="sos")
    return sosfiltfilt(filt, wave)


def fingerprint_similarity(a, b, min_overlap, anchor=None, sample_rate=4000):
    """Maximum waveform correlation over consistent offsets, with an overlap floor."""
    corr = correlate(a, b, mode="full", method="fft")
    lags = correlation_lags(len(a), len(b), mode="full")
    a_start = np.maximum(0, lags)
    b_start = np.maximum(0, -lags)
    length = np.minimum(len(a) - a_start, len(b) - b_start)
    ae = np.r_[0, np.cumsum(a * a)]
    be = np.r_[0, np.cumsum(b * b)]
    anorm = ae[a_start + length] - ae[a_start]
    bnorm = be[b_start + length] - be[b_start]
    keep = (length >= min_overlap) & (anorm > 1e4) & (bnorm > 1e4)
    if anchor is not None:
        in_reference = anchor * sample_rate - lags
        keep &= (in_reference >= .15 * sample_rate) & (in_reference <= len(b) - .15 * sample_rate)
    if not keep.any():
        return 0.0, 0.0, 0.0
    kept = np.flatnonzero(keep)
    scores = corr[keep] / np.sqrt(anorm[keep] * bnorm[keep])
    winning = int(kept[scores.argmax()])
    return float(scores.max()), float(lags[winning] / sample_rate), float(length[winning] / sample_rate)


def evaluate(labels_file, audio_file, video):
    with open(labels_file, newline="") as stream:
        candidates = {int(row["id"]): row for row in csv.DictReader(stream) if row["video"] == video}
        labels = {clip: row["is_self"] == "t" for clip, row in candidates.items()}
    rate = 4000
    waves = {"reference": {}, "candidate": {}}
    with open(audio_file) as stream:
        for line in stream:
            kind, clip, encoded = json.loads(line)
            if (wave := prepare(encoded, rate)) is not None:
                waves[kind][clip] = wave
    refs, targets = waves["reference"], waves["candidate"]
    print(f"{len(refs)} audible reference clips, {len(targets)} audible candidates")
    print(f"Reference labels: {sum(labels.values())}/{len(labels)} clips belong to the target")
    for require_anchor in (False, True):
        for clip, row in candidates.items():
            row["local_hit"] = float(row["hit"]) - float(row["cut_start"] or row["t"]) if row["hit"] else None
        pair_scores = {
            (q, r): fingerprint_similarity(wave, ref, 3 * rate,
                                           candidates[q]["local_hit"] if require_anchor else None)
            for q, wave in targets.items() if q in labels for r, ref in refs.items()
        }
        ranked = {clip: max(pair_scores[clip, ref][0] for ref in refs)
                  for clip in targets if refs and clip in labels}
        print(f"Require the detected dive inside the aligned reference: {require_anchor}")
        for threshold in (.4, .65, .85):
            accepted = [c for c, score in ranked.items() if score >= threshold]
            correct = sum(labels[c] for c in accepted)
            print(f"threshold {threshold:.2f}: {correct}/{len(accepted)} correct proposals, "
                  f"{correct}/{sum(labels.values())} target clips recovered")
        for label in (True, False):
            best = max((score for c, score in ranked.items() if labels[c] == label), default=0.0)
            print(f"Best correlation for target={label}: {best:.3f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("labels")
    parser.add_argument("audio")
    parser.add_argument("--video", required=True)
    args = parser.parse_args()
    evaluate(args.labels, args.audio, args.video)
