"""Trending songs to add INSIDE TikTok / Reels / Shorts when posting (their sound picker has the licence).
They are copyrighted: never downloaded, never burned into a video (that gets clips muted or blocked).
Only tracks in the music folder (the originals made on this Mac, or files the owner has the rights to) are
burned in."""
from __future__ import annotations

SONGS = [
    {"title": "NO BATIDÃO", "artist": "ZXKAI & slxughter", "use": "hype plays, kills, wins"},
    {"title": "PASSO BEM SOLTO (Slowed)", "artist": "ATLXS", "use": "clutch moments"},
    {"title": "Murder In My Mind", "artist": "Kordhell", "use": "chases, fights, police escapes (great for GTA)"},
    {"title": "TIKI TIKI (Slowed)", "artist": "QMIIR, Salima Chica, Dj AK", "use": "funny or flex moments"},
    {"title": "GOZALO (Ultra Slowed)", "artist": "Ariis", "use": "slow-mo payoff or end reaction"},
]
TITLES = [s["title"] for s in SONGS]


def line(title: str, start: str = "from the drop", volume: int = 15) -> str:
    """'Add in app: Murder In My Mind (Kordhell), from the drop, about 15% volume'"""
    s = next((x for x in SONGS if x["title"].lower() == (title or "").lower()), None)
    if not s:
        return ""
    return f"Add in app: {s['title']} ({s['artist']}), {start}, about {volume}% volume"
