"""Remembers which videos were already read and which moments were already clipped, so runs never repeat."""
from __future__ import annotations

import json
import time

from .config import STATE

FILE = STATE / "history.json"


def load() -> dict:
    try:
        return json.loads(FILE.read_text())
    except (OSError, ValueError):
        return {"videos": {}, "search_index": 0}


def save(h: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(h, indent=1))
    tmp.replace(FILE)


def seen(h: dict, vid: str) -> bool:
    return vid in h["videos"]


def mark_read(h: dict, vid: str, title: str) -> None:
    h["videos"].setdefault(vid, {"title": title, "read_at": time.time(), "clips": []})


def mark_clipped(h: dict, vid: str, start: float, end: float) -> None:
    h["videos"].setdefault(vid, {"title": "", "read_at": time.time(), "clips": []})["clips"].append([start, end])


def overlaps_used(h: dict, vid: str, start: float, end: float) -> bool:
    for s, e in h["videos"].get(vid, {}).get("clips", []):
        if min(e, end) - max(s, start) > 0.3 * (end - start):
            return True
    return False
