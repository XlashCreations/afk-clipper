"""Synthesize the original sound effects used by the FNCS render style (no downloaded or meme sounds).

Writes sfx_lib/<name>.wav (48 kHz mono, peak normalised to -6 dBFS):
  boom, bass_hit, impact  - big hits (~1 s)
  whoosh, riser           - small transitions between hits
  scratch                 - record-scratch style stinger
Run:  python tools/make_sfx.py
"""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

SR = 48000
OUT = Path(__file__).resolve().parent.parent / "sfx_lib"
rng = np.random.default_rng(7)


def t(d):
    return np.arange(int(SR * d)) / SR


def env(x, attack=0.005, decay=4.0):
    tt = np.arange(len(x)) / SR
    a = np.clip(tt / attack, 0, 1)
    return x * a * np.exp(-decay * tt)


def lowpass(x, cutoff):
    k = int(SR / cutoff)
    return np.convolve(x, np.ones(k) / k, mode="same") if k > 1 else x


def boom():
    tt = t(1.1)
    f = 38 + 110 * np.exp(-9 * tt)
    x = np.sin(2 * np.pi * np.cumsum(f) / SR)
    x += 0.35 * lowpass(rng.standard_normal(len(tt)), 900) * np.exp(-14 * tt)
    return np.tanh(2.2 * env(x, 0.002, 3.2))


def bass_hit():
    tt = t(1.0)
    f = 55 + 60 * np.exp(-20 * tt)
    x = np.sin(2 * np.pi * np.cumsum(f) / SR) + 0.4 * np.sin(4 * np.pi * np.cumsum(f) / SR)
    return np.tanh(3.0 * env(x, 0.001, 4.0))


def impact():
    tt = t(0.9)
    noise = rng.standard_normal(len(tt))
    crack = noise * np.exp(-40 * tt)
    body = np.sin(2 * np.pi * 70 * tt) * np.exp(-6 * tt)
    return np.tanh(2.5 * (0.6 * crack + body))


def whoosh():
    tt = t(0.6)
    n = rng.standard_normal(len(tt))
    shape = np.sin(np.pi * tt / tt[-1]) ** 2
    out, k = np.zeros_like(n), 2
    for i, seg in enumerate(np.array_split(np.arange(len(n)), 24)):     # sweeping band of noise
        k = int(2 + 30 * abs(np.sin(np.pi * i / 24)))
        out[seg] = lowpass(n, SR / k)[seg]
    return out * shape


def riser():
    tt = t(0.9)
    f = 200 + 1400 * (tt / tt[-1]) ** 2
    x = np.sin(2 * np.pi * np.cumsum(f) / SR) * 0.5 + 0.5 * lowpass(rng.standard_normal(len(tt)), 3000)
    return x * (tt / tt[-1]) ** 1.5


def scratch():
    tt = t(0.5)
    wob = np.sin(2 * np.pi * 7 * tt)
    f = 300 + 900 * wob
    x = np.sign(np.sin(2 * np.pi * np.cumsum(f) / SR)) * 0.4 + 0.6 * lowpass(rng.standard_normal(len(tt)), 2500) * (wob > 0)
    return env(x, 0.003, 3.0)


def save(name, x, peak_db=-6.0):
    x = x / (np.max(np.abs(x)) or 1) * 10 ** (peak_db / 20)
    fade = min(len(x), int(0.02 * SR))
    x[-fade:] *= np.linspace(1, 0, fade)
    OUT.mkdir(exist_ok=True)
    with wave.open(str(OUT / f"{name}.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((x * 32767).astype(np.int16).tobytes())


if __name__ == "__main__":
    for fn in (boom, bass_hit, impact, whoosh, riser, scratch):
        save(fn.__name__, fn())
    print("wrote", sorted(p.name for p in OUT.glob("*.wav")))
