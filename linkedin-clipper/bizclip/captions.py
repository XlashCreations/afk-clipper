"""Animated captions and on-screen text, written as an ASS subtitle file that ffmpeg burns in.

Captions show 1-3 words at a time. The word being spoken lights up in the accent colour, key words
(numbers, money, the big idea) stay in the second accent colour, and each group pops in."""
from __future__ import annotations

import re

from .timeline import norm

W, H = 1080, 1920


def ass_color(hex_rgb: str, alpha: int = 0) -> str:
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def ts(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def esc(s: str) -> str:
    return s.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def is_key(word: str, keys: set[str]) -> bool:
    n = norm(word)
    return bool(n) and (n in keys or bool(re.search(r"\d|\$|%", word)))


def groups(words: list[dict], max_words: int = 3, max_chars: int = 16) -> list[list[dict]]:
    out: list[list[dict]] = []
    for i, w in enumerate(words):
        cur = out[-1] if out else None
        gap = w["s"] - words[i - 1]["e"] if i else 0
        if cur is None or len(cur) >= max_words or gap > 0.35 \
                or len(" ".join(x["w"] for x in cur + [w])) > max_chars \
                or cur[-1]["w"][-1:] in ".?!,;:":
            out.append([w])
        else:
            cur.append(w)
    return out


def wrap(text: str, max_chars: int) -> str:
    lines, cur = [], ""
    for word in text.split():
        if cur and len(cur) + 1 + len(word) > max_chars:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}".strip()
    lines.append(cur)
    return r"\N".join(lines)


def build(words: list[dict], duration: float, cfg: dict, pick: dict, layout: dict) -> str:
    b = cfg["brand"]
    upper = cfg["clips"].get("caption_case", "upper") == "upper"
    acc, acc2, txt = ass_color(b["accent"]), ass_color(b["accent2"]), ass_color(b["text"])
    keys = {norm(k) for kw in pick.get("keywords", []) for k in kw.split()}
    cap_y = layout["caption_y"]
    head = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 2",
        "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
        "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Cap,Inter Black,{layout['caption_size']},{txt},{txt},&H00000000,&H64000000,0,0,0,0,100,100,1,0,1,7,3,5,60,60,0,1",
        f"Style: Hook,Anton,92,&H00101010,&H00101010,{acc},{acc},0,0,0,0,100,100,1,0,3,22,0,5,80,80,0,1",
        f"Style: Head,Inter Black,68,{txt},{txt},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,70,70,0,1",
        f"Style: Small,Inter ExtraBold,32,{ass_color(b['text'], 0x55)},{txt},&H00000000,&H00000000,0,0,0,0,100,100,1,0,1,0,0,5,40,40,0,1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    ev: list[str] = []

    def add(t0, t1, style, text, layer=0):
        if t1 > t0:
            ev.append(f"Dialogue: {layer},{ts(t0)},{ts(t1)},{style},,0,0,0,,{text}")

    # captions
    gs = groups(words)
    for gi, g in enumerate(gs):
        g_end = gs[gi + 1][0]["s"] if gi + 1 < len(gs) else min(duration, g[-1]["e"] + 0.5)
        g_end = min(g_end, g[-1]["e"] + 0.6)
        for k, w in enumerate(g):
            t0 = g[0]["s"] if k == 0 else w["s"]
            t1 = g[k + 1]["s"] if k + 1 < len(g) else g_end
            parts = []
            for j, x in enumerate(g):
                word = esc(x["w"].upper() if upper else x["w"])
                if j == k:
                    parts.append(r"{\c" + acc + "}" + word + r"{\r}")
                elif is_key(x["w"], keys):
                    parts.append(r"{\c" + acc2 + "}" + word + r"{\r}")
                else:
                    parts.append(word)
            pop = r"{\fscx82\fscy82\t(0,90,\fscx100\fscy100)}" if k == 0 else ""
            add(t0, t1, "Cap", r"{\pos(%d,%d)}" % (W // 2, cap_y) + pop + " ".join(parts), 2)

    # top text
    if layout["name"] == "framed":
        title = wrap(esc(pick.get("headline", "")), 22)
        add(0, duration, "Head", r"{\pos(%d,%d)\fad(250,0)}" % (W // 2, layout["head_y"]) + title, 1)
    else:
        hook = wrap(esc(pick.get("hook_text", "") or pick.get("headline", "")).upper(), 16)
        add(0.0, min(3.0, duration), "Hook",
            r"{\pos(%d,%d)\fscx70\fscy70\t(0,120,\fscx100\fscy100)\fad(0,200)}" % (W // 2, layout["head_y"]) + hook, 1)
    # brand line
    who = b.get("handle") or b.get("name")
    if who:
        add(0, duration, "Small", r"{\pos(%d,%d)}" % (W // 2, layout["brand_y"]) + esc(who), 1)
    return "\n".join(head + ev) + "\n"
