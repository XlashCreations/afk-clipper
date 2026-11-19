"""How loud the stream is, as a second hype signal next to chat.

* levels(): loudness every half second of a video file (ffmpeg, no extra packages).
* loudest_point(): inside a clip, finds the scream / explosion that chat is reacting to, so the zoom
  and sound effect land on it instead of on a guess.
* LoudnessWatch: live, keeps each recorded stream's normal loudness for the last 5 minutes and flags
  sudden jumps (the streamer yelling, a huge explosion). A jump becomes a clip when chat also reacts,
  or on its own when it's extreme.
"""
from __future__ import annotations

import re
import statistics
import subprocess
from collections import deque
from pathlib import Path

STEP = 0.5          # seconds per loudness sample
SILENCE = -60.0


def levels(path: Path, step: float = STEP) -> list[float]:
    """RMS loudness in dB for every `step` seconds of audio. Empty if there is no audio track."""
    n = int(16000 * step)
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-ac", "1",
           "-af", f"aresample=16000,asetnsamples=n={n}:p=0,astats=metadata=1:reset=1,"
                  "ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
           "-f", "null", "-"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=120).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    vals = []
    for m in re.finditer(r"RMS_level=(\S+)", out):
        try:
            v = float(m.group(1))
        except ValueError:
            v = SILENCE
        vals.append(max(SILENCE, v) if v == v else SILENCE)   # -inf / nan -> silence
    return vals


def _smooth(vals: list[float], k: int = 2) -> list[float]:
    return [statistics.fmean(vals[max(0, i - k + 1):i + 1]) for i in range(len(vals))]


def loudest_point(vals: list[float], lo: float, hi: float, min_jump: float = 6.0,
                  step: float = STEP) -> float | None:
    """Time (seconds into the clip) of the loudest moment between lo and hi, if it stands out from the
    clip's typical loudness by at least `min_jump` dB. None when nothing clearly stands out."""
    if len(vals) < 4:
        return None
    sm = _smooth(vals)
    typical = statistics.median(vals)
    idx = [i for i in range(len(sm)) if lo <= i * step <= hi]
    if not idx:
        return None
    best = max(idx, key=lambda i: sm[i])
    if sm[best] - typical < min_jump:
        return None
    return best * step


class LoudnessWatch:
    """Rolling loudness baseline for one live stream."""

    def __init__(self, baseline_seconds: float = 300, threshold: float = 4.0, min_db: float = -40.0,
                 min_jump: float = 8.0, sustain: float = 1.0, cooldown: float = 45, step: float = STEP):
        self.baseline_seconds, self.threshold, self.min_db = baseline_seconds, threshold, min_db
        self.min_jump, self.sustain, self.cooldown, self.step = min_jump, sustain, cooldown, step
        self.samples: deque[tuple[float, float]] = deque()
        self._run_start = None
        self._last_spike = -1e18

    def z(self, db: float) -> tuple[float, float]:
        """(z-score, dB above typical) for a level against the baseline."""
        base = [v for _, v in self.samples]
        if len(base) < 60:          # need ~30 s of audio first
            return 0.0, 0.0
        med = statistics.median(base)
        mad = statistics.median(abs(v - med) for v in base) * 1.4826
        return (db - med) / max(mad, 2.0), db - med

    def add(self, ts: float, db: float) -> tuple[float, float, float] | None:
        """Feed one sample. Returns (spike_time, z, dB jump) when a loud moment starts."""
        z, jump = self.z(db)
        self.samples.append((ts, db))
        while self.samples and self.samples[0][0] < ts - self.baseline_seconds:
            self.samples.popleft()
        loud = z >= self.threshold and jump >= self.min_jump and db >= self.min_db
        if not loud:
            self._run_start = None
            return None
        if self._run_start is None:
            self._run_start = (ts, z, jump)
        start, z0, j0 = self._run_start
        if ts - start + self.step >= self.sustain and start - self._last_spike >= self.cooldown:
            self._last_spike = start
            return start, round(max(z, z0), 1), round(max(jump, j0), 1)
        return None
