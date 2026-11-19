"""Chat radar: reads many channels' chats at once (cheap, it's just text) and decides which
few streams are worth recording video for (expensive: bandwidth + CPU).

Heat = how fast NEW people are flooding into a chat compared with that chat's own normal.
"New" means someone who hasn't typed in this chat in the last 10 minutes. A sudden influx
of new chatters is a strong sign that something is happening, or that the stream is being
raided or shared around. Heat is roughly "how many standard deviations above normal" so a
big and a small streamer can be compared fairly.
"""
from __future__ import annotations

import math
import threading
from collections import deque

from .scoring import HypeScorer


class ChannelChat:
    def __init__(self, scorer: HypeScorer, memory_seconds=600, influx_window=60):
        self.scorer = scorer
        self.lock = threading.Lock()
        self.memory = memory_seconds
        self.window = influx_window
        self.last_seen: dict[str, float] = {}
        self.new_times: deque[float] = deque()
        self.influx_hist: deque[tuple[float, int]] = deque()   # (ts, new chatters in last window)
        self.heat = 0.0          # smoothed
        self.raw_heat = 0.0
        self.influx = 0
        self.started: float | None = None

    def add(self, ts: float, user: str, text: str):
        with self.lock:
            u = user.lower()
            prev = self.last_seen.get(u)
            if prev is None or ts - prev > self.memory:
                self.new_times.append(ts)
            self.last_seen[u] = ts
            self.scorer.add(ts, user, text)

    def tick(self, now: float):
        """Once a second. Returns a hype Moment or None, and updates heat."""
        with self.lock:
            if self.started is None:
                self.started = now
            moment = self.scorer.tick(now)
            while self.new_times and self.new_times[0] < now - self.window:
                self.new_times.popleft()
            if len(self.last_seen) > 50000 or int(now) % 60 == 0:
                self.last_seen = {u: t for u, t in self.last_seen.items() if now - t <= self.memory}
            self.influx = len(self.new_times)
            # baseline: average influx over the last 10 minutes, excluding the current window
            base = [v for t, v in self.influx_hist if t <= now - self.window]
            if now - self.started >= self.window * 2 and base:
                b = sum(base) / len(base)
                self.raw_heat = (self.influx - b) / math.sqrt(b + 5)
            else:
                self.raw_heat = 0.0
            self.heat = 0.9 * self.heat + 0.1 * self.raw_heat     # ~10 s smoothing
            self.influx_hist.append((now, self.influx))
            while self.influx_hist and self.influx_hist[0][0] < now - self.memory:
                self.influx_hist.popleft()
            return moment


def choose_recording(heat: dict[str, float], recording: dict[str, float], slots: int, pinned: list[str],
                     now: float, min_minutes: float = 5, margin: float = 1.5) -> list[str]:
    """Which channels get a recording slot.

    heat: channel -> current heat (only channels on the radar)
    recording: channel -> time it started recording
    Pinned channels always record. Other slots go to the hottest chats. A channel that is already
    recording keeps its slot for at least `min_minutes`, and is only replaced by one that is clearly
    hotter (by `margin`), so we don't flip back and forth.
    """
    keep = [c for c in pinned if c in heat or c in recording]
    free = max(0, slots - len(keep))
    current = sorted((c for c in recording if c not in keep and c in heat), key=lambda c: -heat[c])
    candidates = sorted((c for c in heat if c not in keep and c not in recording), key=lambda c: -heat[c])
    chosen = current[:free]
    for cand in candidates:
        if len(chosen) < free:
            chosen.append(cand)
            continue
        # try to replace the coolest replaceable channel
        replaceable = [c for c in chosen if c in recording and now - recording[c] >= min_minutes * 60]
        if not replaceable:
            break
        coolest = min(replaceable, key=lambda c: heat[c])
        if heat[cand] > heat[coolest] + margin:
            chosen[chosen.index(coolest)] = cand
        else:
            break
    return keep + chosen
