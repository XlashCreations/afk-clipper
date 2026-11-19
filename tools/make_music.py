"""Generate AFK Clipper's preset background tracks: original music made from scratch with numpy
(no samples, no downloads), so they're safe to use on monetised videos.

Run:  .venv/bin/python tools/make_music.py      -> writes music/*.m4a (needs ffmpeg)
Each track is a whole number of bars so it loops cleanly, about 35-50 s long.
"""
from __future__ import annotations

import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

SR = 44100
rng = np.random.default_rng(7)
OUT = Path(__file__).resolve().parent.parent / "music"


def note(n: str) -> float:
    names = {"C": 0, "C#": 1, "D": 2, "D#": 3, "E": 4, "F": 5, "F#": 6, "G": 7, "G#": 8, "A": 9, "A#": 10, "B": 11}
    pitch, octave = n[:-1], int(n[-1])
    return 440.0 * 2 ** ((names[pitch] + 12 * (octave + 1) - 69) / 12)


def env(n, attack=0.005, decay=0.2):
    t = np.arange(n) / SR
    a = np.clip(t / max(attack, 1e-4), 0, 1)
    return a * np.exp(-t / max(decay, 1e-4))


def lowpass(x, cutoff):
    a = np.exp(-2 * np.pi * cutoff / SR)
    y = np.empty_like(x)
    acc = 0.0
    for i, v in enumerate(x):            # one-pole: fine for short sounds
        acc = (1 - a) * v + a * acc
        y[i] = acc
    return y


def highpass(x, cutoff):
    return x - lowpass(x, cutoff)


# ---------------------------------------------------------------- instruments (return mono arrays)
def kick(length=0.4, punch=1.0):
    n = int(SR * length); t = np.arange(n) / SR
    f = 45 + 110 * np.exp(-t * 28)
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * env(n, 0.001, 0.16) * punch


def sub808(freq, length=0.9, glide_from=None, drive=2.2):
    n = int(SR * length); t = np.arange(n) / SR
    f = np.full(n, freq) if glide_from is None else freq + (glide_from - freq) * np.exp(-t * 18)
    x = np.sin(2 * np.pi * np.cumsum(f) / SR) * env(n, 0.003, length * 0.55)
    return np.tanh(drive * x) / np.tanh(drive)


def snare(length=0.22, tone=190):
    n = int(SR * length); t = np.arange(n) / SR
    noise = highpass(rng.standard_normal(n) * 0.6, 1200) * env(n, 0.001, 0.07)
    body = np.sin(2 * np.pi * tone * t) * env(n, 0.001, 0.05) * 0.5
    return noise + body


def clap(length=0.25):
    n = int(SR * length)
    x = highpass(rng.standard_normal(n), 900)
    e = np.zeros(n)
    for d in (0, 0.011, 0.022):
        i = int(d * SR); e[i:] += env(n - i, 0.0005, 0.03 if d < 0.02 else 0.09)[: n - i]
    return x * e * 0.5


def hat(length=0.05, open_=False):
    n = int(SR * (0.25 if open_ else length))
    return highpass(rng.standard_normal(n), 7000) * env(n, 0.0005, 0.12 if open_ else 0.018) * 0.35


def cowbell(freq_scale=1.0, length=0.35):
    n = int(SR * length); t = np.arange(n) / SR
    sq = lambda f: np.sign(np.sin(2 * np.pi * f * freq_scale * t))
    x = (sq(540) * 0.6 + sq(800) * 0.4)
    x = highpass(lowpass(x, 3500), 450)
    return x * env(n, 0.001, 0.09) * 0.55


def pluck(freq, length=0.45, bright=0.6):
    n = int(SR * length)
    period = max(2, int(SR / freq))
    buf = rng.uniform(-1, 1, period)
    out = np.empty(n)
    for i in range(n):                    # Karplus-Strong string
        out[i] = buf[i % period]
        buf[i % period] = 0.5 * (buf[i % period] + buf[(i + 1) % period]) * (0.994 + 0.004 * bright)
    return out * env(n, 0.001, length) * 0.6


def pad(freqs, length, cutoff=1400):
    n = int(SR * length); t = np.arange(n) / SR
    x = np.zeros(n)
    for f in freqs:
        for det in (-0.006, 0.0, 0.007):
            ph = 2 * np.pi * f * (1 + det) * t
            x += (2 * ((ph / (2 * np.pi)) % 1) - 1) * 0.08          # detuned saws
    a = np.clip(t / 0.25, 0, 1) * np.clip((length - t) / 0.35, 0, 1)
    return lowpass(x, cutoff) * a


