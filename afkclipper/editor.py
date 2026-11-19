"""The "viral edit": turns a raw 16:9 clip into a finished vertical short.

What it adds (each can be switched off in config.toml under [edit]):
  * Hook text at the top, 3-6 words, white box with black text, pops in at the start
  * Word-by-word captions: big bold white text, black outline, the word being spoken in
    yellow and slightly bigger, key words in green
  * Zoom punch-in on the moment of action (chat reacts a few seconds after it happens)
  * A bass "boom" sound effect at that same moment (or your own sound from the sfx/ folder)
  * Streamer credit (twitch.tv/name) so viewers know who it is
  * Layouts: "blur" (full gameplay on a blurred background), "crop" (fill the screen),
    or "split" (streamer's facecam on top, gameplay below; needs the facecam position)
  * Optional end text like "FOLLOW FOR MORE"
"""
from __future__ import annotations

import random
import re
import shutil
import subprocess
from pathlib import Path

from .hookimg import has_emoji, hook_png
from .cutter import ENC, _run

W, H = 1080, 1920
FONT_DIR = Path(__file__).resolve().parent.parent / "fonts"
YELLOW, GREEN, WHITE, BLACK = "&H0000FFFF", "&H0000FF00", "&H00FFFFFF", "&H00000000"
FALLBACK_HOOKS = ["WAIT FOR IT...", "CHAT WENT CRAZY", "NOBODY EXPECTED THIS", "THIS IS INSANE",
                  "WATCH TILL THE END", "NO WAY THIS HAPPENED"]
AUDIO_EXT = (".mp3", ".wav", ".ogg", ".m4a", ".flac")
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0000FE0F\U0001F1E6-\U0001F1FF]")

# where text goes for each layout (ASS MarginV in pixels from top/bottom)
LAYOUT_POS = {
    "blur": {"hook": 330, "caps": 470, "credit": 340},
    "crop": {"hook": 220, "caps": 560, "credit": 150},
    "split": {"hook": 80, "caps": 1000, "credit": 60},
    # stack: hook band on top, facecam 1080x608 below it, gameplay 1080x1080 at the bottom; captions on the
    # gameplay (never over the face), credit clear of the TikTok / YouTube buttons
    "stack": {"hook": 60, "caps": 420, "credit": 300},
}
STACK_TOP = 220            # hook band height
STACK_CAM_H = 608           # facecam panel (16:9 at full width)
# "fncs" style (STYLE_FNCSPICKAXE.md): facecam strip on top, gameplay filling everything below (no blur,
# no bars), hook = yellow heavy caps with a black outline centred on the seam, gone after ~0.8 s a word,
# then one-word captions in the same place. Without a facecam: gameplay cropped to fill 9:16, white hook up top.
FNCS_YELLOW = (245, 238, 0, 255)
FNCS_CAM_H = 528            # facecam strip: ~27.5% of the height (owner's measurement of the reference)
SFX_LIB = Path(__file__).resolve().parent.parent / "sfx_lib"
FNCS = {"seam": FNCS_CAM_H, "top_hook_y": 190, "caps_y_nocam": 1180, "hook_size": 92, "cap_size": 112}


def hook_seconds(hook: str) -> float:
    """How long the hook stays: ~0.55 s per word (about 4 s for 7 words), at least 1.5 s, then it cuts off."""
    n = len(re.findall(r"[A-Za-z0-9']+", hook or ""))
    return round(max(1.5, min(4.5, 0.55 * n)), 2)


