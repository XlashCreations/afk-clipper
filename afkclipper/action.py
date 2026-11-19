"""Game-action detection: find moments by what happens in the game and how the streamer reacts, not only
by chat. Code only (no Claude, no keys), light on CPU:

1. audio (the whole stream, audio only, 8 kHz mono): per-second loudness in two bands
   - voice band (300-3400 Hz): the streamer screaming / laughing
   - low band (< 160 Hz): sudden loud game audio (shots, explosions, crashes)
   Jumps are measured against the previous minute, so a loud streamer is not "always hype".
2. banners (only around the strongest audio jumps and chat spikes, 1 frame per second, a small central
   crop, grey): OCR of the game's own text (Fortnite ELIMINATED / KNOCKED / TEAM WIPED / VICTORY ROYALE;
   GTA WASTED / BUSTED / MISSION PASSED; lobby and menu screens). Words per game live in config.toml
   under [action.banners.<game>] so they can be fixed on launch day.
3. score: a game event that lines up with a streamer reaction scores highest, even if chat is calm;
   chat-only spikes over menus / lobbies / setup screens score lower.
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("action")

BANNERS = {
    "fortnite": {
        "wipe": r"(TEAM|SQUAD|DUO)\s*WIPED|ENEMY\s*(TEAM|PLAYER)\s*WIPED",
        "win": r"VICTORY\s*ROYALE|#1\s*VICTORY",
        "kill": r"\bYOU\s*ELIMINATED\b|\bELIMINATED\s+(?!BY)[A-Z0-9_]{3,}|\bKNOCKED\b|\bFINISHED\b",
        "death": r"ELIMINATED\s*BY|YOU\s*PLACED|YOU\s*WERE\s*ELIMINATED",
        "lobby": r"RETURN\s*TO\s*LOBBY|CONNECTING|READY\s*UP|MATCHMAKING|LOCKER|ITEM\s*SHOP|"
                 r"WAITING\s*FOR\s*PLAYERS|BATTLE\s*PASS|SELECT\s*A\s*MODE|DISCOVER",
    },
    "gta": {
        "win": r"MISSION\s*PASSED|HEIST\s*(COMPLETE|PASSED)|\bPASSED\b",
        "death": r"\bWASTED\b",
        "busted": r"\bBUSTED\b",
        "fail": r"MISSION\s*FAILED",
        "wanted": r"WANTED\s*LEVEL|\bWANTED\b",
        "lobby": r"\bLOADING\b|STORY\s*MODE|PRESS\s*ANY\s*BUTTON|\bPAUSED?\b|SETTINGS|MAIN\s*MENU",
    },
}
WEIGHTS = {"win": 6, "wipe": 6, "kill": 3, "death": 3, "busted": 4, "fail": 3, "wanted": 2, "lobby": -5}


def game_key(game: str) -> str:
    g = (game or "").lower()
    if "fortnite" in g:
        return "fortnite"
    if "grand theft" in g or re.search(r"\bgta\b", g):
        return "gta"
    return g


def patterns(cfg: dict, game: str) -> dict[str, str]:
    """Banner words for every known game at once (a GTA night still has Fortnite streams), with the
    current topic's config overrides on top."""
    conf = (cfg.get("action") or {}).get("banners") or {}
    out: dict[str, list[str]] = {}
    for g, pats in BANNERS.items():
        for k, rx in {**pats, **(conf.get(g) or {})}.items():
            out.setdefault(k, []).append(rx)
    for k, rx in (conf.get(game_key(game)) or {}).items():
        out.setdefault(k, []).append(rx)
    return {k: "|".join(f"(?:{r})" for r in dict.fromkeys(v) if r) for k, v in out.items()}


