"""Settings: config.example.toml holds the defaults, config.toml (optional) overrides them."""
from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "work"          # downloads and transcripts (safe to delete)
OUTPUT = ROOT / "output"      # finished clips
STATE = ROOT / "state"        # remembers which videos and moments were already used
FONTS = ROOT / "fonts"


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load(path: Path | None = None) -> dict:
    cfg = tomllib.loads((ROOT / "config.example.toml").read_text())
    user = path or ROOT / "config.toml"
    if user.exists():
        cfg = _merge(cfg, tomllib.loads(user.read_text()))
    return cfg
