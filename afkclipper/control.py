"""Shared on/off switch and topic, set from the review page and read by the clipper every second.

Stored in clips/_control.json so it survives restarts (if clipping was stopped, it starts stopped).
  paused: True  -> stop recording streams and stop making clips (the review page stays up)
  topic:  "..." -> the game/theme being clipped; overrides config.toml's game while set
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

FILE = "_control.json"


def read(root) -> dict:
    try:
        data = json.loads((Path(root) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    ch = data.get("channels")
    return {"paused": bool(data.get("paused", False)), "topic": str(data.get("topic") or "").strip()[:60],
            "channels": [str(c).lower() for c in ch] if isinstance(ch, list) else None,   # None = use config.toml
            "watch": [str(c).lower() for c in data["watch"]] if isinstance(data.get("watch"), list) else None,
            "famous": [str(c).lower() for c in data["famous"]] if isinstance(data.get("famous"), list) else None,
            "auto": bool(data.get("auto", True)), "ai_editor": bool(data.get("ai_editor", True)),
            "ai_mode": str(data.get("ai_mode") or ""),
            "changed": data.get("changed", 0)}   # auto-pick and the AI editor are on by default


def write(root, **changes) -> dict:
    cur = read(root)
    if "paused" in changes:
        cur["paused"] = bool(changes["paused"])
    if "channels" in changes:
        cur["channels"] = sorted({str(c).lower() for c in (changes["channels"] or [])})
    if "famous" in changes:
        cur["famous"] = sorted({str(c).lower() for c in (changes["famous"] or [])})
    if "watch" in changes:
        cur["watch"] = sorted({str(c).lower() for c in (changes["watch"] or [])})
    if "ai_mode" in changes:
        cur["ai_mode"] = str(changes["ai_mode"] or "")
    if "ai_editor" in changes:
        cur["ai_editor"] = bool(changes["ai_editor"])
    if "auto" in changes:
        cur["auto"] = bool(changes["auto"])
    if "topic" in changes:
        cur["topic"] = " ".join(str(changes["topic"] or "").split())[:60]
    cur["changed"] = time.time()
    path = Path(root) / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)          # atomic: the clipper never reads a half-written file
    return cur


def apply_topic(cfg: dict, base_game: str, base_games: list) -> str:
    """Use the review page's topic as the game (hooks, titles, descriptions, discovery) while it is set."""
    topic = read(cfg["output_dir"])["topic"]
    game = topic or base_game
    cfg["game"] = game
    fb = [g for g in cfg["discover"].get("fallback_games", []) if g != topic]
    cfg["discover"]["games"] = ([topic] + fb) if topic else (list(base_games) or ([game] if game else []))
    return cfg["game"]


STATUS = "_status.json"


def write_status(root, **state) -> None:
    """The clipper's real state (written by the running clipper every couple of seconds)."""
    state["t"] = time.time()
    state["pid"] = os.getpid()
    path = Path(root) / STATUS
    tmp = path.with_suffix(".stmp")
    try:
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def read_status(root, stale_after: float = 15.0) -> dict:
    """What the page shows: running (status written recently), paused, what is recording right now."""
    try:
        st = json.loads((Path(root) / STATUS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    age = time.time() - st["t"] if "t" in st else None
    st["running"] = age is not None and age < stale_after
    st["age"] = None if age is None else round(age, 1)
    return st