# ------------------------------------------------------------------ audio
def _levels(audio: Path, af: str, timeout: int = 1800) -> list[float]:
    """Loudness (RMS dB) of every second of the file, through filter `af`."""
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(audio), "-vn", "-ac", "1", "-af",
         f"aresample=8000,{af},asetnsamples=n=8000:p=0,astats=metadata=1:reset=1,"
         "ametadata=mode=print:key=lavfi.astats.Overall.RMS_level:file=-", "-f", "null", "-"],
        capture_output=True, text=True, timeout=timeout)
    out = []
    for line in r.stdout.splitlines():
        if "RMS_level=" in line:
            v = line.split("=", 1)[1]
            out.append(-90.0 if v.strip() in ("-inf", "inf", "nan") else max(-90.0, float(v)))
    return out


def jumps(levels: list[float], base: int = 60, skip: int = 4, floor: float = -45.0) -> list[float]:
    """How far above the previous minute's normal (median, in robust spread units) each second is.
    After near-silence (a BRB / starting screen, muted game) the whole stream getting loud is not a
    reaction, so seconds whose last minute was quieter than `floor` dB count as 0."""
    import statistics
    out = []
    for i, x in enumerate(levels):
        w = levels[max(0, i - base):max(0, i - skip)]
        if len(w) < 10:
            out.append(0.0)
            continue
        med = statistics.median(w)
        if med < floor:
            out.append(0.0)
            continue
        mad = statistics.median(abs(v - med) for v in w) * 1.4826
        out.append(max(0.0, (x - med) / max(mad, 1.5)))
    return out


def peaks(score: list[float], thr: float, spacing: int = 30, top: int = 20) -> list[tuple[int, float]]:
    """The strongest seconds above thr, at least `spacing` seconds apart."""
    cand = sorted(((v, i) for i, v in enumerate(score) if v >= thr), reverse=True)
    picked: list[tuple[int, float]] = []
    for v, i in cand:
        if all(abs(i - j) >= spacing for j, _ in picked):
            picked.append((i, round(v, 2)))
            if len(picked) >= top:
                break
    return sorted(picked)


def download_audio(url: str, dest: Path) -> Path | None:
    """The whole stream's audio (Twitch 'Audio_Only', about 100 MB per hour)."""
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    tmp = dest.with_suffix(".part.m4a")
    r = subprocess.run(["yt-dlp", "-q", "-f", "Audio_Only/bestaudio/worst", "-o", str(tmp), url],
                       capture_output=True, text=True, timeout=3 * 3600)
    if r.returncode != 0 or not tmp.exists():
        log.warning("audio download failed: %s", (r.stderr or "")[-200:])
        return None
    tmp.rename(dest)
    return dest


# ------------------------------------------------------------------ banners around a moment
def window_banners(url_or_file: str, start: float, end: float, pats: dict[str, str]) -> list[tuple[float, str]]:
    """[(time in the stream, kind)] for 1 frame per second between start and end (small central crop)."""
    if not shutil.which("tesseract"):
        return []
    found = []
    with tempfile.TemporaryDirectory() as tmp:
        clip = Path(tmp) / "w.mp4"
        if Path(url_or_file).exists():
            cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.1f}", "-i", url_or_file, "-t", f"{end - start:.1f}",
                   "-an", "-c", "copy", str(clip)]
        else:
            cmd = ["yt-dlp", "-q", "-f", "480p/480p30/best[height<=480]/worst", "--download-sections",
                   f"*{start:.0f}-{end:.0f}", "-o", str(clip), url_or_file]
        try:
            subprocess.run(cmd, check=True, timeout=300, capture_output=True)
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(clip), "-vf",
                            "fps=1,crop=iw*0.7:ih*0.75:iw*0.15:ih*0.1,scale=1100:-2,format=gray",
                            f"{tmp}/f%03d.png"], check=True, timeout=120, capture_output=True)
        except (subprocess.SubprocessError, OSError) as e:
            log.warning("frames for %.0f-%.0f s failed: %s", start, end, e)
            return []
        for png in sorted(Path(tmp).glob("f*.png")):
            t = start + int(png.stem[1:]) - 0.5
            try:
                txt = subprocess.run(["tesseract", str(png), "stdout", "--psm", "11"], capture_output=True,
                                     text=True, timeout=20).stdout
            except (subprocess.SubprocessError, OSError):
                continue
            up = " ".join(txt.upper().split())
            found.extend((round(t, 1), k) for k, rx in pats.items() if rx and re.search(rx, up))
    return found


