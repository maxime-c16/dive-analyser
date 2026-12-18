"""Pretrained visual embedders for pre-takeoff diver crops.

CLI:
    python experiments/diver_id/takeoff_embed.py \\
        --crops DIR --model NAME --output OUT.npz [--device mps|cpu] [--batch N]

Input contract:
    DIR/<clip_id>/<k>.jpg   Native-resolution person crops of one subject in
                            time order (typically 25-90 px wide, 70-260 px tall).
    DIR/index.jsonl         Optional metadata file (e.g. detection confidences).

Output contract:
    NPZ archive with keys:
        ids : int64   (N,)    clip id per crop row
        k   : int64   (N,)    crop index per row
        x   : float32 (N, d)  L2-normalised embedding vectors
        q   : float32 (N,)    crop quality proxy in [0, 1]

Local weights (never vendored in repo; default dir ~/.cache/diver-id-models):
    All models load strictly from local files — no network access at runtime.

    1. OSNet-AIN x1.0 MSMT17 (MIT — kaiyangzhou/osnet):
       curl -fL -o ~/.cache/diver-id-models/osnet/osnet_ain_x1_0_msmt17.pth \\
         https://huggingface.co/kaiyangzhou/osnet/resolve/main/osnet_ain_x1_0_msmt17_256x128_amsgrad_ep50_lr0.0015_coslr_b64_fb10_softmax_labsmth_flip_jitter.pth

    2. OSNet x1.0 MSMT17 combineall (MIT — kaiyangzhou/osnet):
       curl -fL -o ~/.cache/diver-id-models/osnet/osnet_x1_0_msmt17_combineall.pth \\
         https://huggingface.co/kaiyangzhou/osnet/resolve/main/osnet_x1_0_msmt17_combineall_256x128_amsgrad_ep150_stp60_lr0.0015_b64_fb10_softmax_labelsmooth_flip_jitter.pth

    3. SigLIP 2 NaFlex Person Re-ID 512d (Apache-2.0 — apatc/person_reid_siglip2_naflex_512d):
       curl -fL -o ~/.cache/diver-id-models/siglip2_reid/person_reid_siglip2_naflex_512d.pth \\
         https://huggingface.co/apatc/person_reid_siglip2_naflex_512d/resolve/main/person_reid_siglip2_naflex_512d.pth

    4. PersonViT MSMT17 ViT-S (Apache-2.0 — maennyn/personvit-reid-msmt17-vit-s,
       upstream hustvl/PersonViT arXiv:2408.05398):
       huggingface-cli download maennyn/personvit-reid-msmt17-vit-s \\
         --local-dir ~/.cache/diver-id-models/personvit_msmt17

    5. CLIP-ReID ViT-B/16 Market-1501 (MIT — occurra/person_vit_clip_reid,
       upstream Syliz517/CLIP-ReID):
       curl -fL -o ~/.cache/diver-id-models/clip_reid/person_vit_clip_reid.pth \\
         https://huggingface.co/occurra/person_vit_clip_reid/resolve/main/person_vit_clip_reid.pth

    6. SigLIP 2 Person Description Re-ID (Apache-2.0 — MarketaJu/siglip2-person-description-reid):
       huggingface-cli download MarketaJu/siglip2-person-description-reid \\
         --local-dir ~/.cache/diver-id-models/siglip2_desc_reid

    7. DINOv2 ViT-S/14, ViT-B/14, ViT-B/14-reg4, ViT-L/14-reg4 (Apache-2.0 — Meta):
       Hub source: ~/.cache/torch/hub/facebookresearch_dinov2_main
       curl -fL -o ~/.cache/diver-id-models/dinov2/dinov2_vitb14_reg4_pretrain.pth \\
         https://dl.fbaipublicfiles.com/dinov2/dinov2_vitb14/dinov2_vitb14_reg4_pretrain.pth
       curl -fL -o ~/.cache/diver-id-models/dinov2/dinov2_vitl14_reg4_pretrain.pth \\
         https://dl.fbaipublicfiles.com/dinov2/dinov2_vitl14/dinov2_vitl14_reg4_pretrain.pth

    8. YOLO11s-seg & YOLO11s-pose (AGPL-3.0 — Ultralytics assets v8.3.0):
       curl -fL -o ~/.cache/diver-id-models/ultralytics/yolo11s-seg.pt \\
         https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11s-seg.pt
       curl -fL -o ~/.cache/diver-id-models/ultralytics/yolo11s-pose.pt \\
         https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11s-pose.pt

    9. SigLIP 2 Base patch16 256 vision tower (Apache-2.0 — Google / timm):
       curl -fL -o ~/.cache/diver-id-models/siglip2_base/model.safetensors \\
         https://huggingface.co/timm/vit_base_patch16_siglip_256.v2_webli/resolve/main/model.safetensors

   10. EVA-02 Base patch14 448 MIM+IN22k (MIT — BAAI / timm):
       curl -fL -o ~/.cache/diver-id-models/eva02_base/model.safetensors \\
         https://huggingface.co/timm/eva02_base_patch14_448.mim_in22k_ft_in22k_in1k/resolve/main/model.safetensors

   11. Optional SigLIP 2 Base patch16 NaFlex full HF repo (Apache-2.0 — Google):
       huggingface-cli download google/siglip2-base-patch16-naflex \\
         --local-dir ~/.cache/diver-id-models/siglip2_base_naflex
"""
from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import tempfile
import time
import warnings
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
import torch
from torch import nn
import torch.nn.functional as F

IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
CLIP_MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
CLIP_STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)


# ---------------------------------------------------------------------------
# Pure-PyTorch OSNet / OSNet-AIN (matches kaiyangzhou/deep-person-reid MIT)
# ---------------------------------------------------------------------------


class _ConvLayer(nn.Module):
    def __init__(self, in_c: int, out_c: int, k: int, stride: int = 1, padding: int = 0, use_in: bool = False):
        super().__init__()
        self.conv = nn.Conv2d(in_c, out_c, k, stride=stride, padding=padding, bias=False)
        self.bn = nn.InstanceNorm2d(out_c, affine=True) if use_in else nn.BatchNorm2d(out_c)
        self.relu = nn.ReLU(inplace=True)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.relu(self.bn(self.conv(x)))


class _Conv1x1(nn.Module):
    def __init__(self, in_c: int, out_c: int):
        super().__init__()
        self.conv = nn.Conv2d(in_c, out_c, 1, stride=1, padding=0, bias=False)
        self.bn = nn.BatchNorm2d(out_c)
        self.relu = nn.ReLU(inplace=True)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.relu(self.bn(self.conv(x)))


class _Conv1x1Linear(nn.Module):
    def __init__(self, in_c: int, out_c: int, bn: bool = True):
        super().__init__()
        self.conv = nn.Conv2d(in_c, out_c, 1, stride=1, padding=0, bias=False)
        self.bn = nn.BatchNorm2d(out_c) if bn else None

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.conv(x)
        if self.bn is not None:
            x = self.bn(x)
        return x


class _LightConv3x3(nn.Module):
    def __init__(self, in_c: int, out_c: int):
        super().__init__()
        self.conv1 = nn.Conv2d(in_c, out_c, 1, stride=1, padding=0, bias=False)
        self.conv2 = nn.Conv2d(out_c, out_c, 3, stride=1, padding=1, bias=False, groups=out_c)
        self.bn = nn.BatchNorm2d(out_c)
        self.relu = nn.ReLU(inplace=True)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.relu(self.bn(self.conv2(self.conv1(x))))


class _LightConvStream(nn.Module):
    def __init__(self, in_c: int, out_c: int, depth: int):
        super().__init__()
        layers = [_LightConv3x3(in_c, out_c)]
        for _ in range(depth - 1):
            layers.append(_LightConv3x3(out_c, out_c))
        self.layers = nn.Sequential(*layers)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.layers(x)


