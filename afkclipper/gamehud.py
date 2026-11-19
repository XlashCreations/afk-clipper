"""Read the game's own on-screen banners (OCR) to know what actually happened in a clip.

Fortnite shows text like "ELIMINATED BY ...", "YOU PLACED #18", "VICTORY ROYALE", "Return to lobby",
"CONNECTING". Those tell us when the streamer died, won or is back in a lobby: much stronger evidence
than chat alone. Uses the free `tesseract` OCR program if installed (brew install tesseract); without it
this simply finds nothing. Words per game can be changed in config.toml under [game.banners].
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

log = logging.getLogger("gamehud")

FORTNITE = {
    "win": r"VICTORY\s*ROYALE",
    "death": r"ELIMINATED\s*BY|YOU\s*PLACED|SPECTATING",
    "kill": r"\bYOU\s*ELIMINATED\b|\bKNOCKED\b|\bELIMINATED\s+(?!BY)\w",
    "lobby": r"RETURN\s*TO\s*LOBBY|CONNECTING|READY\s*UP|MATCHMAKING|BATTLE\s*BUS|WAITING\s*FOR\s*PLAYERS",
}


def classify(text: str, patterns: dict[str, str] | None = None) -> list[str]:
    """Which banner kinds appear in one frame's OCR text."""
    pats = patterns or FORTNITE
    up = " ".join(text.upper().split())
    return [kind for kind, rx in pats.items() if rx and re.search(rx, up)]


def banners(video: Path, every: float = 1.0, patterns: dict[str, str] | None = None,
            max_frames: int = 90) -> list[tuple[float, str]]:
    """[(time in seconds, kind), ...] for every sampled frame that shows a known banner."""
    if not shutil.which("tesseract"):
        return []
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        try:
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf",
                            f"fps=1/{every},scale=1920:-2,format=gray", "-frames:v", str(max_frames),
                            f"{tmp}/f%04d.png"], check=True, timeout=120)
        except (subprocess.SubprocessError, OSError) as e:
            log.warning("banner frames failed: %s", e)
            return []
        for png in sorted(Path(tmp).glob("f*.png")):
            t = (int(png.stem[1:]) - 1) * every + every / 2
            try:
                txt = subprocess.run(["tesseract", str(png), "stdout", "--psm", "11"], capture_output=True,
                                     text=True, timeout=20).stdout
            except (subprocess.SubprocessError, OSError):
                continue
            out.extend((round(t, 1), k) for k in classify(txt, patterns))
    return out


def first(found: list[tuple[float, str]], kind: str, after: float = -1.0) -> float | None:
    return next((t for t, k in found if k == kind and t > after), None)
