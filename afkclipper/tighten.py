"""Tighten a clip so viewers don't scroll away.

* Opens on activity: skips a quiet, still lead-in so the first frame already has something happening.
* Cuts dead air: removes stretches where the audio is quiet AND the picture barely moves
  (loading screens, walking around in silence). Short jump cuts are normal in short-form edits.

The moment chat reacted to (the "action") is always protected and never cut.
"""
from __future__ import annotations

import re
import statistics
import subprocess
from pathlib import Path

from .audio import STEP, levels
from .cutter import ENC_MID as ENC, _run


def motion(path: Path, step: float = STEP) -> list[float]:
    """How much the picture changes, every `step` seconds (average pixel difference between frames)."""
    fps = 1 / step
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-an",
           "-vf", f"fps={fps:g},scale=160:-2,format=gray,tblend=all_mode=difference,signalstats,"
                  "metadata=print:key=lavfi.signalstats.YAVG:file=-",
           "-f", "null", "-"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=180).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [float(m.group(1)) for m in re.finditer(r"YAVG=(\S+)", out)]


def plan(audio: list[float], move: list[float], duration: float, action: float | None,
         step: float = STEP, min_dead: float = 2.0, margin: float = 0.4, quiet_db: float = 6.0,
         still: float = 0.5, open_on_activity: bool = True, max_open_skip: float = 12.0,
         protect_before: float = 4.0, protect_after: float = 4.0,
         protect: tuple[float, float] | None = None) -> list[tuple[float, float]]:
    """Returns the parts to keep, as [(start, end), ...] in seconds. `protect` is a stretch that must
    never be cut (the trigger -> reaction story); by default a few seconds around the action."""
    n = min(len(audio), len(move))
    if n < 6:
        return [(0.0, duration)]
    a_med = statistics.median(audio[:n])
    m_med = statistics.median(move[:n]) or 0.01

    def dead(i):
        return audio[i] < a_med - quiet_db and move[i] < m_med * still

    def active(i):
        return audio[i] >= a_med or move[i] >= m_med

    if protect is not None:
        protected = protect
    else:
        protected = (action - protect_before, action + protect_after) if action is not None else (-1, -1)
    cuts = []
    # 1. open on activity
    if open_on_activity:
        limit = min(max_open_skip, protected[0] if protected[0] >= 0 else max_open_skip)
        first = next((i for i in range(n) if active(i) and not dead(i)), 0)
        skip = max(0.0, min(first * step - 0.2, limit))
        if skip >= 1.0:
            cuts.append((0.0, skip))
    # 2. dead stretches
    i = 0
    while i < n:
        if not dead(i):
            i += 1
            continue
        j = i
        while j < n and dead(j):
            j += 1
        s, e = i * step + margin, j * step - margin
        if e - s >= min_dead - 2 * margin and not (s < protected[1] and e > protected[0]):
            cuts.append((s, min(e, duration)))
        i = j
    cuts.sort()
    keep, t = [], 0.0
    for s, e in cuts:
        if s > t:
            keep.append((t, s))
        t = max(t, e)
    if duration - t > 0.3:
        keep.append((t, duration))
    if sum(e - s for s, e in keep) < 6:      # never boil a clip down to almost nothing
        return [(0.0, duration)]
    return keep


def remap(t: float | None, keep: list[tuple[float, float]]) -> float | None:
    """Where an original time ends up after the cuts (None if it was cut out)."""
    if t is None:
        return None
    out = 0.0
    for s, e in keep:
        if s <= t <= e:
            return out + (t - s)
        out += e - s
    return None


def apply(horizontal: Path, keep: list[tuple[float, float]]) -> Path:
    """Re-cuts horizontal.mp4 in place, keeping only `keep`."""
    parts, labels = [], ""
    for k, (s, e) in enumerate(keep):
        parts.append(f"[0:v]trim={s:.3f}:{e:.3f},setpts=PTS-STARTPTS[v{k}];"
                     f"[0:a]atrim={s:.3f}:{e:.3f},asetpts=PTS-STARTPTS[a{k}]")
        labels += f"[v{k}][a{k}]"
    graph = ";".join(parts) + f";{labels}concat=n={len(keep)}:v=1:a=1[v][a]"
    tmp = horizontal.with_name("tight.mp4")
    _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(horizontal), "-filter_complex", graph,
          "-map", "[v]", "-map", "[a]", *ENC, str(tmp)])
    tmp.replace(horizontal)
    return horizontal