def sfx_plan(duration: float, action: float | None, audio=(), step: float = 0.25, words=(),
             every: float = 3.5, cuts=()) -> list[tuple[float, str, str]]:
    """[(time, sound, visual)]: big hits about every `every` s through the clip, placed on real events
    (the payoff, loud spikes, cuts, else the nearest spoken word), each paired with a visual hit
    (flash or zoom); small whooshes between them. Sounds are original (sfx_lib/)."""
    import statistics
    if every <= 0 or duration < 3:
        return []
    cands = [c for c in cuts if 0.8 <= c <= duration - 0.8]
    if audio:
        med = statistics.median(audio)
        for i in range(1, len(audio) - 1):
            if audio[i] >= med + 10 and audio[i] >= audio[i - 1] and audio[i] >= audio[i + 1]:
                cands.append(i * step)
    starts = [a for a, _, _ in words]
    hits = [action] if action is not None and 0.3 <= action <= duration - 0.3 else []
    t = 1.2
    while t <= duration - 1.0:
        if all(abs(t - h) >= every * 0.6 for h in hits):
            near = [c for c in cands if abs(c - t) <= every / 2 and all(abs(c - h) >= every * 0.6 for h in hits)]
            near = near or [w for w in starts if abs(w - t) <= every / 2 and all(abs(w - h) >= every * 0.6 for h in hits)]
            hits.append(min(near, key=lambda c: abs(c - t)) if near else t)
        t += every
    hits = sorted(round(h, 2) for h in hits)
    sounds = ["bass_hit", "impact", "scratch", "bass_hit", "impact"]
    out, k = [], 0
    for h in hits:
        if action is not None and abs(h - action) < 0.01:
            out.append((h, "boom", "zoom"))
        else:
            out.append((h, sounds[k % len(sounds)], "flash" if k % 2 == 0 else "punch"))
            k += 1
    for a, b in zip(hits, hits[1:]):
        if b - a >= 2.5:
            out.append((round(b - 0.55, 2), "whoosh", ""))
    return sorted(out)


def speed_plan(duration: float, words=(), audio=(), action: float | None = None, step: float = 0.25,
               speed: float = 1.6, min_len: float = 2.0, protect_before: float = 2.5) -> list[tuple[float, float, float]]:
    """Segments [(start, end, speed)] covering the clip: stretches with no speech AND below-median audio,
    at least min_len long, play `speed` times faster. Never anything from protect_before seconds before the
    action to the end (the payoff and the reaction stay real-time)."""
    import statistics
    if speed <= 1.0 or duration <= 0 or not audio:
        return [(0.0, duration, 1.0)]
    limit = (action - protect_before) if action is not None else duration - 4.0
    med = statistics.median(audio)
    talk = [(s - 0.3, e + 0.3) for s, e, _ in words]
    slow = []
    t, cur = 0.0, None
    while t < min(limit, duration):
        i = int(t / step)
        quiet = i < len(audio) and audio[i] < med
        silent = not any(a <= t <= b for a, b in talk)
        if quiet and silent:
            cur = cur if cur is not None else t
        elif cur is not None:
            if t - cur >= min_len:
                slow.append((cur, t))
            cur = None
        t = round(t + step, 4)
    if cur is not None and min(limit, duration) - cur >= min_len:
        slow.append((cur, min(limit, duration)))
    segs, t = [], 0.0
    for a, b in slow:
        if a > t:
            segs.append((round(t, 2), round(a, 2), 1.0))
        segs.append((round(a, 2), round(b, 2), speed))
        t = b
    if t < duration:
        segs.append((round(t, 2), round(duration, 2), 1.0))
    return segs or [(0.0, duration, 1.0)]


def remap_speed(t: float | None, segs) -> float | None:
    """A time in the original clip -> its time after the speed-ups."""
    if t is None:
        return None
    out = 0.0
    for a, b, sp in segs:
        if t <= b:
            return out + max(0.0, t - a) / sp
        out += (b - a) / sp
    return out


SWEARS = re.compile(r"\b(f+u+c+k\w*|sh+i+t+\w*|bitch\w*|ass(hole)?s?|damn|dick\w*|pussy|cunt|bastard|motherf\w*)\b", re.I)


def censor_word(text: str) -> str:
    """F**K style: keep first and last letter so it stays readable but platform-safe."""
    return SWEARS.sub(lambda m: m.group(0)[0] + "*" * max(1, len(m.group(0)) - 2) + (m.group(0)[-1] if len(m.group(0)) > 2 else ""), text)


def clean(text: str) -> str:
    """Burned-in text: no emoji (they render as boxes), no ASS control chars."""
    return _EMOJI.sub("", text).replace("{", "(").replace("}", ")").replace("\\", "/").strip()