class _ChannelGate(nn.Module):
    def __init__(self, in_c: int, reduction: int = 16):
        super().__init__()
        self.global_avgpool = nn.AdaptiveAvgPool2d(1)
        self.fc1 = nn.Conv2d(in_c, in_c // reduction, 1, stride=1, padding=0, bias=True)
        self.relu = nn.ReLU(inplace=True)
        self.fc2 = nn.Conv2d(in_c // reduction, in_c, 1, stride=1, padding=0, bias=True)
        self.gate_activation = nn.Sigmoid()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        w = self.gate_activation(self.fc2(self.relu(self.fc1(self.global_avgpool(x)))))
        return x * w


class _OSBlock(nn.Module):
    def __init__(self, in_c: int, out_c: int, use_in: bool = False):
        super().__init__()
        mid_c = out_c // 4
        self.conv1 = _Conv1x1(in_c, mid_c)
        self.conv2 = nn.ModuleList([_LightConvStream(mid_c, mid_c, d) for d in (1, 2, 3, 4)])
        self.gate = _ChannelGate(mid_c)
        self.conv3 = _Conv1x1Linear(mid_c, out_c, bn=not use_in)
        self.downsample = _Conv1x1Linear(in_c, out_c, bn=True) if in_c != out_c else None
        self.IN = nn.InstanceNorm2d(out_c, affine=True) if use_in else None

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        identity = x
        x1 = self.conv1(x)
        x2 = sum(self.gate(branch(x1)) for branch in self.conv2)
        x3 = self.conv3(x2)
        if self.IN is not None:
            x3 = self.IN(x3)
        if self.downsample is not None:
            identity = self.downsample(identity)
        return F.relu(x3 + identity)


class _OSNet(nn.Module):
    def __init__(self, ain: bool = False):
        super().__init__()
        ch = [64, 256, 384, 512]
        self.conv1 = _ConvLayer(3, ch[0], 7, stride=2, padding=3, use_in=ain)
        self.maxpool = nn.MaxPool2d(3, stride=2, padding=1)
        if ain:
            c2 = (_OSBlock(ch[0], ch[1], use_in=True), _OSBlock(ch[1], ch[1], use_in=True))
            c3 = (_OSBlock(ch[1], ch[2], use_in=False), _OSBlock(ch[2], ch[2], use_in=True))
            c4 = (_OSBlock(ch[2], ch[3], use_in=True), _OSBlock(ch[3], ch[3], use_in=False))
        else:
            c2 = (_OSBlock(ch[0], ch[1]), _OSBlock(ch[1], ch[1]))
            c3 = (_OSBlock(ch[1], ch[2]), _OSBlock(ch[2], ch[2]))
            c4 = (_OSBlock(ch[2], ch[3]), _OSBlock(ch[3], ch[3]))
        self.conv2 = nn.Sequential(*c2, nn.Sequential(_Conv1x1(ch[1], ch[1]), nn.AvgPool2d(2, stride=2, padding=0)))
        self.conv3 = nn.Sequential(*c3, nn.Sequential(_Conv1x1(ch[2], ch[2]), nn.AvgPool2d(2, stride=2, padding=0)))
        self.conv4 = nn.Sequential(*c4)
        self.conv5 = _Conv1x1(ch[3], ch[3])
        self.global_avgpool = nn.AdaptiveAvgPool2d(1)
        self.fc = nn.Sequential(nn.Linear(ch[3], 512), nn.BatchNorm1d(512), nn.ReLU(inplace=True))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.maxpool(self.conv1(x))
        x = self.conv2(x)
        x = self.conv3(x)
        x = self.conv4(x)
        x = self.conv5(x)
        v = self.global_avgpool(x).flatten(1)
        return self.fc(v)


def _remap_osnet_state_dict(raw: dict[str, torch.Tensor]) -> dict[str, torch.Tensor]:
    """Normalize torchreid OSNet / OSNet-AIN checkpoint keys to _OSNet."""
    out: dict[str, torch.Tensor] = {}
    branch_map = {"conv2a": "conv2.0.layers.0", "conv2b": "conv2.1.layers", "conv2c": "conv2.2.layers", "conv2d": "conv2.3.layers"}
    for k, v in raw.items():
        k = k.removeprefix("module.")
        if k.startswith("classifier."):
            continue
        if k.startswith("pool2."):
            k = "conv2.2." + k.removeprefix("pool2.")
        elif k.startswith("pool3."):
            k = "conv3.2." + k.removeprefix("pool3.")
        for old, new in branch_map.items():
            if f".{old}." in k:
                k = k.replace(f".{old}.", f".{new}.")
                break
        out[k] = v
    return out


# ---------------------------------------------------------------------------
# Crop discovery & quality proxy
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CropItem:
    clip_id: int
    k: int
    path: Path
    det_conf: float | None = None


def _load_index_confs(crops_dir: Path) -> dict[tuple[int, int], float]:
    index_path = crops_dir / "index.jsonl"
    if not index_path.is_file():
        return {}
    confs: dict[tuple[int, int], float] = {}
    try:
        with index_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                cid = rec.get("clip_id", rec.get("id"))
                if cid is None:
                    continue
                cid = int(cid)
                # Support either one row per crop or one row per clip with a crops list.
                if "crops" in rec and isinstance(rec["crops"], list):
                    for idx, item in enumerate(rec["crops"]):
                        if isinstance(item, dict):
                            k = int(item.get("k", idx))
                            c = item.get("conf", item.get("score"))
                            if c is not None:
                                confs[(cid, k)] = float(c)
                elif "k" in rec or "index" in rec:
                    k = int(rec.get("k", rec.get("index")))
                    c = rec.get("conf", rec.get("score"))
                    if c is not None:
                        confs[(cid, k)] = float(c)
    except Exception:
        return {}
    return confs


def discover_crops(crops_dir: Path) -> list[CropItem]:
    confs = _load_index_confs(crops_dir)
    items: list[CropItem] = []
    clip_dirs = sorted(
        (p for p in crops_dir.iterdir() if p.is_dir() and p.name.isdecimal()),
        key=lambda p: int(p.name),
    )
    for cdir in clip_dirs:
        cid = int(cdir.name)
        jpgs = sorted(
            (p for p in cdir.glob("*.jpg") if p.stem.isdecimal()),
            key=lambda p: int(p.stem),
        )
        for p in jpgs:
            k = int(p.stem)
            items.append(CropItem(clip_id=cid, k=k, path=p, det_conf=confs.get((cid, k))))
    return items


def compute_quality(rgb: np.ndarray, det_conf: float | None = None) -> float:
    """Estimate crop quality in [0, 1] from native size, central sharpness, and framing."""
    h, w = rgb.shape[:2]
    if h < 8 or w < 8:
        return 0.0
    size_s = 0.5 * min(1.0, min(w, h) / 64.0) + 0.5 * min(1.0, math.sqrt(w * h) / 140.0)
    y0, y1 = int(h * 0.15), max(int(h * 0.85), int(h * 0.15) + 4)
    x0, x1 = int(w * 0.20), max(int(w * 0.80), int(w * 0.20) + 4)
    gray = cv2.cvtColor(rgb[y0:y1, x0:x1], cv2.COLOR_RGB2GRAY)
    lap_var = float(cv2.Laplacian(gray, cv2.CV_32F).var())
    sharp_s = 1.0 - math.exp(-lap_var / 250.0)
    aspect = h / max(w, 1.0)
    if 1.35 <= aspect <= 4.5:
        aspect_s = 1.0
    else:
        dist = min(abs(aspect - 1.35), abs(aspect - 4.5))
        aspect_s = max(0.35, 1.0 - 0.25 * dist)
    q = 0.45 * size_s + 0.40 * sharp_s + 0.15 * aspect_s
    if det_conf is not None:
        q *= 0.70 + 0.30 * float(np.clip(det_conf, 0.0, 1.0))
    return float(np.clip(q, 0.0, 1.0))


# ---------------------------------------------------------------------------
# Image preprocessing & TTA helpers
# ---------------------------------------------------------------------------


def _resize_rgb(rgb: np.ndarray, width: int, height: int) -> np.ndarray:
    h, w = rgb.shape[:2]
    interp = cv2.INTER_LANCZOS4 if (w < width or h < height) else cv2.INTER_AREA
    return cv2.resize(rgb, (width, height), interpolation=interp)


def _center_crop_frac(rgb: np.ndarray, frac: float = 0.90) -> np.ndarray:
    h, w = rgb.shape[:2]
    dy = int(round(h * (1.0 - frac) * 0.5))
    dx = int(round(w * (1.0 - frac) * 0.5))
    if h - 2 * dy < 8 or w - 2 * dx < 8:
        return rgb
    return rgb[dy : h - dy, dx : w - dx]


def _to_tensor_batch(
    imgs: list[np.ndarray],
    width: int,
    height: int,
    mean: np.ndarray = IMAGENET_MEAN,
    std: np.ndarray = IMAGENET_STD,
) -> torch.Tensor:
    arr = np.stack([_resize_rgb(im, width, height) for im in imgs], axis=0).astype(np.float32) / 255.0
    arr = (arr - mean[None, None, None, :]) / std[None, None, None, :]
    return torch.from_numpy(arr).permute(0, 3, 1, 2).contiguous()


def _l2_normalize_np(x: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(x, axis=1, keepdims=True)
    return (x / np.maximum(norms, 1e-8)).astype(np.float32)


def _mps_autocast(device: str):
    if device == "mps":
        return torch.autocast(device_type="mps", dtype=torch.float16)
    return contextlib.nullcontext()


def _naflex_guard_pil(rgb: np.ndarray) -> Image.Image:
    """Apply SigLIP 2 NaFlex guards: min side 32 px, max aspect ratio 5:1."""
    h, w = rgb.shape[:2]
    if h / max(w, 1) > 5.0:
        new_w = max(1, int(math.ceil(h / 5.0)))
        pad = new_w - w
        rgb = cv2.copyMakeBorder(rgb, 0, 0, pad // 2, pad - pad // 2, cv2.BORDER_REPLICATE)
        h, w = rgb.shape[:2]
    elif w / max(h, 1) > 5.0:
        new_h = max(1, int(math.ceil(w / 5.0)))
        pad = new_h - h
        rgb = cv2.copyMakeBorder(rgb, pad // 2, pad - pad // 2, 0, 0, cv2.BORDER_REPLICATE)
        h, w = rgb.shape[:2]
    if min(h, w) < 32:
        scale = 32.0 / min(h, w)
        rgb = cv2.resize(
            rgb,
            (max(32, int(round(w * scale))), max(32, int(round(h * scale)))),
            interpolation=cv2.INTER_LANCZOS4,
        )
    return Image.fromarray(rgb)


# ---------------------------------------------------------------------------
# YOLO11 foreground segmentation & pose part helpers
# ---------------------------------------------------------------------------


def _extract_person_masks_and_parts(
    imgs: list[np.ndarray],
    seg_model,
    pose_model,
    device: str,
) -> tuple[list[np.ndarray], list[dict[str, float]]]:
    """Run YOLO11-seg + YOLO11-pose on a batch of RGB crops.

    Returns:
        masks: list of HxW float32 foreground masks in [0, 1] (one per crop).
        parts: list of dicts with normalized y-splits (y_head, y_hip) and pose geometry.
    """
    bgrs = [cv2.cvtColor(im, cv2.COLOR_RGB2BGR) for im in imgs]
    seg_res = seg_model.predict(bgrs, imgsz=256, classes=[0], conf=0.15, device=device, verbose=False)
    pose_res = pose_model.predict(bgrs, imgsz=256, conf=0.15, device=device, verbose=False)

    masks: list[np.ndarray] = []
    parts: list[dict[str, float]] = []

    for im, sr, pr in zip(imgs, seg_res, pose_res):
        h, w = im.shape[:2]
        # Choose the person instance closest to crop center with good area.
        best_mask = None
        if sr.masks is not None and len(sr.masks.data) > 0:
            boxes = sr.boxes.xyxy.cpu().numpy()
            cx_t, cy_t = 0.5 * w, 0.5 * h
            best_idx = 0
            best_score = -1e9
            for idx, b in enumerate(boxes):
                bcx, bcy = 0.5 * (b[0] + b[2]), 0.5 * (b[1] + b[3])
                area = max(1.0, (b[2] - b[0]) * (b[3] - b[1])) / (w * h)
                dist = math.hypot((bcx - cx_t) / max(w, 1), (bcy - cy_t) / max(h, 1))
                score = area - 1.5 * dist
                if score > best_score:
                    best_score = score
                    best_idx = idx
            m_raw = sr.masks.data[best_idx].cpu().numpy().astype(np.float32)
            m_resized = cv2.resize(m_raw, (w, h), interpolation=cv2.INTER_LINEAR)
            if float((m_resized > 0.35).mean()) >= 0.06:
                best_mask = (m_resized > 0.35).astype(np.float32)

        if best_mask is None:
            # Elliptical center fallback when YOLO-seg misses tiny/blurry crop.
            yy, xx = np.ogrid[:h, :w]
            ell = (((xx - 0.5 * w) / (0.38 * w)) ** 2 + ((yy - 0.5 * h) / (0.46 * h)) ** 2) <= 1.0
            best_mask = ell.astype(np.float32)
        masks.append(best_mask)

        # Extract anatomical split lines & body ratios from YOLO-pose (COCO 17 keypoints).
        ys = np.where(best_mask.max(axis=1) > 0.5)[0]
        y_top = float(ys[0]) / h if len(ys) else 0.05
        y_bot = float(ys[-1] + 1) / h if len(ys) else 0.95
        span = max(y_bot - y_top, 0.25)

        info = {
            "y_top": y_top,
            "y_head": y_top + 0.18 * span,
            "y_mid": y_top + 0.45 * span,
            "y_hip": y_top + 0.58 * span,
            "y_bot": y_bot,
            "shoulder_w": 0.0,
            "hip_w": 0.0,
            "torso_h": 0.0,
            "leg_h": 0.0,
            "pose_conf": 0.0,
        }
        if pr.keypoints is not None and len(pr.keypoints.data) > 0:
            boxes_p = pr.boxes.xyxy.cpu().numpy()
            cx_t, cy_t = 0.5 * w, 0.5 * h
            best_pi = int(
                np.argmin(
                    [
                        math.hypot((0.5 * (b[0] + b[2]) - cx_t) / max(w, 1), (0.5 * (b[1] + b[3]) - cy_t) / max(h, 1))
                        for b in boxes_p
                    ]
                )
            )
            kpts = pr.keypoints.data[best_pi].cpu().numpy()  # (17, 3): x, y, conf
            info["pose_conf"] = float(np.mean(kpts[:, 2]))

            def _mean_pt(idxs: tuple[int, ...], min_c: float = 0.25, arr: np.ndarray = kpts):
                pts = [arr[i] for i in idxs if arr[i, 2] >= min_c]
                if not pts:
                    return None
                return np.mean(pts, axis=0)

            head_pt = _mean_pt((0, 1, 2, 3, 4))
            sh_l, sh_r = kpts[5], kpts[6]
            hip_l, hip_r = kpts[11], kpts[12]
            knee_pt = _mean_pt((13, 14))
            ank_pt = _mean_pt((15, 16))
            sh_pt = _mean_pt((5, 6))
            hip_pt = _mean_pt((11, 12))

            if sh_pt is not None:
                y_sh = float(sh_pt[1]) / h
                if y_top + 0.05 * span <= y_sh <= y_top + 0.40 * span:
                    info["y_head"] = y_sh
            elif head_pt is not None:
                y_hd = float(head_pt[1]) / h + 0.08 * span
                if y_top + 0.05 * span <= y_hd <= y_top + 0.35 * span:
                    info["y_head"] = y_hd

            if hip_pt is not None:
                y_hp = float(hip_pt[1]) / h
                if info["y_head"] + 0.12 * span <= y_hp <= y_bot - 0.10 * span:
                    info["y_hip"] = y_hp
                    info["y_mid"] = 0.5 * (info["y_head"] + info["y_hip"])

            if sh_l[2] >= 0.25 and sh_r[2] >= 0.25:
                info["shoulder_w"] = float(math.hypot(sh_l[0] - sh_r[0], sh_l[1] - sh_r[1])) / max(span * h, 1.0)
            if hip_l[2] >= 0.25 and hip_r[2] >= 0.25:
                info["hip_w"] = float(math.hypot(hip_l[0] - hip_r[0], hip_l[1] - hip_r[1])) / max(span * h, 1.0)
            if sh_pt is not None and hip_pt is not None:
                info["torso_h"] = float(abs(hip_pt[1] - sh_pt[1])) / max(span * h, 1.0)
            if hip_pt is not None and (ank_pt is not None or knee_pt is not None):
                low = ank_pt if ank_pt is not None else knee_pt
                info["leg_h"] = float(abs(low[1] - hip_pt[1])) / max(span * h, 1.0)

        parts.append(info)
    return masks, parts


# ---------------------------------------------------------------------------
# Hand-crafted mask-guided swimsuit / skin / hair & proportion descriptor
# ---------------------------------------------------------------------------


def _soft_hist_1d(vals: np.ndarray, bins: int, lo: float, hi: float) -> np.ndarray:
    if len(vals) == 0:
        return np.zeros(bins, dtype=np.float32)
    h, _ = np.histogram(vals, bins=bins, range=(lo, hi))
    h = h.astype(np.float32)
    s = h.sum()
    return np.sqrt(h / s) if s > 0 else h


def _lab_quantiles(lab_px: np.ndarray) -> np.ndarray:
    if len(lab_px) < 5:
        return np.zeros(15, dtype=np.float32)
    q = np.percentile(lab_px, [10, 30, 50, 70, 90], axis=0).astype(np.float32)
    # Center and scale LAB into roughly [-1, 1]
    q[:, 0] = (q[:, 0] - 128.0) / 128.0
    q[:, 1] = (q[:, 1] - 128.0) / 64.0
    q[:, 2] = (q[:, 2] - 128.0) / 64.0
    return q.ravel()


def _skin_mask_ycrcb_lab(rgb: np.ndarray, lab: np.ndarray) -> np.ndarray:
    ycrcb = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb)
    y_c, cr, cb = ycrcb[:, :, 0], ycrcb[:, :, 1], ycrcb[:, :, 2]
    a_c, b_c = lab[:, :, 1], lab[:, :, 2]
    return (
        (y_c > 50)
        & (cr >= 132)
        & (cr <= 176)
        & (cb >= 76)
        & (cb <= 130)
        & (a_c >= 126)
        & (a_c <= 165)
        & (b_c >= 126)
        & (b_c <= 170)
    )


def _describe_color_seg_one(rgb: np.ndarray, mask: np.ndarray, part: dict[str, float]) -> np.ndarray:
    h, w = rgb.shape[:2]
    fg = mask > 0.5
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV).astype(np.float32)
    skin = _skin_mask_ycrcb_lab(rgb, lab)

    # 4 vertical anatomical zones strictly inside foreground mask
    y_norm = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    y_top, y_head, y_mid, y_hip, y_bot = part["y_top"], part["y_head"], part["y_mid"], part["y_hip"], part["y_bot"]
    zones = [
        fg & (y_norm >= y_top) & (y_norm < y_head),  # head / hair
        fg & (y_norm >= y_head) & (y_norm < y_mid),  # upper torso / chest
        fg & (y_norm >= y_mid) & (y_norm < y_hip),  # lower torso / hips (swimsuit!)
        fg & (y_norm >= y_hip) & (y_norm <= y_bot),  # legs
    ]

    zone_q = []
    zone_h = []
    for z in zones:
        px_lab = lab[z]
        zone_q.append(_lab_quantiles(px_lab))
        zone_h.append(
            np.concatenate(
                [
                    _soft_hist_1d(px_lab[:, 0], 4, 0.0, 256.0),
                    _soft_hist_1d(px_lab[:, 1], 6, 80.0, 190.0),
                    _soft_hist_1d(px_lab[:, 2], 6, 80.0, 190.0),
                ]
            )
        )

    # Dedicated swimsuit-vs-skin isolation inside torso [y_head .. y_hip + 0.06]
    torso = fg & (y_norm >= y_head) & (y_norm <= min(1.0, y_hip + 0.06))
    suit_mask = torso & (~skin)
    skin_mask = fg & skin
    # If swimsuit separation leaves too few pixels (e.g. skin-toned or tiny), fall back to lower torso
    if int(suit_mask.sum()) < 15:
        suit_mask = zones[2] if int(zones[2].sum()) >= 10 else torso

    suit_lab = lab[suit_mask]
    suit_hsv = hsv[suit_mask]
    if len(suit_hsv) >= 5:
        hs_hist, _, _ = np.histogram2d(
            suit_hsv[:, 0], suit_hsv[:, 1], bins=[12, 3], range=[[0.0, 180.0], [0.0, 256.0]]
        )
        hs_hist = hs_hist.astype(np.float32).ravel()
        hs_sum = hs_hist.sum()
        hs_hist = np.sqrt(hs_hist / hs_sum) if hs_sum > 0 else hs_hist
        suit_stats = np.array(
            [
                float(np.median(suit_hsv[:, 1])) / 255.0,
                float(np.median(suit_hsv[:, 2])) / 255.0,
                float(np.std(suit_lab[:, 0])) / 64.0,
                float(suit_mask.sum()) / max(float(torso.sum()), 1.0),
            ],
            dtype=np.float32,
        )
    else:
        hs_hist = np.zeros(36, dtype=np.float32)
        suit_stats = np.zeros(4, dtype=np.float32)

    suit_q = _lab_quantiles(suit_lab)
    skin_q = _lab_quantiles(lab[skin_mask])

    # Body proportion / silhouette width profile
    ys_fg, xs_fg = np.where(fg)
    if len(ys_fg) >= 10:
        fg_h = max(float(ys_fg.max() - ys_fg.min() + 1), 1.0)
        fg_w = max(float(xs_fg.max() - xs_fg.min() + 1), 1.0)
        aspect = min(fg_h / fg_w, 6.0) / 6.0
        fill = float(fg.sum()) / (fg_h * fg_w)
        widths = []
        y0_fg = float(ys_fg.min())
        for frac in (0.12, 0.28, 0.45, 0.60, 0.80):
            r = int(np.clip(round(y0_fg + frac * fg_h), 0, h - 1))
            r0, r1 = max(0, r - 1), min(h, r + 2)
            row_w = float(fg[r0:r1].mean(axis=0).sum()) / fg_h
            widths.append(min(row_w, 1.0))
    else:
        aspect, fill = 0.5, 0.5
        widths = [0.2] * 5

    geom = np.array(
        [
            aspect,
            fill,
            *widths,
            min(part["shoulder_w"], 1.0),
            min(part["hip_w"], 1.0),
            min(part["torso_h"], 1.0),
            min(part["leg_h"], 1.0),
            part["pose_conf"],
        ],
        dtype=np.float32,
    )

    # Block-wise L2-normalized with weights emphasizing swimsuit & torso colour
    blocks = [
        (np.concatenate(zone_q), 1.0),  # 60
        (np.concatenate(zone_h), 1.0),  # 64
        (np.concatenate([hs_hist, suit_q, suit_stats]), 1.6),  # 55 (swimsuit!)
        (skin_q, 0.7),  # 15
        (geom, 0.5),  # 12
    ]
    weighted = []
    for blk, wt in blocks:
        n = float(np.linalg.norm(blk))
        weighted.append((blk / max(n, 1e-8)) * wt)
    vec = np.concatenate(weighted).astype(np.float32)
    n_tot = float(np.linalg.norm(vec))
    return vec / max(n_tot, 1e-8)


# ---------------------------------------------------------------------------
# Embedder wrappers
# ---------------------------------------------------------------------------


class BaseEmbedder:
    dim: int
    default_batch: int = 16

    def encode_batch(self, imgs: list[np.ndarray], tta: bool = True) -> np.ndarray:
        raise NotImplementedError


class OSNetEmbedder(BaseEmbedder):
    dim = 512
    default_batch = 32

    def __init__(self, weights_path: Path, ain: bool, device: str):
        if not weights_path.is_file():
            raise FileNotFoundError(f"Missing OSNet weights: {weights_path}")
        self.device = device
        self.model = _OSNet(ain=ain)
        raw = torch.load(weights_path, map_location="cpu", weights_only=False)
        if "state_dict" in raw:
            raw = raw["state_dict"]
        self.model.load_state_dict(_remap_osnet_state_dict(raw), strict=True)
        self.model.to(device).eval()

    @torch.inference_mode()
    def encode_batch(self, imgs: list[np.ndarray], tta: bool = True) -> np.ndarray:
        views = [imgs]
        if tta:
            flipped = [im[:, ::-1].copy() for im in imgs]
            zoomed = [_center_crop_frac(im, 0.90) for im in imgs]
            zoomed_flip = [im[:, ::-1].copy() for im in zoomed]
            views = [imgs, flipped, zoomed, zoomed_flip]
        acc = None
        for v in views:
            t = _to_tensor_batch(v, 128, 256).to(self.device)
            z = F.normalize(self.model(t).float(), dim=-1).cpu().numpy()
            acc = z if acc is None else (acc + z)
        return _l2_normalize_np(acc)


class PersonViTEmbedder(BaseEmbedder):
    dim = 384
    default_batch = 32

    def __init__(self, model_dir: Path, device: str):
        if not (model_dir / "model.safetensors").is_file():
            raise FileNotFoundError(f"Missing PersonViT weights in: {model_dir}")
        from transformers import AutoModel

        self.device = device
        self.model = AutoModel.from_pretrained(str(model_dir), local_files_only=True, trust_remote_code=True)
        self.model.to(device).eval()

    @torch.inference_mode()
    def encode_batch(self, imgs: list[np.ndarray], tta: bool = True) -> np.ndarray:
        views = [imgs]
        if tta:
            flipped = [im[:, ::-1].copy() for im in imgs]
            zoomed = [_center_crop_frac(im, 0.90) for im in imgs]
            zoomed_flip = [im[:, ::-1].copy() for im in zoomed]
            views = [imgs, flipped, zoomed, zoomed_flip]
        acc = None
        for v in views:
            t = _to_tensor_batch(v, 128, 256).to(self.device)
            out = self.model(pixel_values=t, return_dict=True)
            z = F.normalize(out.embeddings.float(), dim=-1).cpu().numpy()
            acc = z if acc is None else (acc + z)
        return _l2_normalize_np(acc)


class SigLIP2ReIDEmbedder(BaseEmbedder):
    default_batch = 16

    def __init__(self, weights_path: Path, device: str, native_768: bool = False):
        if not weights_path.is_file():
            raise FileNotFoundError(f"Missing SigLIP2-ReID weights: {weights_path}")
        from transformers import Siglip2ImageProcessor, Siglip2VisionConfig, Siglip2VisionModel

        self.device = device
        self.native_768 = native_768
        self.dim = 768 if native_768 else 512
        ckpt = torch.load(weights_path, map_location="cpu", weights_only=False)
        cfg_dict = {k: v for k, v in ckpt["config"].items() if not k.startswith("_")}
        cfg = Siglip2VisionConfig(**cfg_dict)
        self.model = Siglip2VisionModel(cfg)
        backbone_sd = ckpt["backbone"]
        if not any(k.startswith("vision_model.") for k in self.model.state_dict()):
            backbone_sd = {k.removeprefix("vision_model."): v for k, v in backbone_sd.items()}
        self.model.load_state_dict(backbone_sd, strict=True)
        self.model.to(device).eval()
        self.neck_scale = ckpt["neck_scale"].to(device)
        self.neck_shift = ckpt["neck_shift"].to(device)
        self.proj_weight = ckpt["proj_weight"].to(device)
        self.proj_bias = ckpt["proj_bias"].to(device)
        self.processor = Siglip2ImageProcessor(max_num_patches=256, patch_size=16)

    @torch.inference_mode()
    def encode_batch(self, imgs: list[np.ndarray], tta: bool = True) -> np.ndarray:
        views = [imgs]
        if tta:
            views = [imgs, [im[:, ::-1].copy() for im in imgs]]
        acc = None
        for v in views:
            pils = [_naflex_guard_pil(im) for im in v]
            inp = self.processor(images=pils, return_tensors="pt")
            inp = {k: val.to(self.device) for k, val in inp.items()}
            with _mps_autocast(self.device):
                pooled = self.model(**inp).pooler_output.float()
            h = pooled * self.neck_scale + self.neck_shift
            if not self.native_768:
                h = F.linear(h, self.proj_weight, self.proj_bias)
            z = F.normalize(h, dim=-1).cpu().numpy()
            acc = z if acc is None else (acc + z)
        return _l2_normalize_np(acc)


class _CLIPQuickGELU(nn.Module):
    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return x * torch.sigmoid(1.702 * x)


class _CLIPResBlock(nn.Module):
    def __init__(self, d_model: int, n_head: int):
        super().__init__()
        self.n_head = n_head
        self.attn = nn.MultiheadAttention(d_model, n_head)
        self.ln_1 = nn.LayerNorm(d_model)
        # Match OpenAI CLIP state_dict naming (c_fc, gelu, c_proj)
        self.mlp = nn.Module()
        self.mlp.c_fc = nn.Linear(d_model, d_model * 4)
        self.mlp.gelu = _CLIPQuickGELU()
        self.mlp.c_proj = nn.Linear(d_model * 4, d_model)
        self.ln_2 = nn.LayerNorm(d_model)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x: (B, L, D) — use fused SDPA instead of slow (L, B, D) MultiheadAttention path
        h = self.ln_1(x)
        b, n_tok, d = h.shape
        qkv = F.linear(h, self.attn.in_proj_weight, self.attn.in_proj_bias)
        q, k, v = qkv.chunk(3, dim=-1)
        head_dim = d // self.n_head
        q = q.view(b, n_tok, self.n_head, head_dim).transpose(1, 2)
        k = k.view(b, n_tok, self.n_head, head_dim).transpose(1, 2)
        v = v.view(b, n_tok, self.n_head, head_dim).transpose(1, 2)
        attn_out = F.scaled_dot_product_attention(q, k, v)
        attn_out = attn_out.transpose(1, 2).contiguous().view(b, n_tok, d)
        x = x + F.linear(attn_out, self.attn.out_proj.weight, self.attn.out_proj.bias)
        h2 = self.ln_2(x)
        x = x + self.mlp.c_proj(self.mlp.gelu(self.mlp.c_fc(h2)))
        return x


class _CLIPVisionTransformer(nn.Module):
    """Exact CLIP ViT-B/16 visual encoder matching Syliz517/CLIP-ReID checkpoints."""

    def __init__(self, width: int = 768, layers: int = 12, heads: int = 12, output_dim: int = 512, num_pos: int = 129):
        super().__init__()
        self.conv1 = nn.Conv2d(3, width, kernel_size=16, stride=16, bias=False)
        self.class_embedding = nn.Parameter(torch.zeros(width))
        self.positional_embedding = nn.Parameter(torch.zeros(num_pos, width))
        self.ln_pre = nn.LayerNorm(width)
        self.transformer = nn.Module()
        self.transformer.resblocks = nn.Sequential(*[_CLIPResBlock(width, heads) for _ in range(layers)])
        self.ln_post = nn.LayerNorm(width)
        self.proj = nn.Parameter(torch.zeros(width, output_dim))

    def forward(self, x: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        x = self.conv1(x)
        x = x.reshape(x.shape[0], x.shape[1], -1).permute(0, 2, 1)  # (B, L, D)
        cls = self.class_embedding.to(x.dtype).view(1, 1, -1).expand(x.shape[0], -1, -1)
        x = torch.cat([cls, x], dim=1) + self.positional_embedding.to(x.dtype)
        x = self.ln_pre(x)
        x = self.transformer.resblocks(x)
        feat = self.ln_post(x[:, 0, :])
        feat_proj = feat @ self.proj.to(feat.dtype)
        return feat, feat_proj


class CLIPReIDEmbedder(BaseEmbedder):
    """Syliz517/CLIP-ReID ViT-B/16 (Market-1501) running natively in PyTorch on MPS/CPU."""

    dim = 1280
    default_batch = 16

    def __init__(self, weights_dir: Path, device: str):
        pth_path = weights_dir / "person_vit_clip_reid.pth"
        if not pth_path.is_file():
            raise FileNotFoundError(f"Missing CLIP-ReID weights: {pth_path}")
        self.device = device
        raw = torch.load(pth_path, map_location="cpu", weights_only=False)
        num_pos = int(raw["image_encoder.positional_embedding"].shape[0])
        self.visual = _CLIPVisionTransformer(num_pos=num_pos)
        vis_sd = {
            k.removeprefix("image_encoder."): v
            for k, v in raw.items()
            if k.startswith("image_encoder.")
        }
        self.visual.load_state_dict(vis_sd, strict=True)
        self.bottleneck = nn.BatchNorm1d(768)
        self.bottleneck.load_state_dict({k.removeprefix("bottleneck."): v for k, v in raw.items() if k.startswith("bottleneck.")})
        self.bottleneck_proj = nn.BatchNorm1d(512)
        self.bottleneck_proj.load_state_dict(
            {k.removeprefix("bottleneck_proj."): v for k, v in raw.items() if k.startswith("bottleneck_proj.")}
        )
        self.visual.to(device).eval()
        self.bottleneck.to(device).eval()
        self.bottleneck_proj.to(device).eval()
        self.mean = np.array([0.5, 0.5, 0.5], dtype=np.float32)
        self.std = np.array([0.5, 0.5, 0.5], dtype=np.float32)

    @torch.inference_mode()
    def encode_batch(self, imgs: list[np.ndarray], tta: bool = True) -> np.ndarray:
        views = [imgs]
        if tta:
            views = [imgs, [im[:, ::-1].copy() for im in imgs]]
        acc = None
        for v in views:
            t = _to_tensor_batch(v, 128, 256, mean=self.mean, std=self.std).to(self.device)
            with _mps_autocast(self.device):
                feat, feat_proj = self.visual(t)
            bn_f = F.normalize(self.bottleneck(feat.float()), dim=-1)
            bn_p = F.normalize(self.bottleneck_proj(feat_proj.float()), dim=-1)
            z = F.normalize(torch.cat([bn_f, bn_p], dim=-1), dim=-1).cpu().numpy()
            acc = z if acc is None else (acc + z)
        return _l2_normalize_np(acc)


class SigLIP2DescReIDEmbedder(BaseEmbedder):
    """MarketaJu/siglip2-person-description-reid vision tower (loaded without text tower)."""

    dim = 768
    default_batch = 16

    def __init__(self, model_dir: Path, device: str):
        st_path = model_dir / "model.safetensors"
        cfg_path = model_dir / "config.json"
        if not st_path.is_file() or not cfg_path.is_file():
            raise FileNotFoundError(f"Missing SigLIP2-Desc-ReID weights in: {model_dir}")
        from safetensors import safe_open
        from transformers import SiglipVisionConfig, SiglipVisionModel

        self.device = device
        cfg_raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        vcfg = SiglipVisionConfig(**cfg_raw["vision_config"])
        self.model = SiglipVisionModel(vcfg)
        needs_prefix = any(k.startswith("vision_model.") for k in self.model.state_dict())
        vis_sd = {}
        with safe_open(str(st_path), framework="pt", device="cpu") as sf:
            for k in sf.keys():
                if k.startswith("vision_model."):
                    nk = k if needs_prefix else k.removeprefix("vision_model.")
                    vis_sd[nk] = sf.get_tensor(k)
        self.model.load_state_dict(vis_sd, strict=True)
        self.model.to(device).eval()
        self.mean = np.array([0.5, 0.5, 0.5], dtype=np.float32)
        self.std = np.array([0.5, 0.5, 0.5], dtype=np.float32)

    @torch.inference_mode()
    def encode_batch(self, imgs: list[np.ndarray], tta: bool = True) -> np.ndarray:
        views = [imgs, [im[:, ::-1].copy() for im in imgs]] if tta else [imgs]
        acc = None
        for v in views:
            t = _to_tensor_batch(v, 224, 224, mean=self.mean, std=self.std).to(self.device)
            with _mps_autocast(self.device):
                feat = self.model(pixel_values=t).pooler_output.float()
            z = F.normalize(feat, dim=-1).cpu().numpy()
            acc = z if acc is None else (acc + z)
        return _l2_normalize_np(acc)


def _load_local_dinov2(arch: str, weights_path: Path, device: str) -> nn.Module:
    hub_src = Path.home() / ".cache" / "torch" / "hub" / "facebookresearch_dinov2_main"
    if not hub_src.is_dir():
        raise FileNotFoundError(f"Missing local DINOv2 hub source: {hub_src}")
    if not weights_path.is_file():
        raise FileNotFoundError(f"Missing DINOv2 weights: {weights_path}")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model = torch.hub.load(str(hub_src), arch, source="local", pretrained=False)
    state = torch.load(weights_path, map_location="cpu", weights_only=True)
    model.load_state_dict(state, strict=True)
    return model.to(device).eval()


class DINOv2Embedder(BaseEmbedder):
    def __init__(self, arch: str, weights_path: Path, dim: int, device: str, default_batch: int = 16):
        self.dim = dim
        self.default_batch = default_batch
        self.device = device
        self.model = _load_local_dinov2(arch, weights_path, device)

    @torch.inference_mode()
    def encode_batch(self, imgs: list[np.ndarray], tta: bool = True) -> np.ndarray:
        # Aspect-preserving 2:1 portrait resolution (divisible by 14) + multi-scale flip TTA
        scales = [(126, 252), (154, 308)] if tta else [(126, 252)]
        acc = None
        for w, h in scales:
            views = [imgs, [im[:, ::-1].copy() for im in imgs]] if tta else [imgs]
            for v in views:
                t = _to_tensor_batch(v, w, h).to(self.device)
                with _mps_autocast(self.device):
                    out = self.model.forward_features(t)
                cls = F.normalize(out["x_norm_clstoken"].float(), dim=-1)
                patch_mean = F.normalize(out["x_norm_patchtokens"].float().mean(dim=1), dim=-1)
                z = F.normalize(cls + 0.5 * patch_mean, dim=-1).cpu().numpy()
                acc = z if acc is None else (acc + z)
        return _l2_normalize_np(acc)


class DINOv2PartsEmbedder(BaseEmbedder):
    """Mask- and pose-guided part-pooled DINOv2-reg embeddings.

    Projects YOLO11s-seg person silhouette + YOLO11s-pose anatomical regions
    onto the dense DINOv2 patch grid so pool/board background is excluded and
    head/hair, torso/swimsuit, and legs each get a dedicated subspace.
    """

    default_batch = 12

    def __init__(self, arch: str, weights_path: Path, base_dim: int, seg_path: Path, pose_path: Path, device: str):
        from ultralytics import YOLO

        if not seg_path.is_file() or not pose_path.is_file():
            raise FileNotFoundError(f"Missing YOLO11 seg/pose weights: {seg_path}, {pose_path}")
        self.device = device
        self.base_dim = base_dim
        self.dim = base_dim * 5
        self.model = _load_local_dinov2(arch, weights_path, device)
        self.seg = YOLO(str(seg_path))
        self.pose = YOLO(str(pose_path))
        self.grid_h, self.grid_w = 20, 10  # 280x140 with patch size 14
        self.part_weights = (0.7, 1.0, 0.9, 1.35, 0.5)  # cls, fg, head, torso/swimsuit, legs

    def _build_grid_masks(self, masks: list[np.ndarray], parts: list[dict[str, float]]) -> np.ndarray:
        """Build (B, 4, grid_h*grid_w) region masks: fg, head, torso, legs."""
        gh, gw = self.grid_h, self.grid_w
        y_grid = np.linspace(0.5 / gh, 1.0 - 0.5 / gh, gh, dtype=np.float32)[:, None]
        out = np.zeros((len(masks), 4, gh, gw), dtype=np.float32)
        for i, (m, p) in enumerate(zip(masks, parts)):
            fg_g = cv2.resize(m, (gw, gh), interpolation=cv2.INTER_AREA)
            fg_g = np.clip(fg_g, 0.0, 1.0)
            if fg_g.sum() < 0.5:
                fg_g[:] = 1.0
            out[i, 0] = fg_g
            head_band = ((y_grid >= max(0.0, p["y_top"] - 0.05)) & (y_grid < p["y_head"] + 0.03)).astype(np.float32)
            torso_band = ((y_grid >= max(0.0, p["y_head"] - 0.02)) & (y_grid <= min(1.0, p["y_hip"] + 0.05))).astype(np.float32)
            legs_band = ((y_grid >= p["y_hip"]) & (y_grid <= min(1.0, p["y_bot"] + 0.05))).astype(np.float32)
            for idx, band in enumerate((head_band, torso_band, legs_band), start=1):
                rm = fg_g * band
                out[i, idx] = rm if rm.sum() >= 0.25 else fg_g
        return out.reshape(len(masks), 4, gh * gw)

    @torch.inference_mode()
    def encode_batch(self, imgs: list[np.ndarray], tta: bool = True) -> np.ndarray:
        masks, parts = _extract_person_masks_and_parts(imgs, self.seg, self.pose, self.device)
        gmasks = self._build_grid_masks(masks, parts)  # (B, 4, P)
        gmasks_flip = gmasks.reshape(len(imgs), 4, self.grid_h, self.grid_w)[:, :, :, ::-1].copy().reshape(len(imgs), 4, -1)

        views = [(imgs, gmasks)]
        if tta:
            views.append(([im[:, ::-1].copy() for im in imgs], gmasks_flip))

        acc = None
        for v_imgs, v_masks in views:
            t = _to_tensor_batch(v_imgs, self.grid_w * 14, self.grid_h * 14).to(self.device)
            with _mps_autocast(self.device):
                out = self.model.forward_features(t)
            cls = F.normalize(out["x_norm_clstoken"].float(), dim=-1)  # (B, D)
            patches = out["x_norm_patchtokens"].float()  # (B, P, D)
            wm = torch.from_numpy(v_masks).to(self.device)  # (B, 4, P)
            wm = wm / wm.sum(dim=-1, keepdim=True).clamp_min(1e-6)
            pooled = torch.bmm(wm, patches)  # (B, 4, D)
            pooled = F.normalize(pooled, dim=-1)
            blocks = [cls * self.part_weights[0]] + [
                pooled[:, k, :] * self.part_weights[k + 1] for k in range(4)
            ]
            z = F.normalize(torch.cat(blocks, dim=-1), dim=-1).cpu().numpy()
            acc = z if acc is None else (acc + z)
        return _l2_normalize_np(acc)


class ColorSegEmbedder(BaseEmbedder):
    """Mask-guided swimsuit/skin/hair LAB+HSV and body-proportion descriptor."""

    dim = 206
    default_batch = 16

    def __init__(self, seg_path: Path, pose_path: Path, device: str):
        from ultralytics import YOLO

        if not seg_path.is_file() or not pose_path.is_file():
            raise FileNotFoundError(f"Missing YOLO11 seg/pose weights: {seg_path}, {pose_path}")
        self.device = device
        self.seg = YOLO(str(seg_path))
        self.pose = YOLO(str(pose_path))

    def encode_batch(self, imgs: list[np.ndarray], tta: bool = True) -> np.ndarray:
        masks, parts = _extract_person_masks_and_parts(imgs, self.seg, self.pose, self.device)
        vecs = np.stack([_describe_color_seg_one(im, m, p) for im, m, p in zip(imgs, masks, parts)], axis=0)
        return _l2_normalize_np(vecs)


class GeneralHFNaFlexEmbedder(BaseEmbedder):
    """General SigLIP 2 NaFlex vision encoder (e.g. google/siglip2-base-patch16-naflex)."""

    default_batch = 16

    def __init__(self, model_dir: Path, dim: int, device: str):
        if not model_dir.is_dir():
            raise FileNotFoundError(f"Missing SigLIP2 NaFlex model dir: {model_dir}")
        from transformers import AutoModel, Siglip2ImageProcessor

        self.dim = dim
        self.device = device
        self.model = AutoModel.from_pretrained(str(model_dir), local_files_only=True)
        if hasattr(self.model, "vision_model"):
            self.vision = self.model.vision_model
        else:
            self.vision = self.model
        self.vision.to(device).eval()
        self.processor = Siglip2ImageProcessor(max_num_patches=256, patch_size=16)

    @torch.inference_mode()
    def encode_batch(self, imgs: list[np.ndarray], tta: bool = True) -> np.ndarray:
        views = [imgs, [im[:, ::-1].copy() for im in imgs]] if tta else [imgs]
        acc = None
        for v in views:
            pils = [_naflex_guard_pil(im) for im in v]
            inp = self.processor(images=pils, return_tensors="pt")
            inp = {k: val.to(self.device) for k, val in inp.items()}
            out = self.vision(**inp)
            feat = out.pooler_output.float()
            z = F.normalize(feat, dim=-1).cpu().numpy()
            acc = z if acc is None else (acc + z)
        return _l2_normalize_np(acc)


class TimmEmbedder(BaseEmbedder):
    """General timm vision backbone loaded strictly from a local checkpoint."""

    def __init__(self, arch: str, weights_path: Path, dim: int, size: tuple[int, int], device: str, default_batch: int = 16):
        if not weights_path.is_file():
            raise FileNotFoundError(f"Missing timm weights: {weights_path}")
        import timm

        self.dim = dim
        self.size = size  # (w, h)
        self.default_batch = default_batch
        self.device = device
        self.model = timm.create_model(arch, pretrained=False, num_classes=0, img_size=(size[1], size[0]))
        if weights_path.suffix == ".safetensors":
            from safetensors.torch import load_file

            sd = load_file(str(weights_path))
        else:
            sd = torch.load(weights_path, map_location="cpu", weights_only=False)
            if "state_dict" in sd:
                sd = sd["state_dict"]
        filtered = {k: v for k, v in sd.items() if not k.startswith(("head.", "fc.", "classifier."))}
        # Interpolate pos_embed if img_size differs from checkpoint resolution
        if "pos_embed" in filtered and hasattr(self.model, "pos_embed") and filtered["pos_embed"].shape != self.model.pos_embed.shape:
            from timm.layers import resample_abs_pos_embed

            num_prefix = getattr(self.model, "num_prefix_tokens", 1)
            filtered["pos_embed"] = resample_abs_pos_embed(
                filtered["pos_embed"],
                new_size=self.model.patch_embed.grid_size,
                num_prefix_tokens=num_prefix,
            )
        # Drop precomputed RoPE buffers that will be rebuilt for the target grid
        filtered = {k: v for k, v in filtered.items() if not k.startswith("rope.")}
        self.model.load_state_dict(filtered, strict=False)
        cfg = timm.data.resolve_model_data_config(self.model)
        self.mean = np.array(cfg["mean"], dtype=np.float32)
        self.std = np.array(cfg["std"], dtype=np.float32)
        self.model.to(device).eval()

    @torch.inference_mode()
    def encode_batch(self, imgs: list[np.ndarray], tta: bool = True) -> np.ndarray:
        views = [imgs, [im[:, ::-1].copy() for im in imgs]] if tta else [imgs]
        acc = None
        for v in views:
            t = _to_tensor_batch(v, self.size[0], self.size[1], mean=self.mean, std=self.std).to(self.device)
            with _mps_autocast(self.device):
                feat = self.model(t).float()
            z = F.normalize(feat, dim=-1).cpu().numpy()
            acc = z if acc is None else (acc + z)
        return _l2_normalize_np(acc)


# ---------------------------------------------------------------------------
# Model registry
# ---------------------------------------------------------------------------


MODEL_SPECS: dict[str, str] = {
    "osnet_ain": "OSNet-AIN x1.0 MSMT17 (512d, MIT, torchreid)",
    "osnet_x1": "OSNet x1.0 MSMT17 combineall (512d, MIT, torchreid)",
    "siglip2_reid": "SigLIP2 NaFlex Person Re-ID 512d (512d, Apache-2.0, apatc)",
    "siglip2_reid_768": "SigLIP2 NaFlex Person Re-ID native 768d BNNeck (768d, Apache-2.0, apatc)",
    "personvit_msmt17": "PersonViT ViT-S MSMT17 (384d, Apache-2.0, hustvl/maennyn)",
    "clip_reid": "CLIP-ReID ViT-B/16 Market-1501 (1280d BNNeck, MIT, Syliz517/occurra)",
    "siglip2_desc_reid": "SigLIP2 Person Description Re-ID (768d, Apache-2.0, MarketaJu)",
    "dinov2_vits14": "DINOv2 ViT-S/14 baseline (384d, Apache-2.0, Meta)",
    "dinov2_vitb14": "DINOv2 ViT-B/14 (768d, Apache-2.0, Meta)",
    "dinov2_vitb14_reg": "DINOv2 ViT-B/14 with 4 registers (768d, Apache-2.0, Meta)",
    "dinov2_vitl14_reg": "DINOv2 ViT-L/14 with 4 registers (1024d, Apache-2.0, Meta)",
    "dinov2_vitb14_parts": "Mask+Pose Part-pooled DINOv2 ViT-B/14-reg (3840d, Apache-2.0+AGPL-3.0)",
    "color_seg": "Mask-guided swimsuit/skin/hair LAB+HSV + proportions (206d, AGPL-3.0+Apache-2.0)",
    "siglip2_base": "SigLIP2 Base patch16 256 general VLM vision tower (768d, Apache-2.0, Google/timm)",
    "siglip2_base_naflex": "SigLIP2 Base patch16 NaFlex general VLM (768d, Apache-2.0, Google)",
    "eva02_base": "EVA-02 Base patch14 448 MIM+IN22k (768d, MIT, BAAI/timm)",
}


def build_embedder(name: str, weights_dir: Path, device: str) -> BaseEmbedder:
    torch_ckpt = Path.home() / ".cache" / "torch" / "hub" / "checkpoints"
    if name == "osnet_ain":
        return OSNetEmbedder(weights_dir / "osnet" / "osnet_ain_x1_0_msmt17.pth", ain=True, device=device)
    if name == "osnet_x1":
        return OSNetEmbedder(weights_dir / "osnet" / "osnet_x1_0_msmt17_combineall.pth", ain=False, device=device)
    if name == "siglip2_reid":
        return SigLIP2ReIDEmbedder(
            weights_dir / "siglip2_reid" / "person_reid_siglip2_naflex_512d.pth", device=device, native_768=False
        )
    if name == "siglip2_reid_768":
        return SigLIP2ReIDEmbedder(
            weights_dir / "siglip2_reid" / "person_reid_siglip2_naflex_512d.pth", device=device, native_768=True
        )
    if name == "personvit_msmt17":
        return PersonViTEmbedder(weights_dir / "personvit_msmt17", device=device)
    if name == "clip_reid":
        return CLIPReIDEmbedder(weights_dir / "clip_reid", device=device)
    if name == "siglip2_desc_reid":
        return SigLIP2DescReIDEmbedder(weights_dir / "siglip2_desc_reid", device=device)
    if name == "dinov2_vits14":
        p = weights_dir / "dinov2" / "dinov2_vits14_pretrain.pth"
        if not p.is_file():
            p = torch_ckpt / "dinov2_vits14_pretrain.pth"
        return DINOv2Embedder("dinov2_vits14", p, 384, device=device, default_batch=24)
    if name == "dinov2_vitb14":
        p = weights_dir / "dinov2" / "dinov2_vitb14_pretrain.pth"
        if not p.is_file():
            p = torch_ckpt / "dinov2_vitb14_pretrain.pth"
        return DINOv2Embedder("dinov2_vitb14", p, 768, device=device, default_batch=16)
    if name == "dinov2_vitb14_reg":
        return DINOv2Embedder(
            "dinov2_vitb14_reg",
            weights_dir / "dinov2" / "dinov2_vitb14_reg4_pretrain.pth",
            768,
            device=device,
            default_batch=16,
        )
    if name == "dinov2_vitl14_reg":
        return DINOv2Embedder(
            "dinov2_vitl14_reg",
            weights_dir / "dinov2" / "dinov2_vitl14_reg4_pretrain.pth",
            1024,
            device=device,
            default_batch=8,
        )
    if name == "dinov2_vitb14_parts":
        return DINOv2PartsEmbedder(
            "dinov2_vitb14_reg",
            weights_dir / "dinov2" / "dinov2_vitb14_reg4_pretrain.pth",
            768,
            weights_dir / "ultralytics" / "yolo11s-seg.pt",
            weights_dir / "ultralytics" / "yolo11s-pose.pt",
            device=device,
        )
    if name == "color_seg":
        return ColorSegEmbedder(
            weights_dir / "ultralytics" / "yolo11s-seg.pt",
            weights_dir / "ultralytics" / "yolo11s-pose.pt",
            device=device,
        )
    if name == "siglip2_base":
        return TimmEmbedder(
            "vit_base_patch16_siglip_256.v2_webli",
            weights_dir / "siglip2_base" / "model.safetensors",
            768,
            (256, 256),
            device=device,
            default_batch=16,
        )
    if name == "siglip2_base_naflex":
        return GeneralHFNaFlexEmbedder(weights_dir / "siglip2_base_naflex", 768, device=device)
    if name == "eva02_base":
        return TimmEmbedder(
            "eva02_base_patch14_448.mim_in22k_ft_in22k_in1k",
            weights_dir / "eva02_base" / "model.safetensors",
            768,
            (224, 224),
            device=device,
            default_batch=16,
        )
    raise ValueError(f"Unknown model {name!r}. Valid choices: {', '.join(MODEL_SPECS)}")


def embed_directory(
    crops_dir: Path,
    model_name: str,
    output_path: Path,
    device: str = "mps",
    batch_size: int | None = None,
    weights_dir: Path | None = None,
    threads: int = 3,
    tta: bool = True,
) -> dict[str, float | int | str]:
    os.environ.setdefault("OMP_NUM_THREADS", str(threads))
    os.environ.setdefault("MKL_NUM_THREADS", str(threads))
    os.environ.setdefault("OPENBLAS_NUM_THREADS", str(threads))
    torch.set_num_threads(threads)
    cv2.setNumThreads(1)

    if device == "mps" and not torch.backends.mps.is_available():
        device = "cpu"
    wdir = weights_dir or (Path.home() / ".cache" / "diver-id-models")
    items = discover_crops(crops_dir)
    if not items:
        raise RuntimeError("No <clip_id>/<k>.jpg crops found in input directory.")

    embedder = build_embedder(model_name, wdir, device)
    bs = batch_size or embedder.default_batch

    ids_out: list[int] = []
    k_out: list[int] = []
    q_out: list[float] = []
    vecs_out: list[np.ndarray] = []

    t0 = time.perf_counter()
    for start in range(0, len(items), bs):
        chunk = items[start : start + bs]
        imgs: list[np.ndarray] = []
        valid_meta: list[tuple[int, int, float]] = []
        for it in chunk:
            bgr = cv2.imread(str(it.path), cv2.IMREAD_COLOR)
            if bgr is None or bgr.size == 0:
                continue
            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            imgs.append(rgb)
            valid_meta.append((it.clip_id, it.k, compute_quality(rgb, it.det_conf)))
        if not imgs:
            continue
        embs = embedder.encode_batch(imgs, tta=tta)
        for (cid, kv, qv), vec in zip(valid_meta, embs):
            ids_out.append(cid)
            k_out.append(kv)
            q_out.append(qv)
        vecs_out.append(embs.astype(np.float32))

    if device == "mps":
        torch.mps.synchronize()
    elapsed = time.perf_counter() - t0

    if not vecs_out:
        raise RuntimeError("All discovered crop images failed to decode.")

    x_arr = _l2_normalize_np(np.concatenate(vecs_out, axis=0))
    ids_arr = np.asarray(ids_out, dtype=np.int64)
    k_arr = np.asarray(k_out, dtype=np.int64)
    q_arr = np.asarray(q_out, dtype=np.float32)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output_path.parent, suffix=".npz", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        np.savez_compressed(tmp_path, ids=ids_arr, k=k_arr, x=x_arr, q=q_arr)
        tmp_path.replace(output_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    n_clips = len(set(ids_out))
    rate = len(ids_out) / max(elapsed, 1e-6)
    return {
        "model": model_name,
        "device": device,
        "crops": len(ids_out),
        "clips": n_clips,
        "dim": int(x_arr.shape[1]),
        "elapsed_s": elapsed,
        "crops_per_s": rate,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--crops", type=Path, help="Directory with <clip_id>/<k>.jpg crops")
    parser.add_argument("--model", choices=sorted(MODEL_SPECS), help="Model name to run")
    parser.add_argument("--output", type=Path, help="Output .npz archive path")
    parser.add_argument("--device", choices=("mps", "cpu"), default="mps")
    parser.add_argument("--batch", type=int, default=None, help="Override default batch size")
    parser.add_argument("--weights-dir", type=Path, default=Path.home() / ".cache" / "diver-id-models")
    parser.add_argument("--threads", type=int, default=3, help="CPU thread cap for PyTorch/BLAS")
    parser.add_argument("--no-tta", action="store_true", help="Disable horizontal flip / multi-scale TTA")
    parser.add_argument("--list-models", action="store_true", help="List supported models and exit")
    args = parser.parse_args()

    if args.list_models:
        for name, desc in MODEL_SPECS.items():
            print(f"{name:22s}  {desc}")
        return

    if not (args.crops and args.model and args.output):
        parser.error("--crops, --model, and --output are required unless --list-models is set")

    stats = embed_directory(
        crops_dir=args.crops,
        model_name=args.model,
        output_path=args.output,
        device=args.device,
        batch_size=args.batch,
        weights_dir=args.weights_dir,
        threads=args.threads,
        tta=not args.no_tta,
    )
    print(
        f"model={stats['model']} device={stats['device']} "
        f"crops={stats['crops']} clips={stats['clips']} dim={stats['dim']} "
        f"elapsed={stats['elapsed_s']:.2f}s rate={stats['crops_per_s']:.1f} crops/s"
    )


if __name__ == "__main__":
    main()
