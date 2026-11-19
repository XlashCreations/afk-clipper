"""Cheap checks that skip non-gameplay moments BEFORE any editing or rendering (config [quality] prefilter).

On the last 100 moments the AI judged, 69 were rejected for being non-gameplay: IRL / talk with no game (42),
lobby / menu / loading screens (30), sub / gift / raid / giveaway spikes (24). These checks cost no Claude usage:
  * the stream's own category (Just Chatting, IRL, Music, ...), from Twitch via streamlink, cached per channel
  * the game's own on-screen text: lobby / menu / loading banners in most sampled frames (OCR, already done)
  * a chat spike that is mostly subs / gifts / raids / giveaways / predictions / redeems
Skipped moments go to Rejected with the reason (the raw cut is kept), and are never rendered.
"""
from __future__ import annotations

import re
import time

NON_GAME = {"just chatting", "irl", "music", "talk shows & podcasts", "asmr", "art", "special events",
            "pools, hot tubs, and beaches", "travel & outdoors", "food & drink", "sports", "makers & crafting"}
EVENT_CHAT = re.compile(r"\b(gift(ed|ing)?|subs?|subscrib\w*|resub|prime|raid(ed|ing)?|giveaway|prediction|predict|"
                        r"redeem\w*|points|bits|cheer\w*|hype ?train|donat\w*|follow(ed|ing)?)\b", re.I)
_CATS: dict[str, tuple[float, str]] = {}


def category(channel: str, ttl: float = 600) -> str:
    """The live stream's Twitch category ('' when unknown, offline or a past stream)."""
    if not channel or channel.startswith("vod-"):
        return ""
    hit = _CATS.get(channel)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        from .review import lookup_streamer
        cat = str(lookup_streamer(channel).get("category") or "")
    except Exception:
        cat = ""
    _CATS[channel] = (time.time(), cat)
    return cat


def lobby_share(found, frames: float) -> float:
    """Share of the sampled seconds that show a lobby / menu / loading banner."""
    if frames <= 0:
        return 0.0
    return len({int(t) for t, k in found if k == "lobby"}) / frames


def event_share(chat_lines) -> float:
    lines = [str(l).split(": ", 1)[-1] for l in (chat_lines or [])]
    return sum(1 for l in lines if EVENT_CHAT.search(l)) / len(lines) if lines else 0.0


def check(channel: str, found, frames: float, chat_lines, q: dict | None = None, cat: str | None = None) -> str:
    """'' when the moment looks like gameplay, else why it is skipped."""
    q = q or {}
    non_game = {c.lower() for c in q.get("non_game_categories", NON_GAME)}
    cat = category(channel) if cat is None else cat
    if cat and cat.lower() in non_game:
        return f"the stream is in {cat}, not a game"
    ls = lobby_share(found, frames)
    if ls >= q.get("max_lobby_share", 0.4):
        return f"lobby / menu / loading screen in {round(ls * 100)}% of the clip"
    es = event_share(chat_lines)
    if es >= q.get("max_event_share", 0.3):
        return f"chat is reacting to subs / gifts / raids / giveaways ({round(es * 100)}% of messages)"
    return ""