def _t(sec: float) -> str:
    sec = max(0.0, sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02}:{s:05.2f}"


def chunk_words(words, max_words=3, max_dur=1.4):
    chunks, cur = [], []
    for w in words:
        if cur and (len(cur) >= max_words or w[1] - cur[0][0] > max_dur):
            chunks.append(cur)
            cur = []
        cur.append(w)
        if w[2].strip().endswith((".", "?", "!", ",")):
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    return chunks


def build_ass(path: Path, *, duration: float, words=(), hook: str = "", highlights=(), credit: str = "",
              cta: str = "", layout: str = "blur", font: str = "Anton", caption_size: int = 110,
              hook_size: int = 100, censor: bool = True, style: str = "classic") -> Path:
    """words: list of (start, end, text) in clip time."""
    if style == "fncs":
        return _build_ass_fncs(path, duration=duration, words=words, hook=hook, credit=credit, layout=layout,
                               font=font, censor=censor)
    pos = LAYOUT_POS.get(layout, LAYOUT_POS["blur"])
    hl = {re.sub(r"\W", "", h).upper() for h in highlights if h}
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0",
        "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
        "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        # BorderStyle 3 = opaque box drawn in OutlineColour: black text on a white box
        f"Style: Hook,{font},{hook_size},{BLACK},{BLACK},{WHITE},{WHITE},0,0,0,0,100,100,1,0,3,14,0,8,90,90,{pos['hook']},1",
        f"Style: Cap,{font},{caption_size},{WHITE},{WHITE},{BLACK},&H80000000,0,0,0,0,100,100,2,0,1,7,3,2,60,60,{pos['caps']},1",
        f"Style: Credit,Arial,36,&H30FFFFFF,&H30FFFFFF,&H90000000,&H00000000,1,0,0,0,100,100,1,0,1,2,0,2,40,40,{pos['credit']},1",
        f"Style: CTA,{font},90,{WHITE},{WHITE},{BLACK},{BLACK},0,0,0,0,100,100,2,0,1,7,0,5,80,80,0,1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    # Whisper sometimes gives a word zero length; a zero-length event makes libass drop the hook for the
    # whole clip, so every event lasts at least 0.04 s (2 centiseconds after rounding).
    ev = lambda st, a, b, txt, layer=0: lines.append(
        f"Dialogue: {layer},{_t(a)},{_t(max(b, a + 0.04))},{st},,0,0,0,,{txt}")

    hook = clean(hook).upper()
    if hook:
        pop = r"{\fscx60\fscy60\t(0,120,\fscx108\fscy108)\t(120,220,\fscx100\fscy100)}"
        ev("Hook", 0, duration, pop + hook, 2)
    if credit:
        ev("Credit", 0, duration, clean(credit))

    words = [(s, e, (censor_word(clean(t)) if censor else clean(t)).upper()) for s, e, t in words if clean(t)]
    chunks = chunk_words(words)
    for ci, ch in enumerate(chunks):
        nxt_start = chunks[ci + 1][0][0] if ci + 1 < len(chunks) else duration
        for wi, (s, e, _) in enumerate(ch):
            end = ch[wi + 1][0] if wi + 1 < len(ch) else (nxt_start if nxt_start - e < 0.4 else e + 0.25)
            parts = []
            for wj, (_, _, txt) in enumerate(ch):
                key = re.sub(r"\W", "", txt)
                if wj == wi:
                    parts.append(rf"{{\c{YELLOW}\fscx112\fscy112}}{txt}{{\c{WHITE}\fscx100\fscy100}}")
                elif key in hl:
                    parts.append(rf"{{\c{GREEN}}}{txt}{{\c{WHITE}}}")
                else:
                    parts.append(txt)
            ev("Cap", s, min(end, duration), " ".join(parts), 1)

    if cta and duration > 4:
        ev("CTA", duration - 1.8, duration, r"{\fad(150,0)}" + clean(cta).upper(), 3)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _ass_head(font: str, styles: list[str]) -> list[str]:
    return ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0",
            "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
            "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding", *styles,
            "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]


