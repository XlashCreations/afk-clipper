"""Speaker-tracked reframing from wide (16:9) to a tall crop.

Like a human editor: the crop holds still within a camera shot (no wobbly auto-pan) and moves only
when the camera cuts or the person speaking changes. Inside each shot it finds faces, and if two
people can't both fit, it follows the one whose mouth is moving."""
from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

SAMPLE_FPS = 10
WIDTH = 640           # analysis size (fast)
WINDOW = 2.0          # seconds per speaker decision inside a long shot


def _frames(video: Path, start: float, end: float):
    """Yields (time, BGR frame) at SAMPLE_FPS between start and end, source time."""
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height", "-of", "csv=p=0", str(video)],
                           capture_output=True, text=True, check=True).stdout.strip().split(",")
    w, h = int(probe[0]), int(probe[1])
    hh = int(round(WIDTH * h / w / 2) * 2)
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-i", str(video), "-t", f"{end - start:.3f}",
           "-vf", f"fps={SAMPLE_FPS},scale={WIDTH}:{hh}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    size = WIDTH * hh * 3
    i = 0
    while True:
        buf = p.stdout.read(size)
        if len(buf) < size:
            break
        yield start + i / SAMPLE_FPS, np.frombuffer(buf, np.uint8).reshape(hh, WIDTH, 3)
        i += 1
    p.wait()


YUNET_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
             "face_detection_yunet_2023mar.onnx")


def _yunet_model() -> Path | None:
    """The YuNet face model (much better than Haar on side views and small faces). Downloaded once
    into state/, about 230 KB. None if it can't be had; Haar is used then."""
    from .config import STATE
    p = STATE / "face_detection_yunet_2023mar.onnx"
    if not p.exists():
        try:
            import urllib.request
            STATE.mkdir(parents=True, exist_ok=True)
            data = urllib.request.urlopen(YUNET_URL, timeout=20).read()
            if len(data) < 100_000:
                return None
            p.write_bytes(data)
        except Exception:
            return None
    return p


class Detector:
    def __init__(self, w: int, h: int):
        import cv2
        self.yunet = None
        m = _yunet_model()
        if m is not None:
            try:
                self.yunet = cv2.FaceDetectorYN.create(str(m), "", (w, h), 0.75, 0.3, 50)
            except Exception:
                self.yunet = None
        base = cv2.data.haarcascades
        self.front = cv2.CascadeClassifier(base + "haarcascade_frontalface_default.xml")
        self.profile = cv2.CascadeClassifier(base + "haarcascade_profileface.xml")

    def __call__(self, frame) -> list[tuple[float, float, float]]:
        """(center x, center y, width) of faces, as fractions of the frame."""
        import cv2
        H, W = frame.shape[:2]
        if self.yunet is not None:
            try:
                _, found = self.yunet.detect(frame)
                return [((x + w / 2) / W, (y + h / 2) / H, w / W) for x, y, w, h in
                        (f[:4] for f in (found if found is not None else [])) if h > H * 0.07]
            except Exception:
                self.yunet = None
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        mn = (max(24, int(H * 0.08)),) * 2
        found = list(self.front.detectMultiScale(gray, 1.1, 6, minSize=mn))
        if not found:
            found = list(self.profile.detectMultiScale(gray, 1.1, 6, minSize=mn))
            found += [(W - x - w, y, w, h) for x, y, w, h in
                      self.profile.detectMultiScale(cv2.flip(gray, 1), 1.1, 6, minSize=mn)]
        return [((x + w / 2) / W, (y + h / 2) / H, w / W) for x, y, w, h in found]


