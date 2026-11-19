"""The FNCS Pickaxe render style (default; config [edit] style = "fncs"). See STYLE_FNCSPICKAXE.md.

1080x1920, always full screen:
  * facecam strip y 0-500 (head and shoulders), gameplay centre-cropped filling y 500-1920; without a facecam
    the whole frame is a gameplay crop. Never blur or bars.
  * hook: Anton #FFFF00, 9 px black stroke + soft shadow, no box, ~75 px, centred on y 550, max 2 lines, no emoji;
    on from 0 s for 0.6 s per word (min 3 s, max 4.5 s), then a hard cut, and the first caption appears on that frame
  * captions: every spoken word, one at a time, white, 9 px stroke + shadow, same y, slightly bigger than the hook;
    loud / stressed words (6 dB over the speech median) pop in at 120% and settle to 100% in 0.2 s
  * dead air: every no-speech gap > 0.3 s that is quiet (< -35 dB) is cut, keeping 0.08 s padding; no-speech,
    low-motion stretches > 1.5 s play 1.75x (setpts + atempo). Never anything in the payoff.
  * hits: a 0.5 s black-and-white flash on the 1-2 most shocked words, a 1.6x snap punch zoom with a light shake on
    the payoff; each with a loud original SFX (sfx_lib/, synthesized on this Mac), 2-4 per 25 s, the first after
    ~6 s, never in the first 1.5 s (the opening stays a little quieter while the hook is read)
  * loudness: -16 LUFS integrated, true peak <= -0.5 dBTP, no music bed
  * meme cutaways: hook in the code (cutaways=...), off: we have no rights to meme images
"""
from __future__ import annotations

import math
import re
import shutil
import statistics
import subprocess
from pathlib import Path

from .cutter import ENC, _run

W, H = 1080, 1920
CAM_H = 500
SEAM_Y = 550
HOOK_SIZE, CAP_SIZE = 135, 110      # hook: config [edit] hook_size; shrinks to fit (fit_hook)
HOOK_MARGIN = 60                    # px of free space on each side of the hook
HOOK_TOP_CAM = 505                  # with a facecam strip (0-500) the hook starts just under it: never over the face
HOOK_TOP_NOCAM = 160


def fit_hook(text: str, size: int = HOOK_SIZE, max_lines: int = 3, width: int = W - 2 * HOOK_MARGIN,
             min_size: int = 70) -> tuple[list[str], int]:
    """Wrap the hook into at most `max_lines` lines that fit `width` px, shrinking the font only if needed
    (words are never cut). Returns (lines, size)."""
    words = text.split()
    if not words:
        return [], size
    try:
        from PIL import ImageFont
        def width_of(t, sz, _c={}):
            f = _c.get(sz) or _c.setdefault(sz, ImageFont.truetype(str(FONT_FILE), sz))
            return f.getlength(t) + sz * 0.18          # + the outline on both sides
    except Exception:
        def width_of(t, sz):
            return len(t) * sz * 0.48
    sz = size
    while True:
        lines, cur = [], ""
        for w in words:
            cand = (cur + " " + w).strip()
            if cur and width_of(cand, sz) > width:
                lines.append(cur)
                cur = w
            else:
                cur = cand
        lines.append(cur)
        if (len(lines) <= max_lines and all(width_of(l, sz) <= width for l in lines)) or sz <= min_size:
            return lines, sz
        sz -= 5
SFX_LIB = Path(__file__).resolve().parent.parent / "sfx_lib"
FONT_FILE = Path(__file__).resolve().parent.parent / "fonts" / "Anton-Regular.ttf"
STEP = 0.05
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0000FE0F\U0001F1E6-\U0001F1FF‍]")


# ------------------------------------------------------------------ analysis
def fine_levels(path: Path, step: float = STEP) -> list[float]:
    """RMS dB every `step` seconds (8 kHz mono)."""
    n = int(8000 * step)
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-af",
                        f"aresample=8000,asetnsamples=n={n}:p=0,astats=metadata=1:reset=1,"
                        "ametadata=mode=print:key=lavfi.astats.Overall.RMS_level:file=-", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=300)
    out = []
    for line in r.stdout.splitlines():
        if "RMS_level=" in line:
            v = line.split("=", 1)[1].strip()
            out.append(-90.0 if v in ("-inf", "inf", "nan") else max(-90.0, float(v)))
    return out