def _build_ass_fncs(path: Path, *, duration: float, words=(), hook: str = "", credit: str = "",
                    layout: str = "stack", font: str = "Anton", censor: bool = True) -> Path:
    """FNCS style: plain outlined hook (no box) that leaves after hook_seconds(), then one word at a time."""
    cam = layout == "stack"
    hook_y = FNCS["seam"] if cam else FNCS["top_hook_y"]
    cap_y = FNCS["seam"] if cam else FNCS["caps_y_nocam"]
    hook_col = "&H0000EEF5" if cam else WHITE          # yellow on the seam, white on full-screen gameplay
    lines = _ass_head(font, [
        f"Style: Hook,{font},{FNCS['hook_size']},{hook_col},{hook_col},{BLACK},&H00000000,0,0,0,0,100,100,1,0,1,8,0,5,70,70,0,1",
        f"Style: Cap,{font},{FNCS['cap_size']},{WHITE},{WHITE},{BLACK},&H80000000,0,0,0,0,100,100,1,0,1,8,2,5,60,60,0,1",
        "Style: Credit,Arial,34,&H30FFFFFF,&H30FFFFFF,&H90000000,&H00000000,1,0,0,0,100,100,1,0,1,2,0,2,40,40,300,1",
    ])
    ev = lambda st, a, b, txt, layer=0: lines.append(
        f"Dialogue: {layer},{_t(a)},{_t(max(b, a + 0.04))},{st},,0,0,0,,{txt}")
    hook_txt = clean(hook).upper()
    h_end = hook_seconds(hook_txt) if hook_txt else 0.0
    if hook_txt:
        ev("Hook", 0, min(duration, h_end), rf"{{\pos(540,{hook_y})}}" + hook_txt, 2)
    if credit:
        ev("Credit", 0, duration, clean(credit))
    ws = [(s, e, (censor_word(clean(t)) if censor else clean(t)).upper()) for s, e, t in words if clean(t)]
    for i, (s, e, txt) in enumerate(ws):
        if e <= h_end:
            continue                                   # no captions while the hook is on screen
        nxt = ws[i + 1][0] if i + 1 < len(ws) else duration
        end = min(duration, nxt if nxt - e < 0.35 else e + 0.2)
        ev("Cap", max(s, h_end), end, rf"{{\pos(540,{cap_y})}}" + txt, 1)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _zoom(out_w: int, out_h: int, at: float | None, amount: float, length: float = 2.0) -> str:
    """Scale up by `amount` from time `at` for `length` s (fast ease in), then crop back to size."""
    if at is None or amount <= 0:
        return f"scale={out_w}:{out_h}"
    z = f"(1+{amount}*between(t\\,{at:.2f}\\,{at + length:.2f})*min(1\\,(t-{at:.2f})/0.12))"
    return (f"scale=w='2*trunc({out_w}*{z}/2)':h='2*trunc({out_h}*{z}/2)':eval=frame,"
            f"crop={out_w}:{out_h}:(iw-{out_w})/2:(ih-{out_h})/2")


def _has_audio(path: Path) -> bool:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return bool(r.stdout.strip())


