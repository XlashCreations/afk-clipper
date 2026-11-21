"""Downloads a video and makes a timed transcript of it.

Reading a 90 minute podcast with Whisper is slow, so the full transcript comes from YouTube's own
captions when they exist (fast, free). Whisper then only listens to the few chosen moments, at render
time, to get exact word timings and punctuation for the captions."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from .config import WORK

FILLERS = {"um", "uh", "uhm", "umm", "erm", "er", "ah", "hmm", "mm", "mhm"}


def video_dir(vid: str) -> Path:
    d = WORK / "videos" / vid
    d.mkdir(parents=True, exist_ok=True)
    return d


def video_id(url: str) -> str:
    m = re.search(r"(?:v=|youtu\.be/|shorts/|live/|embed/)([\w-]{11})", url)
    return m.group(1) if m else re.sub(r"\W+", "_", url)[-40:]


def download(url: str, height: int = 1080, log=print) -> dict:
    """Video file plus English captions (json3) and metadata, into work/videos/<id>/."""
    import yt_dlp
    vid = video_id(url)
    d = video_dir(vid)
    meta = d / "meta.json"
    if meta.exists() and (d / "video.mp4").exists():
        return json.loads(meta.read_text())
    opts = {
        "quiet": True, "no_warnings": True,
        "format": f"bv*[height<={height}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={height}]+ba/b[height<={height}]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(d / "video.%(ext)s"),
        "writeautomaticsub": True, "writesubtitles": True,
        "subtitleslangs": ["en", "en-US", "en-orig", "en-GB"], "subtitlesformat": "json3",
        "ignoreerrors": False,
    }
    log(f"  downloading {url}")
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(url, download=True) or {}
    out = {"id": vid, "url": info.get("webpage_url") or url, "title": info.get("title", ""),
           "channel": info.get("channel") or info.get("uploader") or "", "duration": info.get("duration"),
           "upload_date": info.get("upload_date"), "views": info.get("view_count")}
    vids = sorted(d.glob("video.*"), key=lambda p: p.stat().st_size, reverse=True)
    vids = [p for p in vids if p.suffix in (".mp4", ".mkv", ".webm", ".mov")]
    if vids and vids[0].name != "video.mp4":
        vids[0].rename(d / "video.mp4")
    meta.write_text(json.dumps(out, indent=1))
    return out


def caption_words(vid: str) -> list[dict]:
    """Words with start/end times from YouTube's json3 captions. Empty if there are none."""
    d = video_dir(vid)
    subs = sorted(d.glob("video*.json3"))
    if not subs:
        return []
    ev = json.loads(subs[0].read_text()).get("events", [])
    words: list[dict] = []
    for e in ev:
        t0 = e.get("tStartMs", 0) / 1000
        for s in e.get("segs") or []:
            txt = (s.get("utf8") or "").strip()
            if not txt or txt.startswith("["):
                continue
            for i, w in enumerate(txt.split()):
                words.append({"w": w, "s": t0 + s.get("tOffsetMs", 0) / 1000 + i * 0.05})
    words.sort(key=lambda w: w["s"])
    # auto captions repeat lines when they scroll: drop exact repeats close in time
    clean: list[dict] = []
    for w in words:
        if clean and w["w"] == clean[-1]["w"] and w["s"] - clean[-1]["s"] < 0.3:
            continue
        clean.append(w)
    for a, b in zip(clean, clean[1:]):
        a["e"] = min(b["s"], a["s"] + 1.0)
    if clean:
        clean[-1]["e"] = clean[-1]["s"] + 0.5
    return clean


_model = None


def whisper(model_name: str = "small.en"):
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        _model = WhisperModel(model_name, device="auto", compute_type="int8")
    return _model


def transcribe(video: Path, start: float = 0, end: float | None = None, model_name: str = "small.en") -> list[dict]:
    """Exact word timings from local Whisper, for [start, end] of the video (seconds, source time)."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "a.wav"
        cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-i", str(video)]
        if end is not None:
            cmd += ["-t", f"{end - start:.3f}"]
        subprocess.run(cmd + ["-vn", "-ac", "1", "-ar", "16000", str(wav)], check=True)
        segs, _ = whisper(model_name).transcribe(str(wav), word_timestamps=True, vad_filter=True,
                                                 language="en", condition_on_previous_text=False)
        words = []
        for s in segs:
            for w in s.words or []:
                t = w.word.strip()
                if t:
                    words.append({"w": t, "s": round(start + w.start, 3), "e": round(start + w.end, 3)})
    return words


def write_transcript(vid: str, words: list[dict], meta: dict) -> Path:
    """A readable transcript with a time stamp every sentence or so, for picking moments."""
    d = video_dir(vid)
    (d / "words.json").write_text(json.dumps(words))
    lines, cur, t0 = [], [], None
    for w in words:
        if t0 is None:
            t0 = w["s"]
        cur.append(w["w"])
        if (w["w"][-1:] in ".?!" and len(cur) >= 6) or len(cur) >= 28 or w["s"] - t0 > 12:
            lines.append(f"[{t0:7.1f}] {' '.join(cur)}")
            cur, t0 = [], None
    if cur:
        lines.append(f"[{t0:7.1f}] {' '.join(cur)}")
    head = (f"# {meta.get('title', '')}\nchannel: {meta.get('channel', '')}\nurl: {meta.get('url', '')}\n"
            f"video_id: {vid}\nlength: {int(meta.get('duration') or 0) // 60} min\n"
            "Each line starts with its time in seconds from the start of the video.\n\n")
    p = d / "transcript.txt"
    p.write_text(head + "\n".join(lines) + "\n")
    return p


def prepare(url: str, cfg: dict, log=print) -> dict:
    """Download + transcript. Returns the video's meta with the transcript path."""
    meta = download(url, cfg["engine"]["download_height"], log)
    vid = meta["id"]
    words = caption_words(vid)
    if len(words) < 50:
        log("  no YouTube captions, listening with Whisper (slower)")
        words = transcribe(video_dir(vid) / "video.mp4", model_name=cfg["engine"]["whisper_model"])
    meta["transcript"] = str(write_transcript(vid, words, meta))
    meta["words"] = len(words)
    return meta
