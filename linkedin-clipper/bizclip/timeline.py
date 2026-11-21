"""Tightening: keeps the words, drops dead air and filler, and maps every word to its time in the
finished clip. All times are seconds in the source video unless named `out`."""
from __future__ import annotations

import re

FPS = 30
FILLERS = {"um", "uh", "uhm", "umm", "erm", "er", "ah", "hmm", "mm", "mhm"}

KEEP_PAUSE = 0.40     # pauses up to this long stay as they are (natural rhythm)
PAD_BEFORE = 0.07     # keep a little air before a word after a cut
PAD_AFTER = 0.12      # and after (Whisper ends words a touch early)
MIN_SEG = 0.40


def norm(w: str) -> str:
    return re.sub(r"[^\w$%]", "", w.lower())


def snap(t: float) -> float:
    return round(t * FPS) / FPS


def clip_words(words: list[dict], start: float, end: float, slack: float = 0.9) -> list[dict]:
    """The words of the clip, on whole-sentence edges where possible. Picks are made from rough
    caption times, so within `slack` seconds the start moves to just after a full stop and the end
    to just after one; otherwise the nearest word wins."""
    if not words:
        return []
    near_s = [i for i, w in enumerate(words) if abs(w["s"] - start) <= slack]
    sentence_s = [i for i in near_s if i == 0 or words[i - 1]["w"][-1:] in ".?!"]
    if sentence_s:
        i0 = min(sentence_s, key=lambda i: abs(words[i]["s"] - start))
    else:
        i0 = min(range(len(words)), key=lambda i: abs(words[i]["s"] - start) + (0.2 if words[i]["s"] < start else 0))
    near_e = [i for i, w in enumerate(words) if abs(w["e"] - end) <= slack and i >= i0]
    sentence_e = [i for i in near_e if words[i]["w"][-1:] in ".?!"]
    if sentence_e:
        i1 = min(sentence_e, key=lambda i: abs(words[i]["e"] - end))
    else:
        i1 = min(range(i0, len(words)), key=lambda i: abs(words[i]["e"] - end))
    return words[i0:i1 + 1]


def segments(words: list[dict], cuts: list | None = None) -> list[tuple[float, float]]:
    """Source ranges to keep, in order. Fillers and words inside `cuts` are removed, long pauses shortened."""
    cuts = cuts or []
    keep = [(i, w) for i, w in enumerate(words)
            if norm(w["w"]) not in FILLERS and not any(a <= (w["s"] + w["e"]) / 2 <= b for a, b in cuts)]
    if not keep:
        return []
    segs: list[list[float]] = []
    prev_i, prev_e = -2, 0.0
    for i, w in keep:
        s, e = w["s"] - PAD_BEFORE, w["e"] + PAD_AFTER
        contiguous = i == prev_i + 1
        if segs and ((contiguous and w["s"] - prev_e <= KEEP_PAUSE) or s <= segs[-1][1]):
            segs[-1][1] = max(segs[-1][1], e)
        else:
            segs.append([s, e])
        prev_i, prev_e = i, w["e"]
    # very short pieces flicker: join them to a neighbour (keeping the pause)
    merged: list[list[float]] = []
    for s in segs:
        if merged and (s[1] - s[0] < MIN_SEG or merged[-1][1] - merged[-1][0] < MIN_SEG):
            merged[-1][1] = s[1]
        else:
            merged.append(s)
    out = []
    for s, e in merged:
        s, e = snap(max(0.0, s)), snap(e)
        if out and s < out[-1][1]:
            s = out[-1][1]
        if e - s >= 1 / FPS:
            out.append((s, e))
    return out


def to_out(segs: list[tuple[float, float]]):
    """A function mapping a source time to clip time (None when that moment was cut)."""
    starts, acc = [], 0.0
    for s, e in segs:
        starts.append(acc)
        acc += e - s

    def f(t: float, clamp: bool = False):
        for (s, e), o in zip(segs, starts):
            if s <= t <= e:
                return o + t - s
            if clamp and t < s:
                return o
        return acc if clamp else None
    return f


def out_words(words: list[dict], segs, cuts=None) -> list[dict]:
    """Words placed on the finished clip's timeline (cut words dropped)."""
    f = to_out(segs)
    res = []
    for w in words:
        if norm(w["w"]) in FILLERS or f((w["s"] + w["e"]) / 2) is None:
            continue
        s = f(w["s"]) if f(w["s"]) is not None else f(w["s"], clamp=True)
        e = f(w["e"]) if f(w["e"]) is not None else f(w["e"], clamp=True)
        res.append({"w": w["w"], "s": round(s, 3), "e": round(max(e, s + 0.05), 3)})
    return res


def length(segs) -> float:
    return sum(e - s for s, e in segs)