def _duration(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    return float(r.stdout.strip() or 0)


def render(horizontal: Path, *, words=(), hook="", highlights=(), credit="", action_time: float | None = None,
           layout="blur", facecam=None, zoom=0.18, sfx=True, sfx_dir: Path | None = None, sfx_volume=0.7,
           cta="", caption_size=100, censor=True, fill: float = 1.45, music_dir: Path | None = None,
           music_volume: float = 0.12, crop_x: int | None = None, game_zoom: float = 1.0,
           pan: tuple = (0.0, 0.0), music_file: Path | None = None, duck: bool = True,
           style: str = "classic", speed_up: float = 0.0, sfx_every: float = 3.5, punch: float | None = None,
           hook_size: int | None = None) -> Path:
    """Write vertical.mp4 next to horizontal.mp4 with all the viral edits.
    fill: in the blur layout, how much bigger than "fit the width" the gameplay is shown (1.0 = whole
    frame, small; 1.45 = 45% bigger with the far left and right edges cropped off)."""
    if style == "fncs":      # the FNCS Pickaxe look lives in fncs.py (STYLE_FNCSPICKAXE.md)
        from . import fncs as _f
        return _f.render(horizontal, words=words, hook=hook, credit=credit, action_time=action_time,
                         facecam=facecam if layout in ("stack", "split") else None, game_zoom=game_zoom, pan=pan,
                         censor=censor_word if censor else None, sfx=sfx, hits_per_25s=sfx_every,
                         speed_up=speed_up, **({} if punch is None else {"punch": punch}),
                         **({} if not hook_size else {"hook_size": int(hook_size)}))
    folder = horizontal.parent
    duration = _duration(horizontal)
    if layout == "split" and not facecam:
        layout = "blur"   # can't do split without knowing where the facecam is
    fncs = style == "fncs"
    if fncs:
        layout = "stack" if (facecam and layout in ("stack", "split")) else "crop"   # always full screen
    # speed up slow stretches (no speech, quiet), never the payoff / reaction
    segs = [(0.0, duration, 1.0)]
    if speed_up and speed_up > 1.0 and _has_audio(horizontal):
        try:
            from .audio import levels as _levels, STEP as _STEP
            segs = speed_plan(duration, words, _levels(horizontal), action_time, _STEP, speed_up)
        except Exception:
            segs = [(0.0, duration, 1.0)]
    sped = any(sp > 1.0 for _, _, sp in segs)
    if sped:
        words = [(remap_speed(a, segs), remap_speed(b, segs), w) for a, b, w in words]
        action_time = remap_speed(action_time, segs)
        duration = remap_speed(duration, segs)

    font_file = FONT_DIR / "Anton-Regular.ttf"
    tmp_fonts = folder / "_fonts"
    font = "Impact"
    if font_file.exists():
        tmp_fonts.mkdir(exist_ok=True)
        shutil.copy(font_file, tmp_fonts / font_file.name)
        font = "Anton"
    hook_img = None
    if hook and has_emoji(hook):        # emoji can't be burned in as subtitles, so draw the hook as an image
        if fncs:
            hook_img = hook_png(hook, folder / "hook.png", font_file, size=FNCS["hook_size"], plain=True,
                                fill=FNCS_YELLOW if layout == "stack" else (255, 255, 255, 255), stroke=8)
        else:
            hook_img = hook_png(hook, folder / "hook.png", font_file)
    build_ass(folder / "edit.ass", duration=duration, words=words, hook=hook if (fncs or not hook_img) else "",
              highlights=highlights, credit=credit, cta=cta, layout=layout, font=font, caption_size=caption_size,
              censor=censor, style=style)
    if fncs and hook_img:      # the image carries the hook (with emoji); keep the subtitle hook out
        build_ass(folder / "edit.ass", duration=duration, words=words, hook="", highlights=highlights,
                  credit=credit, cta=cta, layout=layout, font=font, caption_size=caption_size, censor=censor,
                  style=style)
        # captions must still wait for the hook to leave: re-add an invisible hook-length gap
        _hold_captions(folder / "edit.ass", hook_seconds(hook))

    hits = []
    if fncs and sfx and sfx_every and _has_audio(horizontal) and SFX_LIB.exists():
        try:
            from .audio import levels as _levels, STEP as _STEP
            lv = _levels(horizontal)
            if sped:   # levels are in original time: move peaks onto the sped-up timeline
                lv = []
            cuts = [remap_speed(a, segs) for a, _, _ in segs[1:]] if sped else []
            hits = sfx_plan(duration, action_time, lv, _STEP, words, sfx_every, cuts)
        except Exception:
            hits = []
    punches = ([(action_time, zoom, 2.0)] if action_time is not None and zoom else []) + \
              [(t, 0.12, 0.35) for t, _, vis in hits if vis == "punch"]
    flashes = [t for t, _, vis in hits if vis == "flash"]
    flash = (",hue=s=0:enable='" + "+".join(f"between(t,{t:.2f},{t + 0.12:.2f})" for t in flashes) + "'") if flashes else ""
    hook_limit = H
    if layout == "split":
        fx, fy, fw, fh = facecam
        top_h, game_h = 640, H - 640
        v = (f"[0:v]split[a][b];"
             f"[a]crop=iw*{fw}:ih*{fh}:iw*{fx}:ih*{fy},scale={W}:{top_h}:force_original_aspect_ratio=increase,"
             f"crop={W}:{top_h}[face];"
             f"[b]scale=-2:{game_h},crop={W}:{game_h},{_zoom(W, game_h, action_time, zoom)}[game];"
             f"[face][game]vstack")
    elif fncs and layout == "stack" and facecam:
        fx, fy, fw, fh = facecam
        game_h = H - FNCS_CAM_H
        v = (f"[0:v]split=2[b][c];"
             f"[b]crop=iw*{fw:.4f}:ih*{fh:.4f}:iw*{fx:.4f}:ih*{fy:.4f},scale={W}:{FNCS_CAM_H}:force_original_aspect_ratio=increase,"
             f"crop={W}:{FNCS_CAM_H}[face];"
             f"[c]scale=-2:{2 * round(game_h * max(1.0, game_zoom) / 2)},"
             f"crop={W}:{game_h}:'(iw-{W})/2*(1+{max(-1.0, min(1.0, pan[0])):.3f})':'(ih-{game_h})/2*(1+{max(-1.0, min(1.0, pan[1])):.3f})',"
             f"{_zooms(W, game_h, punches)}[game];"
             f"[face][game]vstack{flash}")
    elif fncs:      # no facecam: gameplay cropped to fill 9:16 (no blur, no bars), around the action
        gz = max(1.0, game_zoom)
        v = (f"[0:v]scale=-2:{2 * round(H * gz / 2)},"
             f"crop={W}:{H}:'(iw-{W})/2*(1+{max(-1.0, min(1.0, pan[0])):.3f})':'(ih-{H})/2*(1+{max(-1.0, min(1.0, pan[1])):.3f})',"
             f"{_zooms(W, H, punches)}{flash}")
    elif layout == "stack" and facecam:
        fx, fy, fw, fh = facecam
        game_h = H - STACK_TOP - STACK_CAM_H
        hook_limit = STACK_TOP - 8
        v = (f"[0:v]split=3[a][b][c];"
             f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=20:2,eq=brightness=-0.15[bg];"
             f"[b]crop=iw*{fw:.4f}:ih*{fh:.4f}:iw*{fx:.4f}:ih*{fy:.4f},scale={W}:{STACK_CAM_H}:force_original_aspect_ratio=increase,"
             f"crop={W}:{STACK_CAM_H}[face];"
             f"[c]scale=-2:{2 * round(game_h * max(1.0, game_zoom) / 2)},"
             f"crop={W}:{game_h}:'(iw-{W})/2*(1+{max(-1.0, min(1.0, pan[0])):.3f})':'(ih-{game_h})/2*(1+{max(-1.0, min(1.0, pan[1])):.3f})',"
             f"{_zoom(W, game_h, action_time, zoom)}[game];"
             f"[bg][face]overlay=0:{STACK_TOP}[t];[t][game]overlay=0:{STACK_TOP + STACK_CAM_H}")
    elif layout == "crop":
        v = f"[0:v]crop=ih*9/16:ih,scale={W}:{H},{_zoom(W, H, action_time, zoom)}"
    else:
        fill = min(max(fill, 1.0), 2.0)
        fg_w = 2 * round(W * fill / 2)
        fg_h = 2 * round(fg_w * 9 / 16 / 2)
        hook_limit = (H - fg_h) // 2 - 16      # keep a two-line hook above the gameplay
        cx = (fg_w - W) // 2 if crop_x is None else min(max(0, int(crop_x)), fg_w - W)   # keeps the facecam in view
        v = (f"[0:v]split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
             f"boxblur=20:2,eq=brightness=-0.08[bg];"
             f"[b]scale={fg_w}:{fg_h},crop={W}:{fg_h}:{cx}:0,{_zoom(W, fg_h, action_time, zoom * 1.4)}[fg];"
             f"[bg][fg]overlay=(W-w)/2:(H-h)/2")
    fontsdir = ":fontsdir=_fonts" if font == "Anton" else ""
    inputs = ["-i", horizontal.name]
    n_in = 1
    if sped:     # play the slow stretches faster: video setpts + audio atempo, then join back up
        parts, labels = [], ""
        for i, (a, b, sp) in enumerate(segs):
            parts.append(f"[0:v]trim={a:.3f}:{b:.3f},setpts=(PTS-STARTPTS)/{sp:.3f}[sv{i}]")
            parts.append(f"[0:a]atrim={a:.3f}:{b:.3f},asetpts=PTS-STARTPTS"
                         + (f",atempo={sp:.3f}" if sp != 1.0 else "") + f"[sa{i}]")
            labels += f"[sv{i}][sa{i}]"
        pre = ";".join(parts) + f";{labels}concat=n={len(segs)}:v=1:a=1[base][basea];"
        v = pre + v.replace("[0:v]", "[base]")
    # full-range ("yuvj420p") streams play as blank/grey in some browsers and phones: always output
    # standard limited-range yuv420p
    graph = v + f",scale=out_range=tv,format=yuv420p,subtitles=edit.ass{fontsdir}[vs]"
    if hook_img and fncs:     # plain hook image: centred on the seam (or near the top), leaves with a quick fade
        hs = hook_seconds(hook)
        inputs += ["-loop", "1", "-t", f"{hs:.2f}", "-i", hook_img.name]
        cy = FNCS["seam"] if layout == "stack" else FNCS["top_hook_y"]
        graph += (f";[{n_in}:v]format=rgba[hk];"
                  f"[vs][hk]overlay=x=(W-w)/2:y={cy}-h/2:eof_action=pass[v]")
        n_in += 1
    elif hook_img:
        inputs += ["-i", hook_img.name]
        y = LAYOUT_POS.get(layout, LAYOUT_POS["blur"])["hook"]
        graph += f";[{n_in}:v]format=rgba[hk];[vs][hk]overlay=x=(W-w)/2:y='max(20,min({y - 14},{hook_limit}-h))'[v]"
        n_in += 1
    else:
        graph += ";[vs]null[v]"

    audio_map = ["-map", "0:a?"]
    if _has_audio(horizontal):
        fmt = "aformat=sample_rates=48000:channel_layouts=stereo"
        mix = ["[m]"]
        graph += f";[{'basea' if sped else '0:a'}]{fmt}[m]"
        if fncs and hits:      # loud original SFX on the hits, whooshes between, ducked under the voice
            sfx_labels = []
            for t, name, _ in hits:
                f = SFX_LIB / f"{name}.wav"
                if not f.exists():
                    continue
                inputs += ["-i", str(f)]
                vol = 0.35 if name == "whoosh" else 1.0
                graph += f";[{n_in}:a]{fmt},adelay={int(max(0.0, t) * 1000)}:all=1,volume={vol}[x{n_in}]"
                sfx_labels.append(f"[x{n_in}]")
                n_in += 1
            if sfx_labels:
                graph += (f";[m]asplit=2[mv][vkey];{''.join(sfx_labels)}amix=inputs={len(sfx_labels)}:duration=longest:"
                          f"normalize=0[sfxraw];[sfxraw][vkey]sidechaincompress=threshold=0.05:ratio=3:attack=10:release=250[s]")
                mix[0] = "[mv]"
                mix.append("[s]")
        elif sfx and action_time is not None:
            custom = [p for p in (sfx_dir or Path("sfx")).glob("*") if p.suffix.lower() in AUDIO_EXT] \
                if (sfx_dir or Path("sfx")).exists() else []
            if custom:
                inputs += ["-i", str(random.choice(custom).resolve())]
            else:   # synthesized bass "boom": falling pitch, fast decay
                inputs += ["-f", "lavfi", "-i",
                           "aevalsrc=0.9*sin(2*PI*(45+90*exp(-7*t))*t)*exp(-3.5*t):s=48000:d=1.2"]
            ms = int(max(0.0, action_time) * 1000)
            graph += f";[{n_in}:a]{fmt},adelay={ms}:all=1,volume={sfx_volume}[s]"
            mix.append("[s]")
            n_in += 1
        tracks = [p for p in Path(music_dir).glob("*") if p.suffix.lower() in AUDIO_EXT] \
            if music_dir and Path(music_dir).exists() else []
        if music_file is not None:
            tracks = [Path(music_file)] if Path(music_file).exists() else []
        if tracks:      # quiet background music under the stream audio, faded out at the end
            track = tracks[0] if music_file is not None else random.choice(tracks)
            inputs += ["-stream_loop", "-1", "-t", f"{duration + 1:.2f}", "-i", str(track.resolve())]   # bounded loop
            graph += (f";[{n_in}:a]{fmt},atrim=0:{duration:.2f},volume={music_volume},"
                      f"afade=t=in:d=0.5,afade=t=out:st={max(0.0, duration - 1.5):.2f}:d=1.5"
                      + ("[mu0]" if duck else "[mu]"))
            if duck:   # music dips while the streamer talks (sidechain on the stream audio)
                src = "[basea]" if sped else "[0:a]"
                graph = graph.replace(f";{src}{fmt}[m]", f";{src}{fmt},asplit=2[m][mside]", 1)
                graph += ";[mu0][mside]sidechaincompress=threshold=0.04:ratio=6:attack=30:release=500[mu]"
            mix.append("[mu]")
            n_in += 1
        if len(mix) > 1:
            graph += (f";{''.join(mix)}amix=inputs={len(mix)}:duration=first:normalize=0"
                      + (",alimiter=limit=0.891:level=disabled" if fncs else "") + "[aout]")
            audio_map = ["-map", "[aout]"]
        elif not sped:
            graph = graph.replace(f";[0:a]{fmt}[m]", "")
        else:
            graph = graph.replace(f";[basea]{fmt}[m]", f";[basea]{fmt}[aout]")
            audio_map = ["-map", "[aout]"]

    out = folder / "vertical.mp4"
    tmp = folder / ".vertical.rendering.mp4"
    try:
        _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs, "-filter_complex", graph,
              "-map", "[v]", *audio_map, "-t", f"{duration:.3f}", *ENC, tmp.name], cwd=folder)
        import os as _os
        _os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
        shutil.rmtree(tmp_fonts, ignore_errors=True)
        (folder / "hook.png").unlink(missing_ok=True)
    return out


