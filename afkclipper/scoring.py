"""Hype detection from chat.

Every second we look at the last few seconds of chat and measure three things:
  * rate     - messages per second
  * uniq     - how many different people are talking
  * cues     - reaction messages per second (LUL, KEKW, Pog, "???", "NO WAY" ...)

Each is compared with the channel's own recent normal (a rolling baseline), so a
big streamer with 50 msg/s and a small one with 1 msg/s are judged fairly.
The combined score is a weighted sum of the three z-scores. When it goes over
the threshold we follow it to its peak, then emit a Moment.

Separately, if several different viewers type "clip it" / "clip that" within a
short window, that triggers a clip on its own.
"""
from __future__ import annotations

import math
import re
import statistics
from collections import deque
from dataclasses import dataclass, field

DEFAULT_CUES = [
    "LUL", "LULW", "KEKW", "KEKL", "OMEGALUL", "LMAO", "LMFAO", "ICANT", "Pog", "PogU",
    "PogChamp", "POGGERS", "Pepega", "WTF", "HOLY", "NOWAY", "monkaS", "monkaW", "Clap",
    "EZ", "OMG", "Aware", "DIESOFCRINGE", "Kreygasm", "WAYTOODANK", "BRUH", "GIGACHAD",
    "LOL", "W", "L", "COPIUM", "Sadge", "PepeLaugh", "forsenCD", "D:",
    "NT", "GG", "BANG", "CLIPPED", "SHEESH", "WOW", "INSANE", "CRAZY", "OMFG", "RIP",
    "\U0001F480", "\U0001F62D", "\U0001F923",
]
# drawn-out reactions: noooo, yooooo, nahhh
STRETCH_CUE = re.compile(r"^(no{2,}|yo{2,}|nah{2,}|ay+o{2,})[!?.]*$", re.I)
# chat bots and alert bots never count
BOTS = {"nightbot", "streamelements", "fossabot", "moobot", "streamlabs", "wizebot", "sery_bot", "soundalerts"}
# chat reacting to a stream event, not to gameplay
EVENT_RE = re.compile(r"\b(gift(ed|ing)?|subs?|subscribed|resub|prime|raid(ed|ing)?|ads?|giveaway|gn|ggs)\b", re.I)
CLIP_RE = re.compile(r"\bclip+\s*(it|that|this|dat)\b|^\s*clip+\s*$", re.I)
PHRASE_CUES = ("no way", "oh my god", "what the", "holy shit", "lets go", "let's go", "lmao")


@dataclass
class Moment:
    peak_time: float          # seconds (wall clock for live, VOD offset for VODs)
    score: float
    reason: str
    stats: dict = field(default_factory=dict)
    sample_messages: list = field(default_factory=list)
    onset: float | None = None   # when chat first went over the threshold for this moment


def hype_span(warm_times, peak: float, gap: float = 8) -> tuple[float, float]:
    """The stretch of elevated chat around `peak`: (first, last) warm second, allowing short dips of
    up to `gap` seconds. `warm_times` are the seconds where the score was at least the sustain level."""
    ts = sorted(t for t in warm_times)
    first = last = peak
    for t in reversed([t for t in ts if t <= peak]):
        if first - t > gap:
            break
        first = t
    for t in (t for t in ts if t >= peak):
        if t - last > gap:
            break
        last = t
    return first, last


@dataclass
class _Msg:
    ts: float
    user: str
    text: str
    is_cue: bool
    is_clip: bool


