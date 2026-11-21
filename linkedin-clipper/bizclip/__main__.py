"""LinkedIn Clipper command line.

  python -m bizclip run                 find videos, let Claude pick, render (all hands-free)
  python -m bizclip run --url URL ...   same, but with your own YouTube links
  python -m bizclip find                step 1: find + download + transcribe, makes a run folder
  python -m bizclip pick --auto         step 2: Claude picks the moments (writes picks.json)
  python -m bizclip render              step 3: render the picks of the latest run
  python -m bizclip check               checks everything is installed
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import sys
from pathlib import Path

from . import config, history, pick, render
from .config import OUTPUT, WORK


def log(msg: str) -> None:
    print(msg, flush=True)


def cmd_find(cfg: dict, urls: list[str], videos: int | None) -> Path:
    from . import fetch, scout
    if urls:
        found = [{"url": u} for u in urls]
    else:
        log("Scouting YouTube for business videos...")
        found = scout.find(cfg, videos, log)
        if not found:
            raise SystemExit("No new videos found. Add searches to config.toml, or pass --url.")
    run = WORK / "runs" / dt.datetime.now().strftime("%Y-%m-%d_%H%M")
    run.mkdir(parents=True, exist_ok=True)
    h = history.load()
    sources = []
    for f in found:
        log(f"Reading: {f.get('title') or f['url']}")
        try:
            meta = fetch.prepare(f["url"], cfg, log)
        except Exception as ex:
            log(f"  skipped: {ex}")
            continue
        sources.append(meta)
        history.mark_read(h, meta["id"], meta.get("title", ""))
    history.save(h)
    if not sources:
        raise SystemExit("Couldn't download any video.")
    (run / "sources.json").write_text(json.dumps(sources, indent=1))
    log(f"\nRun folder: {run}\nTranscripts ready for {len(sources)} video(s).")
    return run


def run_dir(arg: str | None) -> Path:
    run = Path(arg) if arg else pick.latest_run()
    if not run or not (run / "sources.json").exists():
        raise SystemExit("No run found. Start with: python -m bizclip find")
    return run


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:48] or "clip"


def cmd_render(cfg: dict, run: Path) -> Path | None:
    sources = json.loads((run / "sources.json").read_text())
    p = run / "picks.json"
    if not p.exists():
        raise SystemExit(f"No picks yet. Write {p} (or run: python -m bizclip pick --auto)")
    kept, notes = pick.check(json.loads(p.read_text()), cfg, sources)
    for n in notes:
        log(f"  {n}")
    if not kept:
        log("No moment passed the quality bar this run, so no clips were made. That's on purpose.")
        return None
    out = OUTPUT / run.name
    out.mkdir(parents=True, exist_ok=True)
    meta = {s["id"]: s for s in sources}
    h = history.load()
    done = []
    for i, c in enumerate(kept, 1):
        d = out / f"{i:02d}-{slug(c['headline'])}"
        log(f"\nClip {i}/{len(kept)}: {c['headline']}  ({c['total']}/20)")
        try:
            info = render.render(c, meta[c["video_id"]], cfg, d, log)
        except Exception as ex:
            log(f"  failed: {ex}")
            shutil.rmtree(d, ignore_errors=True)
            continue
        history.mark_clipped(h, c["video_id"], c["start"], c["end"])
        history.save(h)
        done.append((d, info))
    report = [f"# Clips from {run.name}", "", "Best first. Each folder has clip.mp4, post.txt (caption to paste,"
              " with the source credit) and thumbnail.jpg.", ""]
    for d, info in done:
        s = info["scores"]
        report += [f"## {d.name}", f"**{info['headline']}**  ", f"Score {info['total']}/20 (hook {s['hook']}, "
                   f"complete {s['complete']}, value {s['value']}, ending {s['ending']}), {info['length']}s  ",
                   f"Why: {info['why']}  ", f"Source: {info['source']['title']} ({info['source']['channel']}) "
                   f"{info['source']['url']} at {int(info['start'] // 60)}:{int(info['start'] % 60):02d}", ""]
    (out / "README.md").write_text("\n".join(report), encoding="utf-8")
    log(f"\nDone: {len(done)} clip(s) in {out}")
    return out


def cmd_check() -> int:
    ok = True
    for name, test in [("ffmpeg", lambda: shutil.which("ffmpeg")), ("ffprobe", lambda: shutil.which("ffprobe")),
                       ("yt-dlp", lambda: __import__("yt_dlp")), ("faster-whisper", lambda: __import__("faster_whisper")),
                       ("opencv", lambda: __import__("cv2")), ("Pillow", lambda: __import__("PIL")),
                       ("Claude Code (only for --auto)", pick.claude_bin)]:
        try:
            good = bool(test())
        except Exception:
            good = False
        log(f"  {'OK     ' if good else 'MISSING'} {name}")
        ok &= good or "Claude" in name
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bizclip", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "find"):
        s = sub.add_parser(name)
        s.add_argument("--url", nargs="*", default=[], help="YouTube links to use instead of scouting")
        s.add_argument("--videos", type=int, help="how many videos to scout")
    s = sub.add_parser("pick")
    s.add_argument("--auto", action="store_true", help="let Claude Code pick in the background")
    s.add_argument("--run")
    s = sub.add_parser("render")
    s.add_argument("--run")
    sub.add_parser("check")
    a = ap.parse_args(argv)
    cfg = config.load()

    if a.cmd == "check":
        return cmd_check()
    if a.cmd == "find":
        cmd_find(cfg, a.url, a.videos)
        log("Next: Claude picks the moments (python -m bizclip pick --auto), then python -m bizclip render")
        return 0
    if a.cmd == "pick":
        run = run_dir(a.run)
        if not a.auto:
            log(pick.prompt(run, cfg))
            return 0
        data = pick.auto(run, cfg, log=log)
        log(f"Claude proposed {len(data.get('clips', []))} moment(s): {run / 'picks.json'}")
        return 0
    if a.cmd == "render":
        cmd_render(cfg, run_dir(a.run))
        return 0
    if a.cmd == "run":
        run = cmd_find(cfg, a.url, a.videos)
        pick.auto(run, cfg, log=log)
        cmd_render(cfg, run)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
