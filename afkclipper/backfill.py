"""Last-stream scan: when a favourite streamer is offline, go through their most recent past stream once
and keep only its best moments (by viral score). Runs `afkclipper vod` as a separate, low-priority
process, one stream at a time, so live recording is never slowed down. No AI key or Claude usage.

Scanned streams are remembered in clips/_backfill.json so each is done only once.
"""
from __future__ import annotations

import json
import logging
import subprocess
import sys
import time
from pathlib import Path

log = logging.getLogger("backfill")


def latest_vod(channel: str) -> str | None:
    """Id of the channel's most recent finished past broadcast (yt-dlp, no keys)."""
    try:
        r = subprocess.run(["yt-dlp", "--flat-playlist", "--playlist-end", "1", "--print", "%(id)s",
                            f"https://www.twitch.tv/{channel}/videos?filter=archives&sort=time"],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    vid = (r.stdout.strip().splitlines() or [""])[0].lstrip("v")
    return vid if vid.isdigit() else None


def _done_file(root: Path) -> Path:
    return root / "_backfill.json"


def scanned(root: Path) -> dict:
    try:
        return json.loads(_done_file(root).read_text())
    except (OSError, ValueError):
        return {}


def mark(root: Path, vid: str, channel: str, result: str) -> None:
    d = scanned(root)
    d[vid] = {"channel": channel, "when": time.strftime("%Y-%m-%d %H:%M"), "result": result}
    _done_file(root).write_text(json.dumps(d, indent=2))


def scan(cfg: dict, channel: str, stop=None) -> str:
    """Scan one offline channel's latest past stream. Returns what happened (for the log)."""
    b = cfg.get("backfill", {})
    root = Path(cfg["output_dir"])
    vid = latest_vod(channel)
    if not vid:
        return "no past stream found"
    if vid in scanned(root):
        return f"past stream {vid} already scanned"
    cmd = ["nice", "-n", "15", sys.executable, "-m", "afkclipper", "vod", f"https://www.twitch.tv/videos/{vid}",
           "--top", str(b.get("top", 4)), "--download", "--min-viral", str(b.get("min_viral", 60))]
    log.info("[%s] scanning last stream %s for its best moments (low priority)", channel, vid)
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    while proc.poll() is None:
        if stop is not None and stop.wait(5):
            proc.terminate()
            return "stopped"
        if stop is None:
            time.sleep(5)
    result = "done" if proc.returncode == 0 else f"failed (exit {proc.returncode})"
    mark(root, vid, channel, result)
    return f"past stream {vid}: {result}"
