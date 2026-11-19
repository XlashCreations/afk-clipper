"""Draws the hook box as an image so it can end with real colour emoji (😭✌️), which burned-in
subtitles can't show. Needs Pillow and a colour emoji font (built into macOS and Windows; on Linux
install fonts-noto-color-emoji). If either is missing the clipper falls back to text without emoji."""
from __future__ import annotations

import re
from pathlib import Path

EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF]"
                      "[\U0000FE0F\U0001F3FB-\U0001F3FF]?(?:\u200d[\U0001F000-\U0001FAFF\U00002600-\U000027BF]\uFE0F?)*")
EMOJI_FONTS = [   # (path, size the font must be loaded at)
    ("/System/Library/Fonts/Apple Color Emoji.ttc", 160),
    ("C:/Windows/Fonts/seguiemj.ttf", 109),
    ("/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf", 109),
    ("/usr/share/fonts/noto/NotoColorEmoji.ttf", 109),
]


def split_emoji(text: str) -> tuple[str, list[str]]:
    """("HE FORGOT FALL DAMAGE", ["😭", "✌️"])"""
    return re.sub(r"\s+", " ", EMOJI_RE.sub("", text).replace("\ufe0f", "")).strip(), EMOJI_RE.findall(text)[:3]


def has_emoji(text: str) -> bool:
    return bool(EMOJI_RE.search(text or ""))


def _emoji_font():
    from PIL import ImageFont
    for path, size in EMOJI_FONTS:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size), size
            except OSError:
                continue
    return None, 0


def hook_png(text: str, out: Path, font_file: Path, size: int = 74, max_width: int = 940,
             plain: bool = False, fill=(255, 255, 255, 255), stroke: int = 0) -> Path | None:
    """White rounded box, black text, emoji at the end (classic), or plain=True: coloured text with a thick
    black outline and no box (the FNCS style). Returns None if it can't be drawn."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    words, emojis = split_emoji(text.upper())
    efont, esize = _emoji_font()
    if not words or not emojis or efont is None or not Path(font_file).exists():
        return None
    font = ImageFont.truetype(str(font_file), size)
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    em = int(size * 1.02)                      # drawn emoji height
    gap = int(size * 0.12)
    emoji_w = len(emojis) * (em + gap)

    def width(s):
        return probe.textlength(s, font=font)

    lines = [words]
    if width(words) + emoji_w > max_width:     # wrap into two balanced lines
        ws = words.split()
        best = min(range(1, len(ws)), key=lambda i: abs(width(" ".join(ws[:i])) - width(" ".join(ws[i:])) - emoji_w),
                   default=None)
        if best:
            lines = [" ".join(ws[:best]), " ".join(ws[best:])]
    asc, desc = font.getmetrics()
    line_h = asc + desc
    pad_x, pad_y = int(size * 0.32), int(size * 0.16)
    widths = [width(l) for l in lines]
    widths[-1] += emoji_w
    img_w = int(max(widths)) + 2 * pad_x
    img_h = line_h * len(lines) + 2 * pad_y
    img = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if not plain:
        d.rounded_rectangle((0, 0, img_w - 1, img_h - 1), radius=int(size * 0.22), fill=(255, 255, 255, 255))
    for i, line in enumerate(lines):
        x = (img_w - widths[i]) / 2
        y = pad_y + i * line_h
        if plain:
            d.text((x, y), line, font=font, fill=fill, stroke_width=stroke or max(4, size // 11), stroke_fill=(0, 0, 0, 255))
        else:
            d.text((x, y), line, font=font, fill=(0, 0, 0, 255))
        if i == len(lines) - 1:
            ex = x + width(line) + gap
            for e in emojis:
                tile = Image.new("RGBA", (int(esize * 1.4), int(esize * 1.4)), (0, 0, 0, 0))
                ImageDraw.Draw(tile).text((0, 0), e, font=efont, embedded_color=True)
                box = tile.getbbox()
                if box:
                    tile = tile.crop(box)
                    tile = tile.resize((max(1, int(tile.width * em / tile.height)), em), Image.LANCZOS)
                    img.alpha_composite(tile, (int(ex), int(y + (line_h - em) / 2)))
                ex += em + gap
    img.save(out)
    return out