# ------------------------------------------------------------------ scoring
@dataclass
class Found:
    t: float                       # the payoff second in the stream
    score: float
    why: list = field(default_factory=list)
    events: list = field(default_factory=list)
    reaction: float = 0.0
    loud: float = 0.0
    chat: float = 0.0
    lobby: bool = False


def score_window(t: float, events: list[tuple[float, str]], voice: list[float], low: list[float],
                 chat: float = 0.0) -> Found:
    """Combine what the game showed, how the streamer reacted and what chat did around second t."""
    def mx(series, a, b):
        a, b = max(0, int(a)), min(len(series), int(b) + 1)
        return max(series[a:b], default=0.0)
    real = [(et, k) for et, k in events if k != "lobby"]
    lobby = sum(1 for _, k in events if k == "lobby")
    f = Found(t=t, score=0.0, events=events, chat=chat)
    if real:
        et, kind = max(real, key=lambda e: WEIGHTS.get(e[1], 1))
        kinds = sorted({k for _, k in real})
        f.t = et
        f.score += min(12, sum(WEIGHTS.get(k, 1) for k in kinds) * 1.5)
        f.why.append("game shows " + "/".join(kinds))
    f.reaction = mx(voice, f.t - 1, f.t + 6)
    f.loud = mx(low, f.t - 4, f.t + 2)
    if f.loud and f.reaction < 1.5 * f.loud and f.reaction < 6:
        f.reaction = 0.0       # voice and game got louder together (music, an ad, a cut): not the streamer reacting
    if f.reaction >= 3:
        f.score += min(8, f.reaction)
        f.why.append(f"streamer reaction x{f.reaction:.0f}")
    if f.loud >= 3:
        f.score += min(4, f.loud * 0.5)
        f.why.append(f"loud game audio x{f.loud:.0f}")
    if real and f.reaction >= 3:
        f.score += 6
        f.why.append("event + reaction line up")
    if chat:
        f.score += min(6, chat * 0.4)
        f.why.append(f"chat {chat:.0f}")
    if lobby and not real:
        f.lobby = True
        f.score -= 8
        f.why.append("menus / lobby on screen")
    f.score = round(f.score, 1)
    return f


def find(cfg: dict, url: str, workdir: Path, chat_moments=(), game: str = "", top_audio: int = 14) -> list[Found]:
    """Scan one past stream. chat_moments = [(second, chat score)] from the chat scan (also checked)."""
    a = cfg.get("action") or {}
    audio = download_audio(url, workdir / "audio.m4a")
    if audio is None:
        return []
    voice = jumps(_levels(audio, "highpass=f=300,lowpass=f=3400"))
    low = jumps(_levels(audio, "lowpass=f=160"))
    both = [max(v, l * 0.8) for v, l in zip(voice, low)]
    cands = {t: 0.0 for t, _ in peaks(both, a.get("audio_jump", 3.5), top=a.get("top_audio", top_audio))}
    for t, s in chat_moments:
        near = next((c for c in cands if abs(c - t) <= 20), None)
        cands[near if near is not None else int(t)] = max(s, cands.get(near if near is not None else int(t), 0))
    pats = patterns(cfg, game or cfg.get("game", ""))
    out = []
    for t, chat in sorted(cands.items()):
        ev = window_banners(url, max(0, t - 14), t + 6, pats)
        out.append(score_window(t, ev, voice, low, chat))
        log.info("action scan %s at %s: %.1f (%s)", workdir.name, _hms(t), out[-1].score, ", ".join(out[-1].why) or "nothing")
    try:
        if not a.get("keep_audio", False):
            audio.unlink()
    except OSError:
        pass
    return sorted(out, key=lambda f: -f.score)


def _hms(t: float) -> str:
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"