def keys(freqs, length):
    n = int(SR * length); t = np.arange(n) / SR
    x = sum(np.sin(2 * np.pi * f * t) + 0.25 * np.sin(4 * np.pi * f * t) for f in freqs) * 0.12
    return x * env(n, 0.01, length * 0.6)


# ---------------------------------------------------------------- arranging helpers
class Track:
    def __init__(self, bpm, bars, beats_per_bar=4):
        self.spb = 60.0 / bpm                    # seconds per beat
        self.n = int(SR * self.spb * beats_per_bar * bars)
        self.mix = np.zeros(self.n)

    def at(self, beat, sound, gain=1.0):
        i = int(beat * self.spb * SR)
        if i >= self.n:
            return
        j = min(self.n, i + len(sound))
        self.mix[i:j] += sound[: j - i] * gain

    def master(self, path: Path, title: str):
        x = self.mix
        x = x - np.mean(x)
        x = np.tanh(1.3 * x / (np.max(np.abs(x)) + 1e-9)) / np.tanh(1.3)       # gentle glue / safety limiter
        fade = int(0.02 * SR)
        x[:fade] *= np.linspace(0, 1, fade); x[-fade:] *= np.linspace(1, 0, fade)   # click-free loop seam
        stereo = np.stack([x, np.roll(x, int(0.012 * SR)) * 0.97 + x * 0.03], axis=1)  # a little width
        pcm = (np.clip(stereo, -1, 1) * 32000).astype("<i2")
        wav = path.with_suffix(".wav")
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm.tobytes())
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(wav), "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
                        "-ar", "44100", "-c:a", "aac", "-b:a", "192k", "-metadata", f"title={title}",
                        "-metadata", "artist=AFK Clipper (original)", str(path)], check=True)
        wav.unlink()
        print("made", path.name, f"{self.n / SR:.1f}s")


# ---------------------------------------------------------------- the five tracks
def drift_phonk():
    t = Track(bpm=138, bars=24)
    bell = ["C#5", "C#5", "E5", "C#5", "B4", "C#5", "G#4", "A4"]
    bass = ["C#2", "C#2", "A1", "B1"]
    for bar in range(24):
        b0 = bar * 4
        for k in (0, 1.5, 2.5):
            t.at(b0 + k, kick(), 0.9)
        t.at(b0 + 1, clap(), 0.55); t.at(b0 + 3, clap(), 0.55)
        for s in range(8):
            t.at(b0 + s * 0.5, hat(), 0.5 if s % 2 else 0.3)
        if bar >= 2:
            for s, n in enumerate(bell):                     # the classic cowbell riff
                t.at(b0 + s * 0.5, cowbell(note(n) / 554.37), 0.55)
        if bar >= 4:
            f = note(bass[bar % 4])
            t.at(b0, sub808(f, 1.4, glide_from=f * 1.5), 0.9)
            t.at(b0 + 2.5, sub808(f, 1.2), 0.75)
    t.master(OUT / "Drift Phonk (original).m4a", "Drift Phonk")


def hype_trap():
    t = Track(bpm=145, bars=24)
    chords = [["F#3", "A3", "C#4"], ["D3", "F#3", "A3"], ["E3", "G#3", "B3"], ["C#3", "E3", "G#3"]]
    roots = ["F#1", "D1", "E1", "C#1"]
    for bar in range(24):
        b0 = bar * 4
        t.at(b0, kick(punch=1.1), 0.95); t.at(b0 + 2.75, kick(), 0.7)
        t.at(b0 + 2, snare(), 0.7)
        roll = bar % 4 == 3
        steps = 16 if not roll else 24
        for s in range(steps):
            t.at(b0 + s * (4 / steps), hat(0.035), 0.45 if s % 2 == 0 else 0.3)  # hi-hats with rolls
        f = note(roots[bar % 4])
        t.at(b0, sub808(f, 1.6, glide_from=f * 0.75, drive=3.0), 0.95)
        if bar % 2 == 1:
            t.at(b0 + 3, sub808(f * 1.5, 0.6, drive=3.0), 0.6)
        if bar >= 4:
            t.at(b0, pad([note(n) for n in chords[bar % 4]], 4 * t.spb, 1800), 0.8)
    t.master(OUT / "Hype Trap (original).m4a", "Hype Trap")


