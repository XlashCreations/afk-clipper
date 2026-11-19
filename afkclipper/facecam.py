"""Keep the streamer's head in frame.

The blur layout shows the gameplay bigger than the screen width and crops the sides, which can cut
off a facecam that sits near the left or right edge. Here we find the facecam (a face that stays in
the same place across the clip; game characters move, so one-off detections are ignored), then
choose the crop window, and if needed a smaller zoom ("fill"), so the whole head stays visible.

The facecam position is cached per channel in clips/<channel>/facecam.json and re-detected when two
clips in a row disagree with it.
"""
from __future__ import annotations

import json
import logging
import statistics
from pathlib import Path

log = logging.getLogger("facecam")
W = 1080                     # output width of the vertical video
SAFE_FILL = 1.2              # used when no face is found: a little bigger, little risk of cutting a cam
# the full-screen styles crop the middle of the stream for gameplay (a 16:9 frame -> ~43% of its width); a "face"
# whose centre is in that column is the game (a character), never the streamer's webcam
GAME_COL = (0.28, 0.72)


def in_game_column(box) -> bool:
    x, y, w, h = box
    return GAME_COL[0] <= x + w / 2 <= GAME_COL[1]


def _frames(video: Path, samples: int = 12, size=(320, 180)):
    """Small grey frames sampled across the clip (numpy arrays), [] without OpenCV."""
    try:
        import cv2
    except ImportError:
        return []
    cap = cv2.VideoCapture(str(video))
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    out = []
    for k in range(samples if n > 0 else 0):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * (k + 0.5) / samples))
        ok, frame = cap.read()
        if ok:
            out.append(cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), size).astype("float32"))
    cap.release()
    return out


def static_surround(frames, face, grow: float = 1.6) -> float | None:
    """How still the area around the face is over time (mean temporal std, 0-255) compared with the whole
    frame: a webcam's room stays put (low), a game character's surroundings move with the game (high).
    Returns the ratio surround / whole frame, or None without frames."""
    import numpy as np
    if len(frames) < 4:
        return None
    st = np.std(np.stack(frames), axis=0)
    h, w = st.shape
    x, y, fw, fh = face
    x0, x1 = int(max(0, x - grow * fw) * w), int(min(1, x + fw * (1 + grow)) * w)
    y0, y1 = int(max(0, y - grow * fh * 0.5) * h), int(min(1, y + fh * (1 + grow)) * h)
    ring = st[y0:y1, x0:x1].copy()
    fx0, fx1, fy0, fy1 = int(x * w) - x0, int((x + fw) * w) - x0, int(y * h) - y0, int((y + fh) * h) - y0
    ring[max(0, fy0):max(0, fy1), max(0, fx0):max(0, fx1)] = np.nan     # the face itself may move
    return float(np.nanmean(ring) / max(1e-3, float(np.mean(st))))


def overlay_edges(frames, face, grow: float = 2.5) -> float:
    """Persistent straight edges near the face (a webcam overlay's border stays in place while the game
    moves): strongest averaged column/row edge around the face relative to the frame's median edge."""
    import numpy as np
    if len(frames) < 4:
        return 0.0
    e = np.mean([np.abs(np.diff(f, axis=1))[:-1, :] + np.abs(np.diff(f, axis=0))[:, :-1] for f in frames], axis=0)
    h, w = e.shape
    x, y, fw, fh = face
    x0, x1 = int(max(0, x - grow * fw) * w), int(min(1, x + fw * (1 + grow)) * w)
    y0, y1 = int(max(0, y - grow * fh) * h), int(min(1, y + fh * (1 + grow)) * h)
    reg = e[y0:y1, x0:x1]
    if reg.size == 0:
        return 0.0
    best = max(float(reg.mean(axis=0).max()), float(reg.mean(axis=1).max()))
    return best / max(1e-3, float(np.median(e)))


def same_content(frames, cam, game, thr: float = 0.8) -> bool:
    """True when the cam strip and the gameplay crop would show the same picture (normalised correlation
    of the two crops, resized alike, over the sampled frames)."""
    import numpy as np
    try:
        import cv2
    except ImportError:
        return False
    if not frames:
        return False
    scores = []
    for f in frames:
        h, w = f.shape
        def crop(b):
            x, y, bw, bh = b
            c = f[int(y * h):int((y + bh) * h), int(x * w):int((x + bw) * w)]
            return cv2.resize(c, (48, 48)) if c.size else None
        a, b = crop(cam), crop(game)
        if a is None or b is None:
            continue
        a, b = a - a.mean(), b - b.mean()
        d = float(np.sqrt((a * a).sum() * (b * b).sum()))
        scores.append(float((a * b).sum() / d) if d else 1.0)
    return bool(scores) and float(np.median(scores)) >= thr


