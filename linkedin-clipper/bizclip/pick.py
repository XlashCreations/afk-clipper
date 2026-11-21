"""Choosing the moments. Claude reads the transcripts and scores moments with RUBRIC.md.

Two ways to do it, both free with a Claude plan (no API key):
  * Inside a Claude Code chat: Claude reads work/runs/<run>/sources.json and the transcripts and
    writes picks.json itself (see the linkedin-clipper skill).
  * `bizclip pick --auto`: starts Claude Code in the background to do the same, so a whole run can
    happen from one command (for scheduled runs later).
This file checks the picks against the rubric either way, so a weak clip is never rendered."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from . import history
from .config import ROOT, WORK

CRITERIA = ("hook", "complete", "value", "ending")

SCHEMA = {
    "type": "object",
    "required": ["clips"],
    "properties": {"clips": {"type": "array", "items": {
        "type": "object",
        "required": ["video_id", "start", "end", "scores", "why", "headline", "hook_text", "keywords",
                     "takeaway", "post", "hashtags"],
        "properties": {
            "video_id": {"type": "string"},
            "start": {"type": "number"}, "end": {"type": "number"},
            "cut": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
            "scores": {"type": "object", "required": list(CRITERIA),
                       "properties": {c: {"type": "integer", "minimum": 1, "maximum": 5} for c in CRITERIA}},
            "why": {"type": "string"},
            "headline": {"type": "string"}, "hook_text": {"type": "string"},
            "keywords": {"type": "array", "items": {"type": "string"}},
            "takeaway": {"type": "string"}, "post": {"type": "string"},
            "hashtags": {"type": "array", "items": {"type": "string"}},
        }}}},
}


def latest_run() -> Path | None:
    runs = sorted((WORK / "runs").glob("*/sources.json"))
    return runs[-1].parent if runs else None


def total(c: dict) -> int:
    return sum(int(c["scores"].get(k, 0)) for k in CRITERIA)


def check(picks: dict, cfg: dict, sources: list[dict]) -> tuple[list[dict], list[str]]:
    """Keeps only clips that pass the rubric bar and the length limits, best first, capped at per_run."""
    cc = cfg["clips"]
    known = {s["id"]: s for s in sources}
    h = history.load()
    kept, notes = [], []
    per_video: dict[str, int] = {}
    for c in sorted(picks.get("clips", []), key=total, reverse=True):
        label = f"{c.get('video_id')} {c.get('start')}-{c.get('end')}"
        missing = [k for k in SCHEMA["properties"]["clips"]["items"]["required"] if k not in c]
        if missing:
            notes.append(f"dropped {label}: missing {', '.join(missing)}")
            continue
        if c["video_id"] not in known:
            notes.append(f"dropped {label}: unknown video")
            continue
        cut = sum(max(0, e - s) for s, e in c.get("cut") or [])
        length = c["end"] - c["start"] - cut
        if total(c) < cc["min_score"] or min(int(c["scores"][k]) for k in CRITERIA) < 4:
            low = [k for k in CRITERIA if int(c["scores"][k]) < 4]
            why = f"{', '.join(low)} scored under 4" if low else f"{total(c)}/20 is under {cc['min_score']}"
            notes.append(f"dropped {label}: {why}")
            continue
        if not cc["min_seconds"] * 0.8 <= length <= cc["max_seconds"] * 1.15:
            notes.append(f"dropped {label}: {length:.0f}s is outside {cc['min_seconds']}-{cc['max_seconds']}s")
            continue
        if per_video.get(c["video_id"], 0) >= 2:
            notes.append(f"dropped {label}: already 2 clips from this video")
            continue
        if any(k["video_id"] == c["video_id"] and min(k["end"], c["end"]) > max(k["start"], c["start"]) for k in kept) \
                or history.overlaps_used(h, c["video_id"], c["start"], c["end"]):
            notes.append(f"dropped {label}: overlaps another clip")
            continue
        per_video[c["video_id"]] = per_video.get(c["video_id"], 0) + 1
        c["total"] = total(c)
        kept.append(c)
        if len(kept) >= cc["per_run"]:
            break
    return kept, notes


def prompt(run: Path, cfg: dict) -> str:
    cc = cfg["clips"]
    return (
        "You are the editor of a LinkedIn page that posts short clips from business shows and podcasts. "
        f"Read RUBRIC.md, then {run / 'sources.json'} and every transcript it lists. Find the moments that "
        f"pass the rubric (score {cc['min_score']}+/20, no question under 4), {cc['min_seconds']}-{cc['max_seconds']} "
        f"seconds long, at most {cc['per_run']} in total, best first. Be strict: returning zero clips is "
        "better than returning a weak one. Times are seconds from the start of the video, taken from the "
        "transcript lines; start on the first word of the hook and end right after the last word of the "
        "payoff. Reply with JSON only, matching the schema."
    )


def claude_bin() -> str | None:
    c = shutil.which("claude")
    if c:
        return c
    old = ROOT.parent / "tools" / "claude"   # finds the Claude desktop app's copy on a Mac
    return str(old) if old.exists() and os.name != "nt" else None


def auto(run: Path, cfg: dict, model: str = "opus", log=print) -> dict:
    """Runs Claude Code headless (uses your Claude plan, no API key) to write picks.json."""
    exe = claude_bin()
    if not exe:
        raise RuntimeError("Claude Code isn't installed. Install it, or run the clipper from a Claude chat.")
    log("  Claude is reading the transcripts (a few minutes)")
    cmd = [exe, "-p", prompt(run, cfg), "--model", model, "--output-format", "json",
           "--json-schema", json.dumps(SCHEMA), "--allowedTools", "Read", "--max-turns", "30"]
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=3600)
    try:
        out = json.loads(r.stdout or "{}")
    except ValueError:
        raise RuntimeError(f"Claude gave no answer: {(r.stderr or '')[-300:]}")
    if out.get("is_error") or r.returncode != 0:
        raise RuntimeError(f"Claude couldn't finish: {str(out.get('result'))[:300]}")
    data = out.get("structured_output")
    if data is None:
        txt = str(out.get("result") or "")
        data = json.loads(txt[txt.find("{"): txt.rfind("}") + 1])
    (run / "picks.json").write_text(json.dumps(data, indent=1))
    return data