def goofy_bounce():
    t = Track(bpm=118, bars=20)
    mel = ["C5", "E5", "G5", "E5", "F5", "D5", "B4", "G4", "A4", "C5", "E5", "C5", "D5", "G4", "C5", "C5"]
    bass = ["C2", "G2", "A2", "F2"]
    for bar in range(20):
        b0 = bar * 4
        t.at(b0, kick(0.3, 0.7), 0.7); t.at(b0 + 2, kick(0.3, 0.7), 0.6)
        t.at(b0 + 1, snare(0.15, 260), 0.35); t.at(b0 + 3, snare(0.15, 260), 0.35)
        f = note(bass[bar % 4])
        for k in (0, 1, 2, 3):                               # bouncy staccato tuba-ish bass
            t.at(b0 + k, pluck(f * (1 if k % 2 == 0 else 1.5), 0.25, 0.2), 0.8)
        if bar >= 2:
            for s in range(8):
                t.at(b0 + s * 0.5, pluck(note(mel[(bar * 8 + s) % 16]), 0.3, 0.9), 0.55)
    t.master(OUT / "Goofy Bounce (original).m4a", "Goofy Bounce")


def suspense_riser():
    bars, bpm = 16, 100
    t = Track(bpm=bpm, bars=bars)
    n = t.n; tt = np.arange(n) / SR; T = n / SR
    drone = (np.sin(2 * np.pi * note("D2") * tt) + 0.5 * np.sin(2 * np.pi * note("D#2") * tt)) * 0.25
    t.mix += drone * (0.4 + 0.6 * tt / T)
    for bar in range(bars):                                  # heartbeat that speeds up
        per_bar = 1 if bar < 6 else 2 if bar < 12 else 4
        for k in range(per_bar):
            t.at(bar * 4 + k * 4 / per_bar, kick(0.35, 0.8), 0.5 + 0.03 * bar)
    rise = int(SR * 8 * t.spb)                               # last two bars: noise + pitch riser, then the hit
    start = n - rise - int(SR * 2 * t.spb)
    rt = np.arange(rise) / SR
    noise = highpass(rng.standard_normal(rise), 2000) * (rt / rt[-1]) ** 2 * 0.35
    tone = np.sin(2 * np.pi * np.cumsum(200 + 1200 * (rt / rt[-1]) ** 2) / SR) * (rt / rt[-1]) ** 2 * 0.3
    t.mix[start:start + rise] += noise + tone
    hit_beat = (start + rise) / SR / t.spb
    t.at(hit_beat, kick(0.8, 1.4), 1.0)
    t.at(hit_beat, sub808(note("D1"), 1.5, glide_from=note("D2"), drive=3), 0.9)
    t.at(hit_beat, clap(), 0.6)
    t.master(OUT / "Suspense Riser (original).m4a", "Suspense Riser")


def chill_lofi():
    t = Track(bpm=82, bars=14)
    prog = [["D3", "F3", "A3", "C4"], ["G3", "B3", "D4", "F4"], ["C3", "E3", "G3", "B3"], ["A2", "C3", "E3", "G3"]]
    for bar in range(14):
        b0 = bar * 4
        t.at(b0, kick(0.35, 0.6), 0.6); t.at(b0 + 2.5, kick(0.35, 0.6), 0.45)
        t.at(b0 + 1, snare(0.2, 180), 0.3); t.at(b0 + 3, snare(0.2, 180), 0.3)
        for s in range(8):
            swing = 0.08 if s % 2 else 0
            t.at(b0 + s * 0.5 + swing, hat(0.04), 0.22)
        t.at(b0, keys([note(x) for x in prog[bar % 4]], 4 * t.spb), 0.9)
    crackle = (rng.random(t.n) < 0.0008) * rng.uniform(-0.3, 0.3, t.n)       # vinyl crackle
    t.mix += lowpass(crackle, 4000) + lowpass(rng.standard_normal(t.n) * 0.004, 2500)
    t.master(OUT / "Chill Lo-fi (original).m4a", "Chill Lo-fi")


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for make in (drift_phonk, hype_trap, goofy_bounce, suspense_riser, chill_lofi):
        make()
    sys.exit(0)
