"""Chronophotography library tiles: the whole dive as a fading strobe trail.

One static-camera clip -> a looping WebP where each pose of the diver is
stamped onto the empty pool and older poses fade back, from the approach to
the entry splash; the trail keeps fading after the last pose, then loops.

Pure function of a local proxy file. Bounded: two streamed ffmpeg decodes
(analysis, then the picked frames only); memory holds blob coordinates,
BG_SAMPLES frames and the picked poses, never the clip. Raises Unfit when the
clip is not a fit (moving camera, no dive found, too long); the caller then
falls back to plain slow stills.
"""
from collections import deque
import subprocess
import threading

ANALYSIS_FPS = 30
MAX_SECONDS = 90          # longer proxies are sessions, not single dives
MAX_POSES = 24
BG_SAMPLES = 24
DECAY = .93               # trail opacity kept per new pose: the approach is still faint at entry
TAIL = (.62, .62, .62, .55, .45, .3)  # the trail keeps fading after the last pose
POSE_MS, INTRO_MS, TAIL_MS, EMPTY_MS = 140, 450, 110, 300
CELL = 2                  # tile px per labeling cell
GATE = 40                 # px a track may deviate from its predicted position per frame
POSE_STEP = 24            # px the diver must travel before the next pose is stamped
APPROACH_S = 3.0          # walk + hurdle shown before the tracked takeoff
APPROACH_STEP_S = .4
BORDER = 16               # px: a track ending this close to an edge left the frame


class Unfit(Exception):
    """Clip has no shared background or no detectable dive."""


def tile_size(width, height):
    """Tile size inside 360x720, aspect kept, multiples of 4."""
    scale = min(1.0, 360 / width, 720 / height)
    return max(4, int(width * scale) // 4 * 4), max(4, int(height * scale) // 4 * 4)


def _probe(path, run):
    out = run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
               'stream=width,height:format=duration', '-of', 'default=nw=1', str(path)],
              15, capture_output=True, text=True).stdout
    values = dict(line.split('=', 1) for line in out.splitlines() if '=' in line)
    try:
        return int(values['width']), int(values['height']), float(values.get('duration') or 0)
    except (KeyError, ValueError):
        raise Unfit('unreadable') from None