def _iou(a, b) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    union = aw * ah + bw * bh - inter
    return inter / union if union else 0.0


def detect_faces(video: Path, samples: int = 16) -> list[list[tuple]]:
    """Face boxes per sampled frame, as fractions of the frame (x, y, w, h). [] if OpenCV is missing.
    Frames are upscaled 2x (facecams are small in a 720p stream) and both the frontal and the
    side-profile detectors are used (streamers often look at a second monitor)."""
    try:
        import cv2
    except ImportError:
        log.info("OpenCV not installed: no facecam detection (pip install 'opencv-python-headless<5')")
        return []
    if not hasattr(cv2, "CascadeClassifier"):
        log.info("this OpenCV has no face detector (needs opencv-python-headless<5)")
        return []
    front = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    side = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_profileface.xml")
    cap = cv2.VideoCapture(str(video))
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    out = []
    if n <= 0:
        cap.release()
        return out
    for k in range(samples):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * (k + 0.5) / samples))
        ok, frame = cap.read()
        if not ok:
            continue
        h, w = frame.shape[:2]
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        big = cv2.equalizeHist(cv2.resize(gray, (w * 2, h * 2), interpolation=cv2.INTER_LINEAR))
        H2, W2 = big.shape[:2]
        kw = dict(scaleFactor=1.08, minNeighbors=5, minSize=(int(H2 * 0.04), int(H2 * 0.04)),
                  maxSize=(int(H2 * 0.45), int(H2 * 0.45)))
        boxes = list(front.detectMultiScale(big, **kw))
        boxes += list(side.detectMultiScale(big, **kw))
        flipped = cv2.flip(big, 1)                                 # profile detector only finds left-facing
        boxes += [(W2 - x - bw, y, bw, bh) for x, y, bw, bh in side.detectMultiScale(flipped, **kw)]
        # small webcam overlays sit at the sides: look there again at 3x (results in the 2x frame's units)
        for x0f, x1f in ((0.0, GAME_COL[0]), (GAME_COL[1], 1.0)):
            x0 = int(x0f * w)
            roi = cv2.equalizeHist(cv2.resize(gray[:, x0:int(x1f * w)], None, fx=3, fy=3))
            for det in (front, side):
                for x, y, bw, bh in det.detectMultiScale(roi, scaleFactor=1.06, minNeighbors=4,
                                                          minSize=(max(40, int(w * 0.035 * 3)),) * 2):
                    boxes.append((int((x0 + x / 3) * 2), int(y / 3 * 2), int(bw / 3 * 2), int(bh / 3 * 2)))
        ycc = cv2.cvtColor(frame, cv2.COLOR_BGR2YCrCb)
        keep = []
        for x, y, bw, bh in boxes:        # coordinates are in the 2x frame
            x0, y0 = int(x / 2 + bw * 0.15), int(y / 2 + bh * 0.2)
            roi = ycc[y0:y0 + max(1, int(bh * 0.3)), x0:x0 + max(1, int(bw * 0.35))]
            if roi.size == 0:
                continue
            cr, cb = roi[..., 1], roi[..., 2]
            skin = ((cr >= 133) & (cr <= 180) & (cb >= 77) & (cb <= 135)).mean()
            fx, fy, fw, fh = x / W2, y / H2, bw / W2, bh / H2
            on_edge = fx < 0.012 or fx + fw > 0.988 or fy < 0.012 or fy + fh > 0.988   # HUD icons hug the edge
            if skin >= 0.35 and not on_edge:   # a real face has skin in its middle; HUD icons / minimaps don't
                keep.append((fx, fy, fw, fh))
        out.append(keep)
    cap.release()
    return out


def stable_face(per_frame: list[list[tuple]], min_share: float = 0.4) -> tuple | None:
    """The face box that shows up in the same place in at least `min_share` of the frames (a facecam).
    Returns the median box, or None."""
    frames = [f for f in per_frame if f is not None]
    if not frames:
        return None
    need = max(3, int(len(frames) * min_share + 0.5)) if len(frames) >= 4 else len(frames)
    best, best_hits = None, 0
    for boxes in frames:
        for cand in boxes:
            hits = [next((b for b in other if _iou(cand, b) > 0.3), None) for other in frames]
            hits = [b for b in hits if b is not None]
            if len(hits) > best_hits:
                best, best_hits = hits, len(hits)
    if not best or best_hits < need:
        return None
    return tuple(round(statistics.median(b[i] for b in best), 4) for i in range(4))