def _mean(xs, a, b, step=STEP, default=-90.0):
    seg = xs[max(0, int(a / step)):max(0, int(b / step)) + 1]
    return statistics.fmean(seg) if seg else default


def hook_seconds(hook: str) -> float:
    n = len(re.findall(r"[A-Za-z0-9']+", hook or ""))
    return round(max(3.0, min(4.5, 0.6 * n)), 2)


def timeline(duration: float, words, levels, motion, action: float | None, motion_step: float = 0.5,
             gap: float = 0.3, pad: float = 0.08, quiet_db: float = -35.0, ramp_after: float = 1.5,
             ramp: float = 1.75, protect_before: float = 2.5, min_keep: float = 8.0) -> list[tuple[float, float, float]]:
    """[(start, end, speed)] of what stays: quiet no-speech gaps are cut, low-motion no-speech stretches sped up,
    the payoff (protect_before s before the action to the end) always stays real-time."""
    limit = (action - protect_before) if action is not None else duration - 3.0
    limit = max(0.0, min(duration, limit))
    ws = sorted((s, e) for s, e, _ in words)
    gaps, t = [], 0.0
    for s, e in ws + [(limit, limit)]:
        if s - t > gap and t < limit:
            gaps.append((t + (pad if t > 0 else 0), min(s, limit) - pad))
        t = max(t, e)
    m_med = statistics.median(motion) if motion else 0
    plan = []
    for a, b in gaps:
        if b - a <= 0.05:
            continue
        if _mean(levels, a, b) < quiet_db:
            plan.append((a, b, 0.0))                             # cut
        elif b - a > ramp_after and motion and \
                statistics.fmean(motion[int(a / motion_step):int(b / motion_step) + 1] or [m_med]) < m_med:
            plan.append((a, b, ramp))                            # speed up
    cut_total = sum(b - a for a, b, sp in plan if sp == 0) + sum((b - a) * (1 - 1 / sp) for a, b, sp in plan if sp > 0)
    if duration - cut_total < min_keep:
        plan = [p for p in plan if p[2] > 0]                     # too short: keep the pauses, only speed up
    segs, t = [], 0.0
    for a, b, sp in sorted(plan):
        if a > t:
            segs.append((round(t, 3), round(a, 3), 1.0))
        if sp > 0:
            segs.append((round(a, 3), round(b, 3), sp))
        t = b
    if t < duration:
        segs.append((round(t, 3), round(duration, 3), 1.0))
    return segs or [(0.0, duration, 1.0)]


def remap(t: float | None, segs) -> float | None:
    """Original time -> time in the edited clip (a time inside a cut lands where the cut is)."""
    if t is None:
        return None
    out = 0.0
    for a, b, sp in segs:
        if t < a:
            return out
        if t <= b:
            return out + (t - a) / sp
        out += (b - a) / sp
    return out


def plan_hits(duration: float, action: float | None, words, word_db: dict, per_25s: float = 3.0,
              first_after: float = 6.0) -> list[tuple[float, str, str]]:
    """[(time, sfx, visual)]: the payoff gets the boom + punch zoom; the 1-2 most shocked (loudest stressed)
    words get a flash + hit. 2-4 per 25 s; nothing before 1.5 s, the first not before ~first_after."""
    if per_25s <= 0:
        return []
    n = max(2, min(4, round(duration / 25 * per_25s)))
    hits = []
    if action is not None and 1.5 <= action <= duration:
        hits.append((round(action, 2), "boom", "punch"))
    start = min(first_after, max(1.5, duration * 0.3))
    loud = sorted(((db, s) for (s, e, w), db in zip(words, [word_db.get(i) for i in range(len(words))])
                   if db is not None and s >= start and (action is None or abs(s - action) > 1.0)), reverse=True)
    for db, s in loud:
        if len(hits) >= min(n, 3) or sum(1 for h in hits if h[2] == "flash") >= 2:
            break
        if all(abs(s - h[0]) >= 1.5 for h in hits):
            hits.append((round(s, 2), ["bass_hit", "impact"][len(hits) % 2], "flash"))
    return sorted(hits)


# ------------------------------------------------------------------ text
def _t(sec: float) -> str:
    sec = max(0.0, sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02}:{s:05.2f}"


