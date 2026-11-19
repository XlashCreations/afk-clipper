"""Turn a time range into finished clips with ffmpeg.

Produces in the clip folder:
  horizontal.mp4  - the original 16:9 cut
  vertical.mp4    - 1080x1920 for TikTok / Shorts / Reels
  captions.srt    - when captions are on
"""
from __future__ import annotations

import subprocess
from pathlib import Path

# final videos: one good encode (the old veryfast/CRF 20, applied twice, made clips soft)
ENC = ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-color_range", "tv",
       "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
# in-between files (horizontal.mp4 and tightened cuts): near-lossless and fast, so the final encode has full detail
ENC_MID = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-pix_fmt", "yuv420p", "-color_range", "tv",
           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]


def _run(cmd, cwd=None, timeout: float = 600):
    """Run ffmpeg; a render that hangs (e.g. an endless music loop) fails after `timeout` instead of
    blocking every clip after it."""
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"ffmpeg took longer than {timeout:.0f}s and was stopped: {' '.join(map(str, cmd[:6]))}...")
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {' '.join(map(str, cmd))}\n{r.stderr[-1500:]}")


def cut_from_segments(segments, start: float, end: float, out_dir: Path) -> Path:
    """segments: sorted (seg_start, seg_end, path) covering [start, end]."""
    out_dir.mkdir(parents=True, exist_ok=True)
    lst = out_dir / "segments.txt"
    lst.write_text("".join(f"file '{Path(p).resolve().as_posix()}'\n" for _, _, p in segments), encoding="utf-8")
    offset = max(0.0, start - segments[0][0])
    dur = end - max(start, segments[0][0])
    out = out_dir / "horizontal.mp4"
    _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
          "-ss", f"{offset:.2f}", "-t", f"{dur:.2f}", *ENC_MID, str(out)])
    lst.unlink(missing_ok=True)
    return out


def cut_from_file(src: Path, start: float, end: float, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "horizontal.mp4"
    _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.2f}", "-i", str(src),
          "-t", f"{end - start:.2f}", *ENC_MID, str(out)])
    return out


def make_vertical(horizontal: Path, mode: str = "blur", srt: Path | None = None) -> Path:
    """mode 'blur': whole frame on a blurred background (keeps the game HUD visible).
       mode 'crop': centre crop to 9:16 (fills the screen, loses the sides)."""
    if mode == "crop":
        vf = "crop=ih*9/16:ih,scale=1080:1920"
    else:
        vf = ("split[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
              "boxblur=20:2[bg];[b]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2")
    if srt is not None:
        style = ("FontName=Arial,FontSize=13,Bold=1,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
                 "BorderStyle=1,Outline=3,Shadow=0,Alignment=2,MarginV=60")
        vf += f",subtitles={srt.name}:force_style='{style}'"
    out = horizontal.parent / "vertical.mp4"
    # run inside the clip folder so the subtitles path needs no escaping (Windows-safe)
    _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", horizontal.name,
          "-filter_complex", vf, *ENC, out.name], cwd=horizontal.parent)
    return out


def duration(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def join_segments(segments, out: Path) -> Path:
    """Glue buffered segments into one file without re-encoding (fast). Starts exactly at segments[0]."""
    out.parent.mkdir(parents=True, exist_ok=True)
    lst = out.with_suffix(".txt")
    lst.write_text("".join(f"file '{Path(p).resolve().as_posix()}'\n" for _, _, p in segments), encoding="utf-8")
    _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
          "-c", "copy", "-movflags", "+faststart", str(out)])
    lst.unlink(missing_ok=True)
    return out