def _stream(path, w, h, vf, deadline, cap):
    """Yield raw RGB frames from ffmpeg without holding the clip in memory.

    A watchdog kills ffmpeg when the time limit passes, so a stalled decode
    cannot block a read past the tick deadline; the read then returns short
    and the expiry is raised with _run_bounded's contract.
    """
    from app.services.animated_visuals import BudgetExceeded, _timeout
    timeout = _timeout(deadline, cap)
    proc = subprocess.Popen(['nice', '-n', '15', 'ffmpeg', '-v', 'error', '-nostdin',
        '-threads', '1', '-filter_threads', '1', '-i', str(path), '-an', '-vf', vf,
        '-fps_mode', 'passthrough', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    expired = threading.Event()

    def stop():
        expired.set()
        proc.kill()

    watchdog = threading.Timer(timeout, stop)
    watchdog.daemon = True
    watchdog.start()
    size = w * h * 3
    try:
        while True:
            chunk = proc.stdout.read(size)
            if expired.is_set():
                # Same contract as _run_bounded: tick budget -> retry later; cap -> stuck proxy.
                raise BudgetExceeded() if timeout < cap else subprocess.TimeoutExpired('ffmpeg', cap)
            if len(chunk) < size:
                break
            yield chunk
    finally:
        watchdog.cancel()
        proc.kill()
        proc.wait()


def _components(active, cols, rows):
    """8-connected components of a sparse cell set -> [(cx, cy, cells, (x0, y0, x1, y1))] in px."""
    seen, found = set(), []
    for start in active:
        if start in seen:
            continue
        seen.add(start)
        queue, xs, ys = deque([start]), [], []
        while queue:
            c = queue.popleft()
            x, y = c % cols, c // cols
            xs.append(x)
            ys.append(y)
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    nx, ny = x + dx, y + dy
                    n = ny * cols + nx
                    if 0 <= nx < cols and 0 <= ny < rows and n in active and n not in seen:
                        seen.add(n)
                        queue.append(n)
        found.append(((sum(xs) / len(xs) + .5) * CELL, (sum(ys) / len(ys) + .5) * CELL, len(xs),
                      (min(xs) * CELL, min(ys) * CELL, (max(xs) + 1) * CELL, (max(ys) + 1) * CELL)))
    return found


def _grow(mask, size, op):
    """Square binary dilation (op=np.logical_or) / erosion (np.logical_and), separable."""
    import numpy as np
    r = size // 2
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (r, r)
        padded = np.pad(mask, pad, constant_values=op is np.logical_and)
        out = mask.copy()
        n = mask.shape[axis]
        for k in range(2 * r + 1):
            if k != r:
                op(out, padded.take(range(k, k + n), axis=axis), out=out)
        mask = out
    return mask


def clean(mask, open_size, close_size):
    """Binary opening then closing: drop specks and ripples, fill the body."""
    import numpy as np
    mask = _grow(_grow(mask, open_size, np.logical_and), open_size, np.logical_or)
    return _grow(_grow(mask, close_size, np.logical_or), close_size, np.logical_and)


def moving_blobs(older, cur):
    """Fast-moving regions over two analysis frames (uint8 gray arrays)."""
    import numpy as np
    mask = clean(np.abs(cur.astype(np.int16) - older) > 28, 3, 7)
    rows, cols = mask.shape[0] // CELL, mask.shape[1] // CELL
    grid = mask[:rows * CELL, :cols * CELL].reshape(rows, CELL, cols, CELL).mean(axis=(1, 3)) > .5
    active = set(np.flatnonzero(grid).tolist())
    return [b for b in _components(active, cols, rows) if b[2] * CELL * CELL >= 40]


def _tracklets(per_frame):
    active, done = [], []
    for t, blobs in enumerate(per_frame):
        used = set()
        for tr in active:
            t1, x1, y1, _ = tr['pts'][-1]
            vx, vy = tr['v']
            px, py = x1 + vx * (t - t1), y1 + vy * (t - t1)
            best, best_d = None, GATE
            for i, b in enumerate(blobs):
                d = ((b[0] - px) ** 2 + (b[1] - py) ** 2) ** .5
                if i not in used and d < best_d:
                    best, best_d = i, d
            if best is not None:
                used.add(best)
                b = blobs[best]
                tr['v'] = ((b[0] - x1) / (t - t1), (b[1] - y1) / (t - t1))
                tr['pts'].append((t, b[0], b[1], b[3]))
        for tr in [tr for tr in active if t - tr['pts'][-1][0] > 3]:
            active.remove(tr)
            done.append(tr)
        active += [{'pts': [(t, b[0], b[1], b[3])], 'v': (0.0, 0.0)}
                   for i, b in enumerate(blobs) if i not in used]
    return done + active


def find_dive(per_frame, width, height):
    """(lo, hi, {t: point}): the dive is the track falling furthest from apex to entry.

    Entry is the track's lowest point after its apex: ripples that keep a
    track alive after the splash neither shorten the fall nor extend the
    window. A lowest point on the left, right or bottom border is someone
    leaving the frame, not an entry. Tracks broken near the board or the apex
    are stitched back. Tracking usually starts at takeoff, so the window opens
    APPROACH_S earlier (the walk and hurdle, stamped from background
    subtraction near the track's first point) and ends half a second after
    entry (the splash).
    """
    tracks = _tracklets(per_frame)
    best, fall, margin = None, height * .08, BORDER
    for tr in tracks:
        pts = tr['pts']
        if len(pts) < .4 * ANALYSIS_FPS:
            continue
        ys = [p[2] for p in pts]
        apex = ys.index(min(ys))
        low = apex + ys[apex:].index(max(ys[apex:]))
        _, x, y, _ = pts[low]
        if not (margin <= x <= width - margin and y <= height - margin):
            continue
        if ys[low] - ys[apex] > fall:
            best, fall = pts[:low + 1], ys[low] - ys[apex]
    if best is None:
        raise Unfit('no dive')
    tracks = [tr for tr in tracks if tr['pts'][0] is not best[0]]
    pts = list(best)
    pool = [tr for tr in tracks if len(tr['pts']) >= 3]
    while True:
        t0, x0, y0, _ = pts[0]
        prev = [tr for tr in pool if 0 < t0 - tr['pts'][-1][0] <= 5
                and ((tr['pts'][-1][1] - x0) ** 2 + (tr['pts'][-1][2] - y0) ** 2) ** .5 < 70]
        if not prev:
            break
        tr = max(prev, key=lambda tr: len(tr['pts']))
        pool.remove(tr)
        pts = tr['pts'] + pts
    entry = pts[-1][0]
    lo = max(0, pts[0][0] - int(APPROACH_S * ANALYSIS_FPS))
    hi = min(len(per_frame) - 1, entry + ANALYSIS_FPS // 2)
    return lo, hi, {p[0]: p for p in pts}


def _even(items, n):
    if len(items) <= n:
        return items
    return [items[round(i * (len(items) - 1) / (n - 1))] for i in range(n)] if n > 1 else items[-1:]


def pick_poses(lo, hi, track):
    """Approach every APPROACH_STEP_S; the tracked dive by distance travelled.

    Flight gets dense poses, the board sparse ones; when over MAX_POSES the
    approach yields first, so the flight is never thinned for the walk.
    """
    first = min(track)
    step = int(APPROACH_STEP_S * ANALYSIS_FPS)
    approach = list(range(lo, first, step))
    dive, last = [], None
    for t in range(first, hi + 1):
        p = track.get(t)
        if last is None:
            take = True
        elif p and last[1]:
            take = ((p[1] - last[1][1]) ** 2 + (p[2] - last[1][2]) ** 2) ** .5 >= POSE_STEP
        else:
            take = t - last[0] >= ANALYSIS_FPS // 3
        if take:
            dive.append(t)
            last = (t, p)
    dive = _even(dive, MAX_POSES - min(len(approach), MAX_POSES // 4))
    return _even(approach, MAX_POSES - len(dive)) + dive


def _box_mask(shape, box, pad):
    import numpy as np
    x0, y0, x1, y1 = box
    px, py = (x1 - x0) * pad + 8, (y1 - y0) * pad + 8
    keep = np.zeros(shape, bool)
    keep[max(0, int(y0 - py)):int(y1 + py), max(0, int(x0 - px)):int(x1 + px)] = True
    return keep


def _nearest_body(solid, anchor, reach):
    """Box of the moving-vs-background blob nearest the anchor, or None (bystanders are further)."""
    import numpy as np
    rows, cols = solid.shape[0] // CELL, solid.shape[1] // CELL
    grid = solid[:rows * CELL, :cols * CELL].reshape(rows, CELL, cols, CELL).mean(axis=(1, 3)) > .5
    best, best_d = None, reach
    for cx, cy, cells, box in _components(set(np.flatnonzero(grid).tolist()), cols, rows):
        if cells * CELL * CELL < 40:
            continue
        dx = max(box[0] - anchor[0], 0, anchor[0] - box[2])
        dy = max(box[1] - anchor[1], 0, anchor[1] - box[3])
        if (dx * dx + dy * dy) ** .5 < best_d:
            best, best_d = box, (dx * dx + dy * dy) ** .5
    return best


def render(path, deadline, run):
    """[(PIL image, ms)] for one proxy, or raise Unfit."""
    import numpy as np
    from PIL import Image, ImageFilter
    width, height, duration = _probe(path, run)
    if not 1.5 <= duration <= MAX_SECONDS:
        raise Unfit('duration')
    w, h = tile_size(width, height)
    every = max(1, int(duration * ANALYSIS_FPS) // BG_SAMPLES)
    samples, per_frame, grays = [], [], deque(maxlen=3)
    vf = f'fps={ANALYSIS_FPS},scale={w}:{h}'
    for i, raw in enumerate(_stream(path, w, h, vf, deadline, 60)):
        grays.append(np.asarray(Image.frombytes('RGB', (w, h), raw).convert('L')))
        per_frame.append(moving_blobs(grays[0], grays[-1]) if len(grays) == 3 else [])
        if i % every == 0 and len(samples) < BG_SAMPLES:
            samples.append(np.frombuffer(raw, np.uint8).reshape(h, w, 3))
    if len(samples) < 6:
        raise Unfit('too short')
    stack = np.stack(samples)
    bg = np.median(stack, axis=0).astype(np.int16)
    moved = np.median([np.mean(np.abs(s.astype(np.int16) - bg).sum(-1) > 60) for s in stack])
    del stack, samples
    if moved > .25:  # camera moved: no shared background to stamp on
        raise Unfit('moving camera')
    lo, hi, track = find_dive(per_frame, w, h)
    picks = pick_poses(lo, hi, track)
    if len(picks) < 4:
        raise Unfit('too few poses')
    wanted = '+'.join(f'eq(n\\,{t})' for t in picks)
    poses = [Image.frombytes('RGB', (w, h), raw) for raw in _stream(
        path, w, h, f"fps={ANALYSIS_FPS},select='{wanted}',scale={w}:{h}", deadline, 60)]
    if len(poses) != len(picks):
        raise Unfit(f'decoded {len(poses)}/{len(picks)} poses')
    base = Image.fromarray(bg.astype(np.uint8))
    canvas, out = base, [(poses[0], INTRO_MS)]
    anchor = track[min(track)][1:3]
    for t, pose in zip(picks, poses):
        diff = np.abs(np.asarray(pose, np.int16) - bg).sum(-1) > 70
        solid = _grow(_grow(diff, 3, np.logical_and), 7, np.logical_or)
        point = track.get(t)
        if point:  # stamp only the diver: the tracked blob's box, padded
            solid &= _box_mask(solid.shape, point[3], .6)
        else:  # approach: the body nearest where the dive track begins
            box = _nearest_body(solid, anchor, .3 * max(w, h))
            if box is None:
                continue
            solid &= _box_mask(solid.shape, box, .15)
        mask = Image.fromarray(solid.astype(np.uint8) * 255).filter(ImageFilter.GaussianBlur(1.5))
        canvas = Image.composite(pose, Image.blend(base, canvas, DECAY), mask)
        out.append((canvas, POSE_MS))
    for keep in TAIL:
        canvas = Image.blend(base, canvas, keep)
        out.append((canvas, TAIL_MS))
    out.append((base, EMPTY_MS))
    return out