def build_ass(path: Path, *, duration: float, words, hook: str, stressed: set, credit: str = "",
              censor=None, font: str = "Anton", hook_size: int = HOOK_SIZE, cam: bool = True) -> Path:
    def clean(x):
        return _EMOJI.sub("", x).replace("{", "(").replace("}", ")").replace("\\", "/").strip()
    lines = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0",
             "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
             "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
             "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
             "Alignment, MarginL, MarginR, MarginV, Encoding",
             "Style: Hook,{font},{HOOK_SIZE},&H0000FFFF,&H0000FFFF,&H00000000,&H64000000,0,0,0,0,100,100,1,0,1,{OUTLINE},{SHADOW},8,60,60,0,1",
             f"Style: Cap,{font},{CAP_SIZE},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,1,0,1,9,3,5,60,60,0,1",
             "Style: Credit,Arial,32,&H30FFFFFF,&H30FFFFFF,&H90000000,&H00000000,1,0,0,0,100,100,1,0,1,2,0,2,40,40,300,1",
             "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]

    def ev(st, a, b, txt, layer=0):
        lines.append(f"Dialogue: {layer},{_t(a)},{_t(max(b, a + 0.04))},{st},,0,0,0,,{txt}")
    h = clean(hook).upper()
    h_end = min(duration, hook_seconds(h)) if h else 0.0
    lines_h, hsz = fit_hook(h, hook_size) if h else ([], hook_size)
    for i, l in enumerate(lines):          # the hook style's size and outline follow the fitted size
        if l.startswith("Style: Hook,"):
            lines[i] = (l.replace("{font}", font).replace("{HOOK_SIZE}", str(hsz))
                        .replace("{OUTLINE}", str(max(4, round(9 * hsz / 100)))).replace("{SHADOW}", str(max(2, round(3 * hsz / 100)))))
    if h:
        top = HOOK_TOP_CAM if cam else HOOK_TOP_NOCAM
        ev("Hook", 0, h_end, rf"{{\an8\pos(540,{top})}}" + r"\N".join(lines_h), 2)
    if credit:
        ev("Credit", 0, duration, clean(credit))
    ws = [(s, e, clean(censor(w) if censor else w).upper(), i) for i, (s, e, w) in enumerate(words) if clean(w)]
    shown = [x for x in ws if x[1] > h_end]
    for k, (s, e, txt, i) in enumerate(shown):
        a = max(s, h_end) if k else h_end          # the first caption takes over on the hook's last frame
        nxt = shown[k + 1][0] if k + 1 < len(shown) else duration
        b = min(duration, nxt if nxt - e < 0.35 else e + 0.2)
        pop = r"\fscx120\fscy120\t(0,200,\fscx100\fscy100)" if i in stressed else ""
        ev("Cap", a, b, rf"{{\pos(540,{SEAM_Y}){pop}}}" + txt, 1)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# ------------------------------------------------------------------ render
def _zoom_crop(out_w: int, out_h: int, punches, pan=(0.0, 0.0)) -> str:
    """Snap punch zooms [(t, amount, hold)] with a light shake, then crop back to out_w x out_h."""
    terms = [f"{a}*between(t\\,{t:.2f}\\,{t + hold:.2f})" for t, a, hold in punches]
    z = "(1+" + "+".join(terms) + ")" if terms else "1"
    shake = "+".join(f"8*sin(70*t)*between(t\\,{t:.2f}\\,{t + 0.35:.2f})" for t, _, _ in punches) or "0"
    px, py = max(-1.0, min(1.0, pan[0])), max(-1.0, min(1.0, pan[1]))
    return (f"scale=w='2*trunc({out_w}*{z}/2)':h='2*trunc({out_h}*{z}/2)':eval=frame:flags=lanczos,"
            f"crop={out_w}:{out_h}:'(iw-{out_w})/2*(1+{px:.3f})+{shake}':'(ih-{out_h})/2*(1+{py:.3f})'")


MAX_UPSCALE = 2.4          # never enlarge the source more than this (punch zoom included): beyond it, it's blur


