"""Export the two diver-identity models the Mac worker runs with onnxruntime.

* ``person.onnx``: YOLO11s (COCO), static input (1, 3, 640, 640), raw head
  output (1, 84, 8400); the worker keeps the person class and runs its own
  NMS. Static shapes let Core ML run the whole graph (about 10x the CPU).
* ``clip_reid.onnx``: CLIP-ReID ViT-B/16 (Market-1501, MIT). Input: RGB crops
  resized to 128x256, scaled to [-1, 1], shape (B, 3, 256, 128). Output: the
  1280-d BNNeck feature (768 + 512 halves, each normalised, then the whole),
  as in ``takeoff_embed.CLIPReIDEmbedder``. The flip average is done by the
  worker, which embeds both views in one batch.

Torch and ultralytics are needed here only. With ``--check DIR`` the exported
files are compared with the torch models on real crops under DIR
(``<clip>/<k>.jpg``); only aggregate numbers are printed.

    python export_identity_onnx.py --output ~/.diveanalyzer/diver-identity [--check CROPS]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
MODELS = Path.home() / ".cache" / "diver-id-models"


def export_person(weights: Path, output: Path) -> Path:
    from ultralytics import YOLO

    with tempfile.TemporaryDirectory() as tmp:
        staged = Path(tmp) / "yolo11s.pt"
        shutil.copy(weights, staged)
        exported = YOLO(str(staged)).export(format="onnx", imgsz=640, opset=17, simplify=False, dynamic=False,
                                            batch=1, verbose=False)
        target = output / "person.onnx"
        shutil.move(exported, target)
    return target


class _ClipReID:
    """Torch module returning the per-view 1280-d vector (no flip)."""

    @staticmethod
    def build(weights_dir: Path):
        import torch
        import torch.nn.functional as F
        from torch import nn

        sys.path.insert(0, str(HERE))
        import takeoff_embed as te

        base = te.CLIPReIDEmbedder(weights_dir, device="cpu")

        class Model(nn.Module):
            def __init__(self):
                super().__init__()
                self.visual = base.visual
                self.bottleneck = base.bottleneck
                self.bottleneck_proj = base.bottleneck_proj

            def forward(self, x: torch.Tensor) -> torch.Tensor:
                feat, proj = self.visual(x)
                bn_f = F.normalize(self.bottleneck(feat), dim=-1)
                bn_p = F.normalize(self.bottleneck_proj(proj), dim=-1)
                return F.normalize(torch.cat([bn_f, bn_p], dim=-1), dim=-1)

        return Model().eval(), base


def export_clip_reid(weights_dir: Path, output: Path) -> Path:
    import torch

    model, _ = _ClipReID.build(weights_dir)
    target = output / "clip_reid.onnx"
    sample = torch.zeros(2, 3, 256, 128)
    with torch.inference_mode():
        torch.onnx.export(model, (sample,), str(target), input_names=["images"], output_names=["vectors"],
                          dynamic_axes={"images": {0: "batch"}, "vectors": {0: "batch"}}, opset_version=17,
                          dynamo=False)
    return target


def _crops(root: Path, limit: int, seed: int = 0) -> list[np.ndarray]:
    import cv2

    paths = sorted(p for d in root.iterdir() if d.name.isdecimal() for p in d.glob("*.jpg"))
    rng = np.random.default_rng(seed)
    pick = rng.choice(len(paths), size=min(limit, len(paths)), replace=False)
    return [cv2.imread(str(paths[i]), cv2.IMREAD_COLOR) for i in sorted(pick)]


def check(output: Path, crops_dir: Path, weights: Path, weights_dir: Path, limit: int) -> dict:
    """Compare ONNX and torch on real crops (embedder) and on zoomed squares (detector)."""
    import cv2
    import torch

    sys.path.insert(0, str(HERE.parents[1] / "mac-agent"))
    from src.diver_identity import ClipReID, PersonDetector

    images = _crops(crops_dir, limit)
    rgb = [cv2.cvtColor(im, cv2.COLOR_BGR2RGB) for im in images]
    _, base = _ClipReID.build(weights_dir)
    reference = base.encode_batch(rgb, tta=True)  # torch fp32, CPU, flip average
    report = {"crops": len(images)}
    # Core ML cannot run this ViT (it aborts the process), so the worker embeds on the CPU.
    for name, coreml in (("cpu", False),):
        embedder = ClipReID(output / "clip_reid.onnx", coreml=coreml)
        cos = np.sum(reference * embedder.embed(images), axis=1)
        report[f"embed_{name}"] = {"ran_on_coreml": embedder.runner.coreml, "cos_min": round(float(cos.min()), 6),
                                   "cos_mean": round(float(cos.mean()), 6)}

    from ultralytics import YOLO

    yolo = YOLO(str(weights))
    # Squares around the crops, as the extractor sees them (zoomed take-off area).
    squares = []
    for im in images[: min(len(images), 64)]:
        h, w = im.shape[:2]
        side = max(h, w) * 3
        canvas = np.full((side, side, 3), 90, np.uint8)
        canvas[side // 3: side // 3 + h, side // 3: side // 3 + w] = im
        squares.append(canvas)
    refs = []
    for square in squares:
        ref = yolo.predict(square, imgsz=640, conf=.15, iou=.6, classes=[0], device="cpu", verbose=False)[0]
        refs.append(np.c_[ref.boxes.xyxy.numpy(), ref.boxes.conf.numpy()])
    for name, coreml in (("cpu", False), ("coreml", True)):
        detector = PersonDetector(output / "person.onnx", coreml=coreml)
        matched, missing, extra, dconf, dbox = 0, 0, 0, [], []
        for square, ref in zip(squares, refs, strict=True):
            got = detector([square])[0]
            used = set()
            for box in ref:
                ious = [_iou(box, g) if j not in used else 0 for j, g in enumerate(got)]
                j = int(np.argmax(ious)) if ious else -1
                if j >= 0 and ious[j] > .9:
                    used.add(j)
                    matched += 1
                    dconf.append(abs(float(box[4] - got[j][4])))
                    dbox.append(float(np.abs(box[:4] - got[j][:4]).max()))
                else:
                    missing += 1
            extra += len(got) - len(used)
        report[f"detect_{name}"] = dict(ran_on_coreml=detector.runner.coreml, matched=matched, missing=missing,
                                        extra=extra, conf_maxdiff=round(max(dconf, default=0.0), 4),
                                        box_maxdiff_px=round(max(dbox, default=0.0), 2))
    torch.set_num_threads(1)
    return report


def _iou(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return float(w * h / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - w * h))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--yolo", type=Path, default=MODELS / "yolo11s.pt")
    parser.add_argument("--clip-reid", type=Path, default=MODELS / "clip_reid", help="directory with person_vit_clip_reid.pth")
    parser.add_argument("--check", type=Path, help="crops directory to compare ONNX with torch on")
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--skip-export", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    os.umask(0o022)
    if not args.skip_export:
        export_person(args.yolo, args.output)
        export_clip_reid(args.clip_reid, args.output)
    sizes = {p.name: p.stat().st_size for p in sorted(args.output.glob("*.onnx"))}
    report = {"files": sizes}
    if args.check:
        report["check"] = check(args.output, args.check, args.yolo, args.clip_reid, args.limit)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
