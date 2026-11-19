"""Viral score (0-100): how likely a clip is worth posting, without any AI key.

Built from what tends to separate good stream clips from bad ones (see CLIP_PLAYBOOK.md): a real
crowd reaction (not chat doing what the streamer asked), the streamer audibly reacting and talking
at the payoff, the game confirming something happened (OCR banners), the payoff arriving fast, and a
short length. Each point comes with a reason so the review page can show why.
"""
from __future__ import annotations

import re

ASKED_RE = re.compile(r"\b(type|spam|everyone (say|type)|in (the )?chat|pre.?typ\w*|drop a|put a)\b", re.I)


def asked_for_chat(words, peak: float | None, window: float = 20.0) -> bool:
    """The streamer told chat what to type shortly before chat peaked ("type W in chat", "spam ...")."""
    if peak is None:
        return False
    text = " ".join(w for s, e, w in words if peak - window <= s <= peak)
    return bool(ASKED_RE.search(text))


def viral_score(*, chat_score: float = 0, cue_share: float = 0, chatters: int = 0, reacted: bool = False,
                words=(), action: float | None = None, banners=(), length: float = 0, guard: str = "",
                lobby_share: float = 0.0, game_action: float = 0) -> tuple[int, list[str]]:
    pts, why = 0, []

    def add(n, reason):
        nonlocal pts
        pts += n
        why.append(f"{'+' if n >= 0 else ''}{n} {reason}")

    if game_action:
        add(min(25, round(game_action)), "game event / reaction found by the action scan")

    add(min(25, round(max(0.0, chat_score) * 1.25)), f"chat hype {chat_score:.1f}")
    if cue_share >= 0.5:
        add(10, "most of chat reacting")
    if chatters >= 30:
        add(10, f"{chatters} people in the spike")
    if reacted:
        add(10, "streamer audibly reacted")
    spoken = sum(1 for s, e, w in words if action is not None and action - 2 <= s <= action + 6)
    if spoken >= 3:
        add(15, "streamer talks at the payoff")
    elif not words:
        add(-25, "no speech at all")
    kinds = {k for _, k in banners}
    if kinds & {"win", "kill", "death"}:
        add(15, "game shows " + "/".join(sorted(kinds & {"win", "kill", "death"})))
    if action is not None and action <= 6:
        add(10, "payoff within 6 s")
    if 12 <= length <= 30:
        add(5, "12-30 s long")
    if guard:
        add(-40, guard)
    if lobby_share >= 0.4:
        add(-15, "ends on lobby / loading screens")
    return max(0, min(100, pts)), why