def find_trigger(audio: list[float], move: list[float], lo: float, hi: float, step: float = STEP,
                 jump: float = 2.5, db_jump: float = 6.0) -> float | None:
    """The first sudden event (a big change on screen or a sudden sound) between lo and hi seconds.
    Used to find what caused the reaction: the snipe, the crash, the jump scare, which often comes
    several seconds before the streamer and chat react."""
    n = min(len(audio), len(move))
    if n < 6:
        return None
    m_med = statistics.median(move[:n]) or 0.01
    a_med = statistics.median(audio[:n])
    for i in range(max(1, int(lo / step)), min(n, int(hi / step) + 1)):
        if move[i] >= m_med * jump and move[i] >= move[i - 1] * 1.5:
            return i * step
        if audio[i] - a_med >= db_jump and audio[i] - audio[i - 1] >= db_jump / 2:
            return i * step
    return None


def teaser_first(keep: list[tuple[float, float]], at: float, length: float = 1.5) -> list[tuple[float, float]]:
    """Cold open: show `length` seconds of the payoff first, then the clip from its start."""
    return [(max(0.0, at - length / 2), at + length / 2)] + keep


def tighten(horizontal: Path, action: float | None, duration: float, audio: list[float] | None = None,
            move: list[float] | None = None, teaser_at: float | None = None,
            **kw) -> tuple[list[tuple[float, float]], float]:
    """Analyse + cut. Returns (keep ranges, seconds removed). Leaves the file alone if nothing to cut
    or if it has no audio track."""
    audio = audio if audio is not None else levels(horizontal)
    if not audio:
        return [(0.0, duration)], 0.0
    keep = plan(audio, move if move is not None else motion(horizontal), duration, action, **kw)
    removed = duration - sum(e - s for s, e in keep)
    if teaser_at is not None:
        apply(horizontal, teaser_first(keep, teaser_at))
        return keep, removed
    if removed >= 1.0:
        apply(horizontal, keep)
        return keep, removed
    return [(0.0, duration)], 0.0


def reaction_end(audio: list[float], action: float, duration: float, step: float = STEP,
                 min_after: float = 4.0, max_after: float = 15.0, quiet_db: float = 3.0,
                 settle: float = 2.0, tail: float = 1.5, event_db: float = 6.0,
                 max_events: int = 2) -> tuple[float, str]:
    """Where the clip should end: shortly after the reaction dies down, not when chat stops talking.

    After the action, the end is `tail` seconds after the audio drops back near the clip's typical
    level (within `quiet_db`) and stays there for `settle` seconds. Never earlier than `min_after`
    and normally no later than `max_after` seconds after the action. A second loud event inside that
    window (a fight that keeps going) restarts the count from it, up to `max_events` events.
    Returns (end time, why) in the same timeline as `audio`."""
    if not audio:
        return min(duration, action + max_after), "no audio: capped after the action"
    sm = [statistics.fmean(audio[max(0, i - 1):i + 1]) for i in range(len(audio))]
    typical = statistics.median(audio)
    need = max(1, int(round(settle / step)))
    events, anchor, why = 1, action, ""
    while True:
        lo, hi = anchor + min_after, min(duration, anchor + max_after)
        i, run, end = int(lo / step), 0, None
        while i * step < hi and i < len(sm):
            if sm[i] <= typical + quiet_db:
                run += 1
                if run >= need:
                    end = (i - need + 1) * step + tail
                    break
            else:
                run = 0
            i += 1
        # a second loud event before the reaction settled = the moment keeps going
        # (only counts after the audio dipped once, so the first scream carrying on isn't a "new" event)
        nxt = None
        if events < max_events:
            stop = min(len(sm), int((end if end is not None else hi) / step) + 1)
            dip = next((j for j in range(int(lo / step), stop) if sm[j] <= typical + quiet_db), None)
            if dip is not None:
                nxt = next((j * step for j in range(dip + 1, stop) if sm[j] - typical >= event_db), None)
        if nxt is not None:
            events += 1
            anchor = nxt
            why = "second loud event at %.1fs; " % nxt
            continue
        if end is not None:
            return min(duration, max(end, anchor + min_after)), why + "reaction died down"
        return min(duration, hi), why + "capped %.0fs after the action" % max_after
