"""Export the calibrated binary palette model as data readable by the Mac worker."""

import argparse
from pathlib import Path

from build_personal_snapshot import make_vectors, read_features, read_rows, write_snapshot
from self_evaluate import evaluate_questions, fit_model, threshold_from_other_sessions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", required=True, type=Path)
    parser.add_argument("--history-features", required=True, nargs=2, type=Path)
    parser.add_argument("--owner-user-id", required=True, type=int)
    parser.add_argument("--diver-id", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    history = read_rows(args.history)
    vectors = make_vectors(history, read_features(*args.history_features))
    labels = {clip: int(int(row["diver"]) == args.diver_id) for clip, row in history.items()}
    if len({history[c]["session"] for c in vectors}) < 3:
        parser.error("Need tracked examples from at least three historical sessions")
    predictions, _ = evaluate_questions(history, labels, vectors, earlier_only=False)
    threshold = threshold_from_other_sessions(labels, predictions)
    if threshold > 1:
        parser.error("The historical predictions did not establish the pilot cutoff")
    model = fit_model(labels, vectors, history)
    if model is None:
        parser.error("Need at least one tracked example in each class")
    imputer, scaler, classifier = (model.named_steps[name] for name in (
        "simpleimputer", "standardscaler", "logisticregression",
    ))
    write_snapshot(args.output, {
        "version": 1,
        "owner_user_id": args.owner_user_id,
        "diver_id": args.diver_id,
        "fill": imputer.statistics_.tolist(),
        "center": scaler.mean_.tolist(),
        "scale": scaler.scale_.tolist(),
        "weights": classifier.coef_[0].tolist(),
        "intercept": float(classifier.intercept_[0]),
        "threshold": threshold,
    })
    print(f"Profile exported from {len(vectors)} historical tracks with cutoff {threshold:.3f}")


if __name__ == "__main__":
    main()
