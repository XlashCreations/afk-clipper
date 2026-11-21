"""The end card: the clip's one-line lesson, who to follow, and where the clip came from."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .config import FONTS

W, H = 1080, 1920


def _rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _wrap(draw, text, font, width):
    lines, cur = [], ""
    for w in text.split():
        t = f"{cur} {w}".strip()
        if cur and draw.textlength(t, font=font) > width:
            lines.append(cur)
            cur = w
        else:
            cur = t
    if cur:
        lines.append(cur)
    return lines


def make(path: Path, cfg: dict, takeaway: str, source: str) -> Path:
    b = cfg["brand"]
    img = Image.new("RGB", (W, H), _rgb(b["background"]))
    d = ImageDraw.Draw(img)
    big = ImageFont.truetype(str(FONTS / "Inter-Black.otf"), 76)
    mid = ImageFont.truetype(str(FONTS / "Inter-ExtraBold.otf"), 44)
    small = ImageFont.truetype(str(FONTS / "Inter-ExtraBold.otf"), 30)
    acc, txt = _rgb(b["accent"]), _rgb(b["text"])

    lines = _wrap(d, takeaway.strip(), big, W - 180)
    lh = 96
    y = H // 2 - 120 - len(lines) * lh // 2
    d.rectangle([90, y - 70, 90 + 120, y - 58], fill=acc)
    for ln in lines:
        d.text((90, y), ln, font=big, fill=txt)
        y += lh
    y += 60
    who = b.get("name") or b.get("handle")
    if who:
        d.text((90, y), f"Follow {who} for more", font=mid, fill=acc)
        y += 64
        if b.get("name") and b.get("handle"):
            d.text((90, y), b["handle"], font=small, fill=txt)
    if source:
        dim = tuple(int(c * 0.6 + bg * 0.4) for c, bg in zip(txt, _rgb(b["background"])))
        for i, ln in enumerate(_wrap(d, f"Source: {source}", small, W - 180)[:2]):
            d.text((90, H - 260 + i * 42), ln, font=small, fill=dim)
    img.save(path)
    return path
