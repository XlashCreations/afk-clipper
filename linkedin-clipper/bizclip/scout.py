"""Finds long business videos on YouTube worth reading: popular, long enough to hold several strong
moments, and not used before. No API key: it uses yt-dlp's YouTube search."""
from __future__ import annotations

import datetime as dt

from . import history

BLOCK_WORDS = ("#shorts", "reaction", "reacts", "trailer", "live stream", "livestream", "asmr")


def _search(query: str, n: int = 20) -> list[dict]:
    import yt_dlp
    opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist", "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(f"ytsearch{n}:{query}", download=False) or {}
    return [e for e in info.get("entries") or [] if e and e.get("id")]


def _details(vid: str) -> dict:
    import yt_dlp
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True}) as y:
        return y.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False) or {}


def _ok(e: dict, sc: dict) -> bool:
    title = (e.get("title") or "").lower()
    dur = e.get("duration") or 0
    views = e.get("view_count") or 0
    if any(w in title for w in BLOCK_WORDS):
        return False
    if dur and not sc["min_minutes"] * 60 <= dur <= sc["max_minutes"] * 60:
        return False
    return not (views and views < sc["min_views"])


def find(cfg: dict, want: int | None = None, log=print) -> list[dict]:
    """Returns up to `want` fresh videos, at most one per search so a run mixes shows and topics."""
    sc = cfg["scout"]
    want = want or sc["videos_per_run"]
    h = history.load()
    searches = list(sc["searches"])
    start = h.get("search_index", 0) % max(1, len(searches))
    picked: list[dict] = []
    tried = 0
    for i in range(len(searches)):
        if len(picked) >= want:
            break
        q = searches[(start + i) % len(searches)]
        tried = i + 1
        try:
            results = _search(q)
        except Exception as ex:  # network hiccup, YouTube change: try the next search
            log(f"  search failed ({q}): {ex}")
            continue
        results = [e for e in results if _ok(e, sc) and not history.seen(h, e["id"])
                   and e["id"] not in {p["id"] for p in picked}]
        results.sort(key=lambda e: e.get("view_count") or 0, reverse=True)
        for e in results[:4]:
            try:
                d = _details(e["id"])
            except Exception as ex:
                log(f"  skipped {e['id']}: {ex}")
                continue
            if not _ok(d, sc):
                continue
            up = d.get("upload_date")
            if up:
                age = (dt.date.today() - dt.datetime.strptime(up, "%Y%m%d").date()).days
                if age > sc["max_age_days"]:
                    continue
            picked.append({"id": d["id"], "url": d.get("webpage_url") or f"https://www.youtube.com/watch?v={d['id']}",
                           "title": d.get("title", ""), "channel": d.get("channel") or d.get("uploader") or "",
                           "duration": d.get("duration"), "views": d.get("view_count"), "search": q})
            log(f"  found: {d.get('title')} ({d.get('channel')}, {(d.get('view_count') or 0):,} views)")
            break
    h["search_index"] = start + tried
    history.save(h)
    return picked
