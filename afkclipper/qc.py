"""Automatic quality check after every render (config [edit] qc = true).

Looks at the finished vertical.mp4:
  * black stretches (ffmpeg blackdetect) and frozen stretches (freezedetect)
  * blur: sharpness (variance of the Laplacian) of the gameplay area
  * the facecam strip (y 0-500 in the FNCS style): one steady real face in most sampled frames, not cut off
main._render_vertical uses the result: a bad cam strip -> re-render full-screen gameplay; too blurry -> re-render
without the punch zoom / extra game zoom; black or frozen footage comes from the stream itself, so it is recorded
in meta["qc"] and shown on the review page instead (a re-render can't fix it, and the action is never cut short).
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

CAM_H = 500
BLUR_MIN = 60.0          # gameplay Laplacian variance below this looks soft on a phone (clips here: median ~400)


def _black_freeze(video: Path) -> tuple[float, float]:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(video), "-vf",
                        "blackdetect=d=0.4:pix_th=0.08,freezedetect=n=-60dB:d=1.5", "-an", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=300).stderr
    black = sum(float(x) for x in re.findall(r"black_duration:([\d.]+)", r))
    freeze = sum(float(x) for x in re.findall(r"freeze_duration: ([\d.]+)", r))
    return round(black, 2), round(freeze, 2)


def _frames(video: Path, n: int = 6):
    import cv2
    cap = cv2.VideoCapture(str(video))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    out = []
    for k in range(n if total else 0):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (k + 0.5) / n))
        ok, f = cap.read()
        if ok:
            out.append(f)
    cap.release()
    return out


def cam_ok(strips, expect_x: float | None = None) -> tuple[bool, str]:
    """One steady real face in the cam strips: seen in at least half of them, not touching the strip's edges,
    and staying in about the same place (a game character's face jumps around)."""
    import cv2
    front = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    side = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_profileface.xml")
    found, cut, xs = 0, 0, []
    for s in strips:
        g = cv2.equalizeHist(cv2.cvtColor(s, cv2.COLOR_BGR2GRAY))
        boxes = list(front.detectMultiScale(g, 1.1, 5, minSize=(60, 60))) + \
            list(side.detectMultiScale(g, 1.1, 5, minSize=(60, 60)))
        if not boxes:
            continue
        x, y, w, h = max(boxes, key=lambda b: b[2] * b[3])
        found += 1
        xs.append(x + w / 2)
        if y < 6 or y + h > s.shape[0] - 6:
            cut += 1
    if found < max(2, len(strips) // 2):
        return False, f"no steady face in the cam strip ({found}/{len(strips)} frames)"
    if cut > found // 2:
        return False, "the head is cut off at the top or bottom of the cam strip"
    if max(xs) - min(xs) > strips[0].shape[1] * 0.35:
        return False, "the face in the cam strip moves around (a game character, not the webcam)"
    if expect_x is not None:                 # where the streamer's known webcam box puts the face in the strip
        mid = sorted(xs)[len(xs) // 2] / strips[0].shape[1]
        if abs(mid - expect_x) > 0.25:
            return False, f"the face in the cam strip isn't where the streamer's webcam is ({mid:.2f} vs {expect_x:.2f})"
    return True, ""


def check(video: Path, cam_strip: bool, expect_x: float | None = None) -> dict:
    """{"ok": bool, "issues": [...], "fix": "cam" | "blur" | None, "black": s, "freeze": s, "sharp": n}"""
    import cv2
    import statistics
    out = {"ok": True, "issues": [], "fix": None}
    try:
        out["black"], out["freeze"] = _black_freeze(video)
    except Exception:
        out["black"] = out["freeze"] = 0.0
    if out["black"] >= 0.5:
        out["issues"].append(f"{out['black']} s of black screen (from the stream)")
    if out["freeze"] >= 1.5:
        out["issues"].append(f"{out['freeze']} s frozen picture (from the stream)")
    frames = _frames(video)
    if frames:
        y0 = CAM_H + 20 if cam_strip else 300
        out["sharp"] = round(statistics.median(
            float(cv2.Laplacian(cv2.cvtColor(f[y0:1880], cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()) for f in frames), 1)
        if out["sharp"] < BLUR_MIN:
            out["issues"].append(f"gameplay looks blurry (sharpness {out['sharp']})")
            out["fix"] = "blur"
        if cam_strip:
            ok, why = cam_ok([f[:CAM_H] for f in frames], expect_x)
            if not ok:
                out["issues"].append(why)
                out["fix"] = "cam"            # the cam problem wins: re-render as full-screen gameplay
    out["ok"] = not out["issues"]
    return out
