"""Turns one picked moment into a finished vertical video, in a single ffmpeg pass:
tightened cuts, speaker-tracked crop, punch-in zooms on jump cuts, animated captions, headline,
brand line, loudness-matched audio and an end card."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import captions, card, fetch, reframe, timeline
from .config import FONTS
from .timeline import FPS

W, H = 1080, 1920
CARD_SECONDS = 2.8
XFADE = 0.35

LAYOUTS = {
    # headline on top, square speaker-tracked video in the middle, captions under it
    "framed": {"name": "framed", "box": (1080, 1080), "box_y": 400, "aspect": 1.0, "zoom": 1.10,
               "head_y": 215, "caption_y": 1640, "caption_size": 76, "brand_y": 1830},
    # video fills the screen, hook box for the first seconds, captions in the lower middle
    "full": {"name": "full", "box": (1080, 1920), "box_y": 0, "aspect": 9 / 16, "zoom": 1.12,
             "head_y": 380, "caption_y": 1330, "caption_size": 84, "brand_y": 1835},
}


def probe(video: Path) -> tuple[int, int]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "csv=p=0", str(video)],
                         capture_output=True, text=True, check=True).stdout.strip().split(",")
    return int(out[0]), int(out[1])


def piecewise(points: list[tuple[float, float]], var: str = "t") -> str:
    """ffmpeg expression: the value of the last point whose time is <= var (used inside quotes)."""
    pts: list[tuple[float, float]] = []
    for t, v in points:
        if not pts or v != pts[-1][1]:
            pts.append((t, v))

    def fmt(v):
        return str(v) if isinstance(v, int) else f"{v:.4f}"
    expr = fmt(pts[-1][1])
    for i in range(len(pts) - 2, -1, -1):
        expr = f"if(lt({var},{pts[i + 1][0]:.3f}),{fmt(pts[i][1])},{expr})"
    return expr


def zoom_points(segs) -> list[tuple[float, float]]:
    """Punch in or out on jump cuts (hides the cut, adds energy), never more than every 1.5 s."""
    pts, acc, last_change, level = [(0.0, 0)], 0.0, 0.0, 0
    for i, (s, e) in enumerate(segs):
        if i and acc - last_change >= 1.5:
            level = 1 - level
            pts.append((acc, level))
            last_change = acc
        acc += e - s
    return pts


def render(pick: dict, meta: dict, cfg: dict, out_dir: Path, log=print) -> dict:
    lay = LAYOUTS[cfg["clips"].get("layout", "framed")]
    vid = pick["video_id"]
    src = fetch.video_dir(vid) / "video.mp4"
    sw, sh = probe(src)

    # 1. exact words for this moment
    cache = fetch.video_dir(vid) / f"words_{pick['start']:.0f}_{pick['end']:.0f}.json"
    if cache.exists():
        words = json.loads(cache.read_text())
    else:
        log("  listening to the moment for exact captions")
        try:
            words = fetch.transcribe(src, max(0, pick["start"] - 2), pick["end"] + 2, cfg["engine"]["whisper_model"])
        except Exception as ex:  # Whisper missing or failed: fall back to YouTube's timings
            log(f"  Whisper failed ({ex}), using YouTube captions")
            words = [w for w in fetch.caption_words(vid) if pick["start"] - 2 <= w["s"] <= pick["end"] + 2]
        cache.write_text(json.dumps(words))
    words = timeline.clip_words(words, pick["start"], pick["end"])
    if not words:
        raise RuntimeError("no speech found in this moment")

    # 2. tighten
    segs = timeline.segments(words, pick.get("cut"))
    dur = round(timeline.length(segs), 3)
    owords = timeline.out_words(words, segs)
    f_out = timeline.to_out(segs)

    # 3. reframe
    log("  tracking the speaker")
    bw, bh = lay["box"]
    ch = sh
    cw = int(round(sh * lay["aspect"] / 2) * 2)
    if cw > sw:
        cw, ch = sw - sw % 2, int(round(sw / lay["aspect"] / 2) * 2)
    samples = reframe.analyse(src, segs[0][0], segs[-1][1])
    centres = reframe.plan(samples, cw / sw) or [(segs[0][0], 0.5, 0.4)]
    xs, ys = [], []
    for t, cx, cy in centres:
        o = f_out(t, clamp=True)
        x = int(min(max(cx * sw - cw / 2, 0), sw - cw))
        y = int(min(max(cy * sh - ch * 0.4, 0), sh - ch))
        xs.append((max(0.0, round(o, 3)), x - x % 2))
        ys.append((max(0.0, round(o, 3)), y - y % 2))
    xs[0] = (0.0, xs[0][1])
    ys[0] = (0.0, ys[0][1])
    zp = [(t, round(1 + (lay["zoom"] - 1) * lv, 3)) for t, lv in zoom_points(segs)]

    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        for fnt in FONTS.glob("*.[ot]tf"):
            shutil.copy(fnt, tmp / fnt.name)
        (tmp / "captions.ass").write_text(captions.build(owords, dur, cfg, pick, lay), encoding="utf-8")
        source_credit = meta.get("title", "") + (f" ({meta['channel']})" if meta.get("channel") else "")
        use_card = cfg["clips"].get("end_card", True)
        if use_card:
            card.make(tmp / "card.png", cfg, pick["takeaway"], source_credit)

        pre = timeline.snap(max(0.0, segs[0][0] - 2))
        rel = [(round(s - pre, 4), round(e - pre, 4)) for s, e in segs]
        sel = "+".join(f"gte(t,{s - 0.001:.4f})*lt(t,{e - 0.001:.4f})" for s, e in rel)
        bg = cfg["brand"]["background"].lstrip("#")
        total = dur + (CARD_SECONDS - XFADE if use_card else 0)
        g = [
            f"[0:v]fps={FPS},select='{sel}',setpts=N/{FPS}/TB,"
            f"crop={cw}:{ch}:x='{piecewise(xs)}':y='{piecewise(ys)}',"
            f"zoompan=z='{piecewise(zp, 'it')}':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)*0.3':d=1:s={bw}x{bh}:fps={FPS},"
            f"setsar=1[vid]",
            f"color=c=0x{bg}:s={W}x{H}:r={FPS}:d={dur:.3f}[bg]",
            f"[bg][vid]overlay=0:{lay['box_y']}:shortest=1,ass=captions.ass:fontsdir=.,format=yuv420p,settb=AVTB[main]",
            f"[0:a]asplit={len(rel)}" + "".join(f"[s{i}]" for i in range(len(rel))),
        ]
        for i, (s, e) in enumerate(rel):
            g.append(f"[s{i}]atrim={s:.4f}:{e:.4f},asetpts=PTS-STARTPTS,"
                     f"afade=t=in:d=0.012,afade=t=out:st={max(0, e - s - 0.012):.4f}:d=0.012[a{i}]")
        g.append("".join(f"[a{i}]" for i in range(len(rel))) + f"concat=n={len(rel)}:v=0:a=1,"
                 "highpass=f=70,loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,"
                 f"afade=t=out:st={dur - 0.3:.3f}:d=0.3,apad=whole_dur={total:.3f}[aout]")
        if use_card:
            g.append(f"[1:v]fps={FPS},scale={W}:{H},format=yuv420p,setsar=1,settb=AVTB[card]")
            g.append(f"[main][card]xfade=transition=fade:duration={XFADE}:offset={dur - XFADE:.3f}[vout]")
        else:
            g.append("[main]null[vout]")
        cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{pre:.3f}", "-i", str(src.resolve())]
        if use_card:
            cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{CARD_SECONDS:.2f}", "-i", "card.png"]
        out_dir.mkdir(parents=True, exist_ok=True)
        video_out = (out_dir / "clip.mp4").resolve()
        cmd += ["-filter_complex", ";".join(g), "-map", "[vout]", "-map", "[aout]", "-t", f"{total:.3f}",
                "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-profile:v", "high", "-pix_fmt", "yuv420p",
                "-r", str(FPS), "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(video_out)]
        log("  rendering")
        r = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"ffmpeg failed: {r.stderr[-1500:]}")

    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "1.2", "-i", str(video_out), "-frames:v", "1",
                    "-q:v", "3", str(out_dir / "thumbnail.jpg")], check=False)
    (out_dir / "post.txt").write_text(post_text(pick, meta), encoding="utf-8")
    info = {**pick, "source": {k: meta.get(k) for k in ("id", "url", "title", "channel")},
            "length": round(total, 1), "transcript": " ".join(w["w"] for w in owords)}
    (out_dir / "clip.json").write_text(json.dumps(info, indent=1), encoding="utf-8")
    return info


def post_text(pick: dict, meta: dict) -> str:
    tags = " ".join("#" + re.sub(r"\W", "", t.lstrip("#")) for t in pick.get("hashtags", []))
    credit = f"🎥 Clip: {meta.get('channel') or 'original creator'}, \"{meta.get('title', '')}\" {meta.get('url', '')}"
    return f"{pick['post'].strip()}\n\n{credit.strip()}\n\n{tags}\n"