def analyse(video: Path, start: float, end: float) -> list[dict]:
    """Per sample: time, faces (with mouth motion) and whether a camera cut happened just before it."""
    import cv2
    det = None
    samples, prev_hist, prev_gray = [], None, None
    for i, (t, frame) in enumerate(_frames(video, start, end)):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        hist = cv2.calcHist([cv2.resize(frame, (64, 36))], [0, 1, 2], None, [8, 8, 8], [0, 256] * 3)
        cv2.normalize(hist, hist)
        cut = prev_hist is not None and cv2.compareHist(prev_hist, hist, cv2.HISTCMP_CORREL) < 0.6
        faces = []
        if det is None:
            det = Detector(frame.shape[1], frame.shape[0])
        if i % 2 == 0 or cut:
            for cx, cy, fw in det(frame):
                motion = 0.0
                if prev_gray is not None and not cut:
                    H, W = gray.shape
                    x0, x1 = int((cx - fw * 0.3) * W), int((cx + fw * 0.3) * W)
                    y0, y1 = int((cy + fw * 0.15 * W / H) * H), int((cy + fw * 0.55 * W / H) * H)
                    if x1 > x0 and y1 > y0:
                        a = gray[max(0, y0):y1, max(0, x0):x1].astype(np.int16)
                        b = prev_gray[max(0, y0):y1, max(0, x0):x1].astype(np.int16)
                        motion = float(np.abs(a - b).mean()) if a.size else 0.0
                faces.append({"x": cx, "y": cy, "w": fw, "m": motion})
        samples.append({"t": t, "cut": cut, "faces": faces})
        prev_hist, prev_gray = hist, gray
    return samples


def _choose(faces: list[dict], crop_frac: float) -> tuple[float, float] | None:
    """Where to centre the crop for a group of face detections (fractions of frame width/height)."""
    if not faces:
        return None
    clusters: list[list[dict]] = []
    for f in sorted(faces, key=lambda f: f["x"]):
        if clusters and abs(f["x"] - np.median([g["x"] for g in clusters[-1]])) < 0.1:
            clusters[-1].append(f)
        else:
            clusters.append([f])
    # ignore one-off false detections
    real = [c for c in clusters if len(c) >= max(2, 0.25 * max(len(k) for k in clusters))] or clusters
    xs = [float(np.median([f["x"] for f in c])) for c in real]
    ys = [float(np.median([f["y"] for f in c])) for c in real]
    ws = [float(np.median([f["w"] for f in c])) for c in real]
    span = (max(x + w / 2 for x, w in zip(xs, ws)) - min(x - w / 2 for x, w in zip(xs, ws)))
    if len(real) > 1 and span < crop_frac * 0.85:
        return (min(xs) + max(xs)) / 2, float(np.mean(ys))      # everyone fits: frame them together
    score = [len(c) * w * (1 + 2 * float(np.mean([f["m"] for f in c])) / (1 + max(
        float(np.mean([f["m"] for f in k])) for k in real))) for c, w in zip(real, ws)]
    k = int(np.argmax(score))
    return xs[k], ys[k]


def plan(samples: list[dict], crop_frac: float) -> list[tuple[float, float, float]]:
    """[(source time, centre x, centre y)] - the crop centre from that time on. Changes only on camera
    cuts, or between WINDOW-long chunks of a long shot when the speaker clearly changes."""
    if not samples:
        return []
    shots, cur = [], [samples[0]]
    for s in samples[1:]:
        if s["cut"]:
            shots.append(cur)
            cur = []
        cur.append(s)
    shots.append(cur)
    out: list[tuple[float, float, float]] = []
    last = (0.5, 0.4)
    for shot in shots:
        dur = shot[-1]["t"] - shot[0]["t"]
        whole = _choose([f for s in shot for f in s["faces"]], crop_frac)
        if whole is None:
            # no face (product close-up, wide room): hold the last position if short, else centre
            pos = last if dur < 1.0 else (0.5, 0.4)
            out.append((shot[0]["t"], *pos))
            continue
        n = max(1, int(dur // WINDOW))
        parts = [shot[i * len(shot) // n:(i + 1) * len(shot) // n] for i in range(n)]
        picks = [(_choose([f for s in p for f in s["faces"]], crop_frac) or whole) for p in parts]
        # a speaker change has to hold for two windows, so the crop doesn't ping-pong
        for i, (p, pos) in enumerate(zip(parts, picks)):
            if i and abs(pos[0] - out[-1][1]) < 0.08:
                continue
            if 0 < i < len(picks) - 1 and abs(picks[i + 1][0] - pos[0]) > 0.08:
                continue
            out.append((p[0]["t"], *pos))
        last = (out[-1][1], out[-1][2])
    return out