def head_box(face: tuple) -> tuple:
    """Grow a face box to the whole head (hair, headset) plus some padding, clamped to the frame."""
    x, y, w, h = face
    x0, x1 = max(0.0, x - 0.55 * w), min(1.0, x + 1.55 * w)
    y0, y1 = max(0.0, y - 0.6 * h), min(1.0, y + 1.5 * h)
    return (round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4))


def framing(head: tuple | None, fill: float, out_w: int = W, pan: float = 0.0) -> tuple[float, int]:
    """(fill, crop x in pixels of the scaled frame) so `head` is fully visible. Lowers fill down to 1.0
    when the head can't fit by shifting alone. With no head: SAFE_FILL (or less), centred.
    pan (-1..1) moves the window left/right, but never so far that the head would be cut."""
    pan = max(-1.0, min(1.0, pan or 0.0))
    if head is None:
        f = min(fill, SAFE_FILL) if fill > SAFE_FILL and pan == 0 else max(1.0, fill)
        fg_w = 2 * round(out_w * f / 2)
        return f, int(round((fg_w - out_w) / 2 * (1 + pan)))
    hx0, hx1 = head[0], head[0] + head[2]
    f = max(1.0, fill)
    while True:
        fg_w = 2 * round(out_w * f / 2)
        centre = (fg_w - out_w) / 2 * (1 + pan)
        lo, hi = hx1 * fg_w - out_w, hx0 * fg_w      # crop x must be in [lo, hi] to show the head
        x = min(max(centre, lo), hi)
        x = min(max(x, 0), fg_w - out_w)
        if lo <= x <= hi or f <= 1.0:
            return round(f, 2), int(round(x))
        f = max(1.0, f - 0.05)


def is_webcam(frames, face) -> bool:
    """A real webcam: outside the gameplay column, and its surroundings stay still while the game moves
    (or it sits inside a persistent overlay border)."""
    if face is None or in_game_column(face):
        return False
    still = static_surround(frames, face)
    if still is None:
        return True                         # can't tell (no frames): trust the face detector + column rule
    # a webcam overlay's border stays put while the game moves; a calm, dark game scene can make the room
    # look busier than the game, so a strong persistent border is enough on its own
    return still < 0.55 or overlay_edges(frames, face) >= 6.0


def facecam_for(channel_dir: Path, video: Path) -> tuple[tuple | None, str]:
    """Facecam head box for this clip, using/updating the per-channel cache. Returns (box, how)."""
    frames = _frames(video)
    per = [[b for b in boxes if not in_game_column(b)] for boxes in detect_faces(video)]
    found = stable_face(per)
    if found is not None and not is_webcam(frames, found):
        log.info("face at %s moves with the game (not a webcam overlay): ignored", found)
        found = None
    cache = channel_dir / "facecam.json"
    cached = None
    try:
        cached = json.loads(cache.read_text())
    except (OSError, ValueError):
        pass
    if cached and cached.get("face") and in_game_column(tuple(cached["face"])):
        cached = None                           # an old cache that locked onto a game character
        try:
            cache.unlink()
        except OSError:
            pass
    if found is not None:
        if cached and cached.get("face") and _iou(found, tuple(cached["face"])) > 0.3:
            cached["disagree"] = 0
            cached["seen"] = cached.get("seen", 1) + 1      # the streamer's webcam box, confirmed by another clip
            _save(cache, cached)
            return head_box(tuple(cached["face"])), "facecam (cached, confirmed)"
        if cached and cached.get("face") and cached.get("disagree", 0) < 1:
            cached["disagree"] = cached.get("disagree", 0) + 1     # one odd clip: keep the cached cam
            _save(cache, cached)
            return head_box(tuple(cached["face"])), "facecam (cached; this clip disagreed once)"
        _save(cache, {"face": list(found), "disagree": 0, "seen": 1})
        return head_box(found), "facecam (detected)"
    if cached and cached.get("face"):
        return head_box(tuple(cached["face"])), "facecam (cached; not seen in this clip)"
    return None, "no facecam found"


def _save(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
    except OSError:
        pass