def pick_hook(review: dict | None) -> str:
    if review and review.get("hook"):
        return review["hook"]
    return random.choice(FALLBACK_HOOKS)


def _hold_captions(ass: Path, until: float) -> None:
    """Drop caption events that would show while the hook image is on screen."""
    out = []
    for line in ass.read_text(encoding="utf-8").splitlines():
        if line.startswith("Dialogue:") and ",Cap," in line:
            parts = line.split(",", 3)
            h, m, sec = parts[2].split(":")
            if int(h) * 3600 + int(m) * 60 + float(sec) <= until:
                continue
        out.append(line)
    ass.write_text("\n".join(out) + "\n", encoding="utf-8")


def _zooms(out_w: int, out_h: int, punches) -> str:
    """Punch zooms: [(time, amount, length)] each eases in fast and holds for `length` s."""
    punches = [(t, a, l) for t, a, l in punches if t is not None and a > 0]
    if not punches:
        return f"scale={out_w}:{out_h}"
    z = "(1+" + "+".join(f"{a}*between(t\\,{t:.2f}\\,{t + l:.2f})*min(1\\,(t-{t:.2f})/0.08)" for t, a, l in punches) + ")"
    return (f"scale=w='2*trunc({out_w}*{z}/2)':h='2*trunc({out_h}*{z}/2)':eval=frame,"
            f"crop={out_w}:{out_h}:(iw-{out_w})/2:(ih-{out_h})/2")