def strip_crop(cam, src_w: int = 1280, src_h: int = 720) -> list[float]:
    """The facecam strip (1080x500) crop, as frame fractions, from the 16:9 cam window around the head:
    exactly the strip's shape (no extra centre-crop that cuts heads), head and shoulders centred with margin."""
    fx, fy, fw, fh = cam
    hh = fh / 1.6                              # cam_window is the head box grown 1.6x
    cx, cy = fx + fw / 2, fy + fh / 2
    aspect = (W / CAM_H) * src_h / src_w       # strip width / height in frame-fraction units
    h = min(1.0, hh / 0.55)                    # the head is ~55% of the strip height: shoulders + room above
    w = h * aspect
    if w > fw * 1.1:                           # a small webcam overlay: don't spill into the gameplay beside it,
        w = fw * 1.1                           # as long as the whole head still fits with some margin
        h = max(w / aspect, hh / 0.85)
        w = h * aspect
    if w > 1.0:
        w, h = 1.0, 1.0 / aspect
    y = min(max(0.0, cy - hh / 2 - 0.16 * h), 1.0 - h)     # a little headroom over the hair
    x = min(max(0.0, cx - w / 2), 1.0 - w)
    if fy <= 0.001:                            # the cam window was pinned to the top edge: so is the head
        y = 0.0
    if fy + fh >= 0.999:
        y = 1.0 - h
    if fx <= 0.001:
        x = 0.0
    if fx + fw >= 0.999:
        x = 1.0 - w
    return [round(x, 4), round(y, 4), round(w, 4), round(h, 4)]


def _src_size(path: Path) -> tuple[int, int]:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    try:
        w, h = (int(x) for x in r.stdout.strip().split(",")[:2])
        return w, h
    except ValueError:
        return 1280, 720


