"""Private per-clip visual descriptors from the app's chrono-strobe WebPs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile

import cv2
import numpy as np
from PIL import Image


def describe_tile(path, crops=False):
    # chrono_tiles.render appends a fading trail and ends on the empty pool.
    # Eight-frame even samples are not strobe tiles. They have no reliable mask.
    with Image.open(path) as image:
        if image.format != 'WEBP' or not 11 <= image.n_frames <= 32:
            return None
        image.seek(image.n_frames - 1)
        bg = cv2.cvtColor(np.asarray(image.convert('RGB')), cv2.COLOR_RGB2BGR)
        # WebP coalesces identical frames at the end of the fade.
        fade_ms = image.info.get('duration', 0) - 300
        if fade_ms not in range(0, 661, 110):
            return None
        prev = bg
        subjects = []
        vectors = []
        centers = []
        h, w = bg.shape[:2]
        for i in range(1, image.n_frames - 7 + fade_ms // 110):
            image.seek(i)
            frame = cv2.cvtColor(np.asarray(image.convert('RGB')), cv2.COLOR_RGB2BGR)
            # Old stamps fade by 7% each frame. Retain newly painted pixels.
            base = cv2.addWeighted(prev, .93, bg, .07, 0)
            changed = cv2.cvtColor(cv2.absdiff(frame, base), cv2.COLOR_BGR2GRAY) > 24
            moved = cv2.cvtColor(cv2.absdiff(frame, bg), cv2.COLOR_BGR2GRAY) > 24
            prev = frame
            mask = (changed & moved).astype(np.uint8)
            _, _, boxes, _ = cv2.connectedComponentsWithStats(cv2.dilate(mask, np.ones((5, 5), np.uint8)))
            if len(boxes) < 2:
                continue
            x, y, width, height, area = max(boxes[1:], key=lambda b: b[4])
            if area > .12 * w * h:
                continue
            region = np.s_[y:y+height, x:x+width]
            pixels = frame[region][mask[region] != 0].reshape(-1, 1, 3)
            if len(pixels) < 30:
                continue
            if crops:
                # The crop contains only the new stamp. Suppress the pool and
                # earlier poses so background similarity cannot dominate.
                side = max(width, height)
                square = np.full((side, side, 3), 114, np.uint8)
                top, left = (side - height) // 2, (side - width) // 2
                square[top:top+height, left:left+width] = np.where(
                    mask[region][..., None] != 0, frame[region][:, :, ::-1], 114)
                subjects.append(cv2.resize(square, (140, 140)))
            lab = cv2.cvtColor(pixels, cv2.COLOR_BGR2LAB)[:, 0].astype(float)
            hsv = cv2.cvtColor(pixels, cv2.COLOR_BGR2HSV)
            hist = cv2.calcHist([hsv], [0, 1, 2], None, [9, 3, 4], [0, 180, 0, 256, 0, 256])
            vectors.append(np.r_[np.percentile(lab, [10, 30, 50, 70, 90], axis=0).ravel(),
                                 np.sqrt(hist.ravel() / hist.sum())])
            centers.append([(x + width / 2) / w, (y + height / 2) / h, width / w, height / h])
    if len(vectors) < 4 or np.ptp(np.array(centers)[:, 1]) < .08:
        return None
    descriptor = np.r_[np.median(vectors, axis=0), np.percentile(centers, [10, 50, 90], axis=0).ravel()]
    if not crops:
        return descriptor
    indices = np.linspace(0, len(subjects)-1, 6).round().astype(int)
    return descriptor, np.stack([subjects[i] for i in indices])


def embed(source, weights):
    import torch

    torch.set_num_threads(3)
    model = torch.hub.load(str(source), 'dinov2_vits14', source='local', pretrained=False)
    model.load_state_dict(torch.load(weights, map_location='cpu', weights_only=True))
    device = 'mps' if torch.backends.mps.is_available() else 'cpu'
    model.to(device).eval()
    mean = torch.tensor([.485, .456, .406]).view(1, 3, 1, 1)
    std = torch.tensor([.229, .224, .225]).view(1, 3, 1, 1)

    @torch.inference_mode()
    def encode(images):
        batch = torch.from_numpy(images).permute(0, 3, 1, 2).float() / 255
        tokens = model(((batch - mean) / std).to(device)).cpu()
        tokens = torch.nn.functional.normalize(tokens).reshape(-1, 6, 384)
        return torch.nn.functional.normalize(tokens.mean(1)).numpy()

    return encode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tiles', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--dino', required=True, nargs=2, type=Path, metavar=('SOURCE', 'WEIGHTS'))
    args = parser.parse_args()
    encode = embed(*args.dino)
    cv2.setNumThreads(1)
    paths = sorted(p for p in args.tiles.glob('*.webp') if p.stem.isdecimal())
    with ThreadPoolExecutor(max_workers=4) as pool:
        vectors = {}
        for start in range(0, len(paths), 8):
            batch = paths[start:start+8]
            data = pool.map(lambda p: describe_tile(p, crops=True), batch)
            valid = [(p, item) for p, item in zip(batch, data) if item is not None]
            if valid:
                embs = encode(np.concatenate([item[1] for _, item in valid]))
                for (p, item), embedding in zip(valid, embs):
                    vectors[p.stem] = np.r_[item[0], embedding]
    with tempfile.NamedTemporaryFile(dir=args.output.parent, delete=False) as f:
        np.savez_compressed(f, **vectors)
    Path(f.name).replace(args.output)
    print(f'{len(vectors)}/{len(paths)} eligible tiles')


if __name__ == '__main__':
    main()