class HypeScorer:
    def __init__(
        self,
        window: float = 10,
        baseline_seconds: float = 300,
        threshold: float = 3.0,
        min_rate: float = 0.3,
        cooldown: float = 45,
        peak_hold: float = 6,
        clip_votes: int = 3,
        clip_vote_window: float = 20,
        warmup: float = 60,
        weights=(0.45, 0.35, 0.20),
        cues=None,
        sustain: float = 0.5,
        min_cue_share: float = 0.25,
        min_chatters: int = 8,
    ):
        self.min_cue_share = min_cue_share
        self.min_chatters = min_chatters
        self.window = window
        self.baseline_seconds = baseline_seconds
        self.threshold = threshold
        self.min_rate = min_rate
        self.cooldown = cooldown
        self.peak_hold = peak_hold
        self.clip_votes = clip_votes
        self.clip_vote_window = clip_vote_window
        self.warmup = warmup
        self.w_rate, self.w_uniq, self.w_cue = weights
        self.cues = {c.lower() for c in (cues or DEFAULT_CUES)}
        self.sustain = sustain          # chat counts as "still hyped" above threshold * sustain
        self.warm: deque[float] = deque()   # seconds where chat was still hyped (last 10 minutes)
        self.scores: deque[tuple] = deque()  # (ts, score) for the last 10 minutes

        self.msgs: deque[_Msg] = deque()
        self.history: deque[tuple] = deque()   # (ts, rate, uniq, cue)
        self.first_ts: float | None = None
        self.last_trigger = -math.inf
        self._pending: Moment | None = None
        self._pending_first = 0.0
        self._pending_last_hot = 0.0
        self.last_stats: dict = {}

    # ------------------------------------------------------------------ input
    def is_cue(self, text: str) -> bool:
        low = text.lower()
        toks = [tok.strip("!?.,") for tok in low.split()]
        if any(t in self.cues for t in toks) or any(STRETCH_CUE.match(t) for t in toks):
            return True
        if text.count("?") >= 3 or text.count("!") >= 3:
            return True
        if any(p in low for p in PHRASE_CUES):
            return True
        letters = [c for c in text if c.isalpha()]
        return len(letters) >= 6 and all(c.isupper() for c in letters)   # SHOUTING

    @staticmethod
    def ignored(user: str, text: str) -> bool:
        """Bots, !commands, links and /me actions are not reactions."""
        t = text.strip().lstrip("\x01")
        return (user.lower() in BOTS or t.startswith("!") or "http" in t.lower()
                or t.startswith("ACTION "))

    def add(self, ts: float, user: str, text: str) -> None:
        if self.first_ts is None:
            self.first_ts = ts
        if self.ignored(user, text):
            return
        self.msgs.append(_Msg(ts, user.lower(), text, self.is_cue(text), bool(CLIP_RE.search(text))))

    # ------------------------------------------------------------------ scoring
    @staticmethod
    def _z(value, series, floor):
        if len(series) < 2:
            return 0.0
        mean = statistics.fmean(series)
        std = max(statistics.pstdev(series), 0.15 * mean, floor)
        return (value - mean) / std

    @staticmethod
    def _guard(win) -> str:
        """Why a spike is chat reacting to something other than gameplay ('' = fine)."""
        if sum(bool(EVENT_RE.search(m.text)) for m in win) >= 2:
            return "stream event (subs/raid/ads)"
        if len(win) >= 6:
            # chat repeating one thing (asked-for "type W", relayed news "jynxzi got it", reading names):
            # one 2-word phrase in over 40% of messages, after squeezing letters ("wwww" = "w")
            def norm(t):
                return re.sub(r"[^a-z ]", "", re.sub(r"(.)\1+", r"\1", t.lower())).split()
            pairs: dict[str, int] = {}
            for m in win:
                toks = norm(m.text)
                for pr in {f"{a} {b}" for a, b in zip(toks, toks[1:])}:
                    pairs[pr] = pairs.get(pr, 0) + 1
            if pairs and max(pairs.values()) > 0.4 * len(win):
                return "chat repeating one phrase (asked for / relayed)"
            counts: dict[str, int] = {}
            for m in win:
                t = m.text.strip().lower()
                if not m.is_cue and t:
                    counts[t] = counts.get(t, 0) + 1
            if counts and max(counts.values()) > len(win) / 2:
                return "poll / repeated answer"
        return ""

    def tick(self, now: float) -> Moment | None:
        """Call about once per second. Returns a Moment when a hype peak has finished."""
        if self.first_ts is None:
            self.first_ts = now
        keep = max(self.window, self.clip_vote_window, 30)
        while self.msgs and self.msgs[0].ts < now - keep:
            self.msgs.popleft()

        win = [m for m in self.msgs if now - self.window < m.ts <= now]
        # one person repeating the same line counts once
        rate = len({(m.user, m.text.strip().lower()) for m in win}) / self.window
        uniq = len({m.user for m in win})
        cue = sum(m.is_cue for m in win) / self.window
        voters = {m.user for m in self.msgs if m.is_clip and now - self.clip_vote_window < m.ts <= now}

        # Baseline: past samples, excluding the current (overlapping) window.
        base = [h for h in self.history if h[0] <= now - self.window]
        warmed = (now - self.first_ts) >= self.warmup and len(base) >= 10
        z_rate = self._z(rate, [h[1] for h in base], 0.3)
        z_uniq = self._z(uniq, [h[2] for h in base], 2.0)
        z_cue = self._z(cue, [h[3] for h in base], 0.1)
        score = self.w_rate * z_rate + self.w_uniq * z_uniq + self.w_cue * z_cue if warmed else 0.0

        self.history.append((now, rate, uniq, cue))
        while self.history and self.history[0][0] < now - self.baseline_seconds:
            self.history.popleft()

        self.last_stats = {
            "rate": round(rate, 2), "uniq": uniq, "cue": round(cue, 2),
            "z_rate": round(z_rate, 2), "z_uniq": round(z_uniq, 2), "z_cue": round(z_cue, 2),
            "score": round(score, 2), "clip_votes": len(voters),
        }

        self.scores.append((now, score))
        if warmed and score >= self.threshold * self.sustain and rate >= self.min_rate:
            self.warm.append(now)
        while self.warm and self.warm[0] < now - 600:
            self.warm.popleft()
        while self.scores and self.scores[0][0] < now - 600:
            self.scores.popleft()

        cue_share = cue / max(rate, 0.01)
        guard = self._guard(win)
        self.last_stats["cue_share"] = round(cue_share, 2)
        if guard:
            self.last_stats["guard"] = guard
        # a real moment = chat volume AND reactions from many people, not an event/poll/bot spam
        # a very strong spike (2x the threshold, a big crowd) is never thrown away just because chat used
        # words we don't recognise as reactions: it goes on to the viral score, which weighs more evidence
        strong = score >= max(2 * self.threshold, 8.0)
        hot_chat = (warmed and score >= self.threshold and rate >= self.min_rate
                    and (cue_share >= self.min_cue_share or strong) and uniq >= self.min_chatters and not guard)
        hot_votes = len(voters) >= self.clip_votes
        cooling = now - self.last_trigger < self.cooldown
        hot = (hot_chat or hot_votes) and not cooling

        if hot:
            eff = max(score, self.threshold) if hot_votes else score
            reason = "chat asked to clip" if hot_votes and not hot_chat else "chat spike"
            if hot_votes and hot_chat:
                reason = "chat spike + clip requests"
            if self._pending is None:
                self._pending_first = now
            if self._pending is None or eff > self._pending.score:
                self._pending = Moment(
                    peak_time=now, score=round(eff, 2), reason=reason, stats=dict(self.last_stats),
                    sample_messages=[f"{m.user}: {m.text}" for m in win[-20:]],
                    onset=self._pending_first,
                )
            self._pending_last_hot = now

        if self._pending is not None and (
            now - self._pending_last_hot >= self.peak_hold or now - self._pending_first >= 30
        ):
            moment, self._pending = self._pending, None
            self.last_trigger = moment.peak_time
            return moment
        return None

    def max_score(self, start: float, end: float) -> float:
        return max((s for t, s in self.scores if start <= t <= end), default=0.0)