def render(horizontal: Path, *, words=(), hook: str = "", credit: str = "", action_time: float | None = None,
           facecam=None, game_zoom: float = 1.0, pan=(0.0, 0.0), censor=None, sfx: bool = True,
           hits_per_25s: float = 3.0, cut_dead_air: bool = True, speed_up: float = 1.75,
           punch: float = 0.6, cutaways=None, hook_size: int = HOOK_SIZE) -> Path:
    from .tighten import motion as _motion
    from .editor import _duration, _has_audio
    folder = horizontal.parent
    dur0 = _duration(horizontal)
    has_a = _has_audio(horizontal)
    words = [tuple(w) for w in words]
    lv = fine_levels(horizontal) if has_a else []
    segs = [(0.0, dur0, 1.0)]
    if has_a and (cut_dead_air or speed_up > 1):
        mv = _motion(horizontal) if speed_up > 1 else []
        segs = timeline(dur0, words, lv, mv, action_time, ramp=speed_up if speed_up > 1 else 1.0)
        if not cut_dead_air:
            segs = [s for s in segs if s[2] > 0]
    # per-word loudness (original time) -> stressed words pop, the loudest get the flashes
    wdb = {i: _mean(lv, s, max(e, s + STEP)) for i, (s, e, _) in enumerate(words)} if lv else {}
    sp_med = statistics.median(wdb.values()) if wdb else 0
    stressed = {i for i, db in wdb.items() if db > sp_med + 6}
    edited = [(remap(s, segs), remap(e, segs), w) for s, e, w in words]
    act = remap(action_time, segs)
    dur = remap(dur0, segs)
    hits = plan_hits(dur, act, edited, {i: wdb[i] for i in stressed}, hits_per_25s) if sfx else []
    sw, sh = _src_size(horizontal)
    base_up = ((H - CAM_H) if facecam else H) * max(1.0, game_zoom) / max(1, sh)
    punch = min(punch, max(0.0, MAX_UPSCALE / base_up - 1))    # low-res source: smaller (or no) punch zoom
    punches = [(t, punch, 1.1) for t, _, vis in hits if vis == "punch"] if punch >= 0.12 else []
    flashes = [t for t, _, vis in hits if vis == "flash"]

    tmp_fonts = folder / "_fonts"
    fontsdir = ""
    if FONT_FILE.exists():
        tmp_fonts.mkdir(exist_ok=True)
        shutil.copy(FONT_FILE, tmp_fonts / FONT_FILE.name)
        fontsdir = ":fontsdir=_fonts"
    build_ass(folder / "edit.ass", duration=dur, words=edited, hook=hook, stressed=stressed, credit=credit,
              censor=censor, hook_size=hook_size, cam=bool(facecam))

    # 1. the edited timeline (cuts + speed-ups)
    parts, labels = [], ""
    for i, (a, b, sp) in enumerate(segs):
        parts.append(f"[0:v]trim={a:.3f}:{b:.3f},setpts=(PTS-STARTPTS)/{sp:.3f}[sv{i}]")
        if has_a:
            parts.append(f"[0:a]atrim={a:.3f}:{b:.3f},asetpts=PTS-STARTPTS" + (f",atempo={sp:.3f}" if sp != 1 else "") + f"[sa{i}]")
        labels += f"[sv{i}]" + (f"[sa{i}]" if has_a else "")
    graph = ";".join(parts) + f";{labels}concat=n={len(segs)}:v=1:a={1 if has_a else 0}[base]" + ("[basea]" if has_a else "") + ";"
    # 2. layout: facecam strip on top, gameplay fills the rest (or the whole frame), punch zooms on the game
    gz = max(1.0, game_zoom)
    if facecam:
        fx, fy, fw, fh = strip_crop(facecam, sw, sh)
        gh = H - CAM_H
        graph += (f"[base]split=2[b][c];"
                  f"[b]crop=iw*{fw:.4f}:ih*{fh:.4f}:iw*{fx:.4f}:ih*{fy:.4f},scale={W}:{CAM_H}:flags=lanczos,setsar=1[face];"
                  f"[c]scale=-2:{2 * round(gh * gz / 2)}:flags=lanczos,crop={W}:{gh},{_zoom_crop(W, gh, punches, pan)}[game];"
                  f"[face][game]vstack")
    else:
        graph += f"[base]scale=-2:{2 * round(H * gz / 2)}:flags=lanczos,crop={W}:{H},{_zoom_crop(W, H, punches, pan)}"
    if flashes:
        graph += ",hue=s=0:enable='" + "+".join(f"between(t,{t:.2f},{t + 0.5:.2f})" for t in flashes) + "'"
    graph += f",scale=out_range=tv,format=yuv420p,subtitles=edit.ass{fontsdir}[v]"
    if cutaways:
        pass        # meme cutaway cards: not used (no rights to meme images); keep the hook here
    inputs = ["-i", horizontal.name]
    amap = []
    if has_a:
        fmt = "aformat=sample_rates=48000:channel_layouts=stereo"
        graph += f";[basea]{fmt},volume=enable='lt(t,1.5)':volume=0.8[m]"      # quieter while the hook is read
        mix = ["[m]"]
        speech_db = statistics.median(wdb.values()) if wdb else -25.0
        gain_db = max(-12.0, min(6.0, (speech_db + 8.5) - (-12.0)))           # hits ~+8.5 dB over speech
        for k, (t, name, _) in enumerate(hits):
            f = SFX_LIB / f"{name}.wav"
            if not f.exists():
                continue
            inputs += ["-i", str(f)]
            graph += f";[{len(inputs) // 2 - 1}:a]{fmt},adelay={int(t * 1000)}:all=1,volume={gain_db:.1f}dB[x{k}]"
            mix.append(f"[x{k}]")
        graph += (f";{''.join(mix)}amix=inputs={len(mix)}:duration=first:normalize=0,"
                  "loudnorm=I=-16:TP=-2.0:LRA=11,aresample=48000,alimiter=limit=0.84:level=disabled[aout]")
        amap = ["-map", "[aout]"]
    out = folder / "vertical.mp4"
    tmp = folder / ".vertical.rendering.mp4"     # the page never sees a half-written file
    try:
        for attempt in (1, 2):
            _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs, "-filter_complex", graph,
                  "-map", "[v]", *amap, "-t", f"{dur:.3f}", *ENC, tmp.name], cwd=folder)
            problem = verify_video(tmp, dur)
            if not problem:
                break
            if attempt == 2:
                raise RuntimeError(f"render failed its playback check twice: {problem}")
        import os as _os
        _os.replace(tmp, out)
    finally:
        shutil.rmtree(tmp_fonts, ignore_errors=True)
        tmp.unlink(missing_ok=True)
    return out


def verify_video(path: Path, expect: float | None = None) -> str:
    """'' if the file plays end to end: decodes without errors, audio and video the same length (within
    0.25 s), and as long as expected. Otherwise what is wrong."""
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,duration",
                        "-of", "json", str(path)], capture_output=True, text=True)
    try:
        import json as _j
        j = _j.loads(r.stdout)
        d = float(j["format"]["duration"])
        sd = {x["codec_type"]: float(x.get("duration") or d) for x in j["streams"]}
    except Exception:
        return "unreadable (" + (r.stderr.strip()[:80] or "no streams") + ")"
    if "video" not in sd:
        return "no video stream"
    if "audio" in sd and abs(sd["audio"] - sd["video"]) > 0.25:
        return f"audio {sd['audio']:.2f} s vs video {sd['video']:.2f} s"
    if expect and d < expect - 0.5:
        return f"only {d:.2f} s of {expect:.2f} s"
    dec = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True, text=True)
    if dec.returncode != 0 or "error" in dec.stderr.lower():
        return "decode errors: " + dec.stderr.strip()[:120]
    return ""
