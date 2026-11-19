"""Keep a rolling recording of a live stream as short .ts segments.

streamlink pulls the stream, ffmpeg splits it into N-second files named by the
wall-clock time they started. Old files are deleted so disk use stays flat.
If the streamer is offline we just check again every `offline_poll` seconds,
so this can be left running for days.
"""
from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
from pathlib import Path

FMT = "%Y%m%d-%H%M%S"


def segment_start(path: Path) -> float:
    return time.mktime(time.strptime(path.stem, FMT))


class Recorder(threading.Thread):
    def __init__(self, channel: str, buffer_dir: Path, stop: threading.Event, segment_seconds=10,
                 buffer_minutes=5, quality="best", offline_poll=60, url: str | None = None):
        super().__init__(daemon=True, name=f"rec-{channel}")
        self.channel = channel
        self.url = url or f"https://www.twitch.tv/{channel}"
        self.dir = Path(buffer_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.stop = stop
        self.segment_seconds = segment_seconds
        self.buffer_seconds = buffer_minutes * 60
        self.quality = quality
        self.offline_poll = offline_poll
        self.log = logging.getLogger(f"rec.{channel}")
        self.live = False
        self._procs: list[subprocess.Popen] = []

    # ------------------------------------------------------------------ segments
    def segments(self) -> list[tuple[float, float, Path]]:
        """Sorted (start, end, path) for complete-ish segments on disk."""
        files = sorted(self.dir.glob("*.ts"))
        out = []
        for i, f in enumerate(files):
            try:
                start = segment_start(f)
            except ValueError:
                continue
            if i + 1 < len(files):
                end = segment_start(files[i + 1])
            else:
                end = f.stat().st_mtime
            out.append((start, end, f))
        return out

    def covering(self, start: float, end: float) -> list[tuple[float, float, Path]]:
        return [s for s in self.segments() if s[1] > start and s[0] < end]

    def _cleanup(self):
        cutoff = time.time() - self.buffer_seconds
        for f in self.dir.glob("*.ts"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------------ main loop
    def run(self):
        while not self.stop.is_set():
            self._cleanup()
            started = time.time()
            self._record_once()
            self.live = False
            if self.stop.is_set():
                break
            # Short run = probably offline (or a hiccup). Wait before checking again.
            wait = self.offline_poll if time.time() - started < 60 else 5
            self.log.info("%s not live (or stream ended); checking again in %ss", self.channel, wait)
            self.stop.wait(wait)
        self.terminate()

    def _record_once(self):
        sl = ["streamlink", "--stdout", "--loglevel", "error", "--retry-open", "2",
              "--twitch-disable-ads", self.url, self.quality]
        ff = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-map", "0:v:0?", "-map", "0:a:0?",
              "-c", "copy", "-f", "segment", "-segment_time", str(self.segment_seconds),
              "-reset_timestamps", "1", "-strftime", "1", str(self.dir / f"{FMT}.ts")]
        try:
            p1 = subprocess.Popen(sl, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            self.log.error("streamlink not found. Install it with: pip install streamlink")
            self.stop.wait(300)
            return
        p2 = subprocess.Popen(ff, stdin=p1.stdout, stderr=subprocess.DEVNULL)
        p1.stdout.close()
        self._procs = [p1, p2]
        last_clean = time.time()
        while not self.stop.is_set() and p2.poll() is None:
            if not self.live and any(self.dir.glob("*.ts")) and \
                    max(f.stat().st_mtime for f in self.dir.glob("*.ts")) > time.time() - 30:
                self.live = True
                self.log.info("%s is LIVE, recording rolling buffer", self.channel)
            if time.time() - last_clean > 30:
                self._cleanup()
                last_clean = time.time()
            time.sleep(1)
        self.terminate()

    def terminate(self):
        for p in self._procs:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    p.kill()
        self._procs = []
