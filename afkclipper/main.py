"""AFK Clipper: watches Twitch channels and clips hype moments while you're away.

  python -m afkclipper run                 # live mode, uses config.toml
  python -m afkclipper vod <twitch-vod-url> # find moments in a past stream (for testing)
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import queue
from collections import deque
import shutil
import signal
import sys
import threading
import time
import tomllib
from pathlib import Path

from .chat import MultiChat
from .radar import ChannelChat, choose_recording
from .audio import STEP, LoudnessWatch, levels, loudest_point
from .cutter import cut_from_file, duration, join_segments
from .editor import pick_hook, render
from .context import as_prompt, get_context
from .extras import claude_review, transcribe
from .recorder import Recorder
from .scoring import HypeScorer, Moment, hype_span
from .hookimg import split_emoji
from .hooks import fallback_description, hook_options
from .tighten import apply as apply_cuts, find_trigger, motion, reaction_end, remap, tighten
from .gamehud import banners as read_banners, first as first_banner
from .quality import asked_for_chat, viral_score

log = logging.getLogger("afkclipper")

DEFAULTS = {
    "channels": [],
    "output_dir": "clips",
    "buffer_dir": "buffer",
    "game": "GTA 6",
    "review_port": 8765,
    "review_host": "127.0.0.1",
    "detect": {"threshold": 4.0, "window_seconds": 10, "baseline_seconds": 300, "min_rate": 0.3,
               "cooldown_seconds": 45, "clip_votes": 3, "warmup_seconds": 60, "extra_cues": [],
               "sustain": 0.5},
    "clip": {"pre_seconds": 30, "lead_seconds": 15, "post_seconds": 7, "max_seconds": 90, "gap_seconds": 8,
             "source_padding": 20, "keep_source": True, "strong_score": 8, "require_reaction": True, "vertical": "blur", "captions": True,
             "whisper_model": "small"},
    "audio": {"enabled": True, "threshold": 4.0, "min_jump_db": 8, "chat_min": 1.5, "alone_z": 8,
              "wait_seconds": 25},
    "edit": {"layout": "", "facecam": [], "hook": True, "credit": True, "zoom_on_action": True, "zoom": 0.18,
             "reaction_delay": 6, "sound_effect": True, "sfx_dir": "sfx", "sfx_volume": 0.7,
             "end_text": "", "caption_size": 110, "censor": True, "action_from_audio": True,
             "tighten": True, "open_on_activity": True, "dead_air_seconds": 2.0, "find_trigger": True, "fill": 1.45, "story_trim": True, "lead_in_seconds": 10,
             "music": False, "music_dir": "music", "music_volume": 0.12, "hook_emoji": True,
             "trigger_window": 15, "setup_seconds": 4, "teaser": False},
    "discover": {"enabled": False, "games": ["Grand Theft Auto VI"], "min_viewers": 1000, "max_channels": 5,
                 "radar_channels": 40, "min_record_minutes": 5, "swap_margin": 1.5,
                 "languages": ["en"], "refresh_minutes": 5, "drop_after_minutes": 15, "never": [], "only": [],
                 "client_id": "", "client_secret": ""},
    "ai": {"enabled": True, "model": "claude-opus-5-5", "min_score": 7, "trim": True,
           "research": True, "research_model": "claude-opus-5-5", "research_hours": 6},
    "buffer": {"segment_seconds": 10, "minutes": 5, "quality": "best", "offline_poll_seconds": 60},
}


def load_config(path: Path) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    if path.exists():
        with open(path, "rb") as f:
            user = tomllib.load(f)
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    else:
        log.warning("%s not found, using defaults", path)
    return cfg


def make_scorer(cfg: dict) -> HypeScorer:
    d = cfg["detect"]
    from .scoring import DEFAULT_CUES
    return HypeScorer(window=d["window_seconds"], baseline_seconds=d["baseline_seconds"],
                      threshold=d["threshold"], min_rate=d["min_rate"], cooldown=d["cooldown_seconds"],
                      clip_votes=d["clip_votes"], warmup=d["warmup_seconds"],
                      cues=DEFAULT_CUES + list(d.get("extra_cues", [])), sustain=d.get("sustain", 0.5),
                      min_cue_share=d.get("min_cue_share", 0.25), min_chatters=d.get("min_chatters", 8))


def clip_range(c: dict, moment, warm=()) -> tuple[float, float]:
    """Where a clip starts and ends. Starts well before chat reacted (and before the hype began),
    and keeps going while chat stays hyped, up to max_seconds."""
    peak = moment.peak_time
    first, last = hype_span(warm, peak, c.get("gap_seconds", 8))
    if moment.onset is not None:
        first = min(first, moment.onset)
    start = min(peak - c["pre_seconds"], first - c.get("lead_seconds", 15))
    end = max(peak + c["post_seconds"], last + c["post_seconds"])
    mx = c.get("max_seconds", 90)
    if end - start > mx:
        start = max(start, peak + c["post_seconds"] - mx)
        end = start + mx
    return start, end


def ai_trim(review: dict, dur: float, action: float | None, trigger: float | None) -> tuple[float, float] | None:
    """Claude's suggested start/end for the story, made safe: never cuts the cause or the reaction,
    never leaves less than 8 seconds, and is ignored unless it removes at least 2 seconds."""
    try:
        s, e = float(review.get("start_at", 0)), float(review.get("end_at", dur))
    except (TypeError, ValueError):
        return None
    first = min(x for x in (trigger, action, dur) if x is not None)
    s = max(0.0, min(s, first - 2))
    e = min(dur, max(e, (action if action is not None else 0) + 3))
    if e - s < 8 or (s < 2 and dur - e < 2):
        return None
    return (s if s >= 2 else 0.0, e if dur - e >= 2 else dur)


def weak_reason(c: dict, moment, reacted: bool) -> str:
    """Why a clip is not good enough to keep when there is no AI review. Empty string = keep it.
    A clip is kept when chat went really wild (strong_score), viewers asked for a clip, the streamer
    was loud enough to trigger it, or a normal spike came with an audible reaction."""
    if moment.score >= c.get("strong_score", 8) or "clip" in moment.reason or "loud" in moment.reason:
        return ""
    if c.get("require_reaction", True) and not reacted:
        return f"mild chat spike ({moment.score}) with no audible reaction from the streamer"
    return ""


_RECENT_HOOKS: deque = deque(maxlen=8)   # last stock hooks used, so they rotate


def story_cut(dur: float, action: float | None, trigger: float | None, setup: float = 4,
              lead_in: float = 10, end: float | None = None, max_len: float | None = None,
              max_lead: float | None = None, min_len: float = 8, min_lead: float = 0.0) -> tuple[float, float] | None:
    """Without AI: start the clip a few seconds before the cause (or `lead_in` seconds before the
    reaction when no cause was found) instead of keeping the whole generous lead-in. Short moments
    come out short; the end still follows how long chat stayed hyped."""
    if action is None:
        return None
    s = (trigger - setup) if trigger is not None else (action - lead_in)
    if min_lead:
        s = min(s, action - min_lead)          # always show the build-up: the payoff lands near the end
    if max_lead is not None:
        s = max(s, action - max_lead)                                   # payoff early: viewers swipe in ~2 s
    end = dur if end is None else min(dur, max(end, action + 3))   # end when the reaction is over
    s = max(0.0, s) if s >= 2 else 0.0
    if max_len and end - s > max_len:
        end = s + max_len
    if end - s < min_len:      # too short: more build-up first (payoff near the end), then a bit more after
        s = max(0.0, end - min_len)
        end = min(dur, max(end, s + min_len))
    if end - s < min(8, dur) or (s <= 0.0 and end >= dur):
        return None
    return (round(s, 2), round(end, 2))


def frame_clip(cfg, horizontal: Path) -> dict:
    """Facecam-aware framing for the blur layout: zoom ("fill") and crop offset that keep the head in view."""
    from .facecam import facecam_for, framing
    e = cfg["edit"]
    head, how = (None, "facecam check off")
    if e.get("keep_face", True):
        try:
            head, how = facecam_for(horizontal.parent.parent, horizontal)
        except Exception as ex:      # never let framing break a clip
            log.warning("facecam detection failed: %s", ex)
    fill, x = framing(head, e.get("fill", 1.45))
    out = {"fill": fill, "crop_x": x, "head": list(head) if head else None, "how": how}
    from .facecam import in_game_column
    # the streamer's known webcam box (from earlier clips) counts too, even when this clip's detection missed it
    # (face turned away, dark scene); the render's strip check still falls back to full screen if no real face shows
    confident = head is not None and not in_game_column(head) and (
        "detected" in how or "confirmed" in how or ("cached" in how and e.get("trust_known_cam", True)))
    if confident and e.get("auto_stack", True) and (e.get("layout") or "blur") == "blur":
        cam = cam_window(head)
        if duplicate_layout(horizontal, cam):
            out["how"] = how + "; cam strip would repeat the gameplay, using full-screen gameplay"
        else:
            out.update(layout="stack", cam=cam)
    return out


GAME_CROP = [0.2857, 0.0, 0.4286, 1.0]       # the centre gameplay crop of a 16:9 frame in the full-screen styles


def duplicate_layout(horizontal: Path, cam) -> bool:
    """True when the facecam strip would show the same thing as the gameplay below it (the cam window sits
    in the gameplay crop, or the two crops look alike)."""
    from .facecam import _frames, same_content
    x, y, w, h = cam
    inter = max(0.0, min(x + w, GAME_CROP[0] + GAME_CROP[2]) - max(x, GAME_CROP[0])) * h
    if w * h and inter / (w * h) > 0.3:
        return True
    try:
        return same_content(_frames(horizontal, 6), cam, GAME_CROP)
    except Exception:
        return False


def cam_window(head, zoom: float = 1.0) -> list[float]:
    """A 16:9 window (as frame fractions) around the streamer's head for the stacked layout. In a 16:9
    frame a region is 16:9 when its width and height fractions are equal; it is always big enough to
    hold the whole head with room around it, so the head is never cut off."""
    hx, hy, hw, hh = head
    size = min(1.0, max(0.14, hw * 1.6, hh * 1.6))
    if zoom and zoom > 1.0:      # zoom in on the cam, but the whole head always fits
        size = max(max(hw, hh) * 1.05, size / zoom)
    cx, cy = hx + hw / 2, hy + hh / 2
    x = min(max(0.0, cx - size / 2), 1.0 - size)
    y = min(max(0.0, cy - size / 2), 1.0 - size)
    return [round(x, 4), round(y, 4), round(size, 4), round(size, 4)]


def _save_framing(meta_path: Path, frame: dict) -> None:
    try:
        m = json.loads(meta_path.read_text(encoding="utf-8"))
        m["framing"] = frame
        meta_path.write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")
    except (OSError, ValueError):
        pass


def apply_style(frame: dict, style: dict | None) -> dict:
    """The review page's zoom choices on top of the automatic framing (head never cut off)."""
    from .facecam import framing
    style = style or {}
    out = dict(frame)
    gz, cz = style.get("game_zoom"), style.get("cam_zoom")
    px, py = float(style.get("pan_x") or 0), float(style.get("pan_y") or 0)
    head = tuple(frame["head"]) if frame.get("head") else None
    if out.get("layout") == "stack":
        if cz and head:
            out["cam"] = cam_window(head, float(cz))
        out["game_zoom"] = float(gz) if gz else 1.0
        out["pan"] = (px, py)
    elif gz or px:
        out["fill"], out["crop_x"] = framing(head, float(gz) if gz else frame["fill"], pan=px)
    return out


def music_choice(cfg: dict, style: dict | None) -> tuple[Path | None, float]:
    """(track file or None, volume) for a clip: its own choice from the review page, else the default."""
    e = cfg["edit"]
    folder = Path(e.get("music_dir", "music"))
    style = style or {}
    name = style.get("music") if "music" in style else (e.get("default_music") or "")
    vol = float(style.get("music_volume", e.get("music_volume", 0.12)))
    if not name and e.get("music") and "music" not in style:      # old setting: a random track per clip
        import random
        pool = [t for t in folder.glob("*") if t.suffix.lower() in (".mp3", ".m4a", ".wav", ".aac", ".ogg", ".flac")]
        return (random.choice(pool) if pool else None), vol
    if not name:
        return None, vol
    f = folder / Path(name).name
    return (f if f.exists() else None), vol


def _render_vertical(cfg, horizontal, words, hook, highlights, credit, action, frame: dict | None = None,
                     style: dict | None = None):
    c, e = cfg["clip"], cfg["edit"]
    given = frame if frame is not None else None
    frame = apply_style(frame or frame_clip(cfg, horizontal), style)
    out = _render_once(cfg, horizontal, words, hook, highlights, credit, action, frame, style)
    if e.get("style", "fncs") != "fncs" or not e.get("qc", True):
        return out
    # automatic quality check: fix what a re-render can fix, record the rest (qc.json, shown on the review page)
    import json as _json
    from . import qc as _qc
    stack = frame.get("layout") == "stack" and bool(frame.get("cam"))
    expect_x = None
    if stack and frame.get("head"):             # where the known webcam box puts the face inside the strip
        from .fncs import strip_crop
        sx, sy, sw, sh = strip_crop(frame["cam"])
        hx, hy, hw, hh = frame["head"]
        expect_x = min(1.0, max(0.0, (hx + hw / 2 - sx) / sw)) if sw else None
    try:
        q = _qc.check(out, stack, expect_x)
        if q["fix"] == "cam":
            log.info("QC %s: %s -> full-screen gameplay", horizontal.parent.name, "; ".join(q["issues"]))
            frame = {**frame, "layout": "crop", "cam": None, "how": (frame.get("how") or "") + "; QC: cam strip failed"}
            if given is not None:     # the caller saves this dict as meta["framing"]: record the full-screen fallback
                given.update(layout="crop", cam=None, how=frame["how"])
            try:
                _save_framing(horizontal.parent / "meta.json", {**(given or frame)})
            except Exception:
                pass
            out = _render_once(cfg, horizontal, words, hook, highlights, credit, action, frame, style)
            q2 = _qc.check(out, False)
            q = {**q2, "fixed": "cam strip failed (" + "; ".join(q["issues"]) + "), re-rendered full screen"}
        elif q["fix"] == "blur":
            log.info("QC %s: %s -> no punch zoom", horizontal.parent.name, "; ".join(q["issues"]))
            out = _render_once(cfg, horizontal, words, hook, highlights, credit, action,
                               {**frame, "game_zoom": 1.0}, style, punch=0.0)
            q = {**_qc.check(out, stack), "fixed": "blurry, re-rendered without zooms"}
        (horizontal.parent / "qc.json").write_text(_json.dumps(q))
    except Exception as ex:          # the check must never lose a clip
        log.warning("QC failed for %s: %s", horizontal.parent, ex)
    return out


def _render_once(cfg, horizontal, words, hook, highlights, credit, action, frame, style, punch=None):
    c, e = cfg["clip"], cfg["edit"]
    track, vol = music_choice(cfg, style)
    return render(horizontal, words=words if c["captions"] else [], hook=hook, highlights=highlights, punch=punch,
                  hook_size=e.get("hook_size"),
                  credit=credit, censor=e.get("censor", True), action_time=action,
                  layout=frame.get("layout") or e.get("layout") or c.get("vertical", "blur"),
                  facecam=frame.get("cam") or e.get("facecam") or None,
                  zoom=e["zoom"] if e["zoom_on_action"] else 0, sfx=e["sound_effect"], sfx_dir=Path(e["sfx_dir"]),
                  sfx_volume=e["sfx_volume"], cta=e["end_text"], caption_size=e["caption_size"],
                  fill=frame["fill"], crop_x=frame["crop_x"], music_dir=None,
                  music_volume=vol, music_file=track if track is not None else None,
                  game_zoom=frame.get("game_zoom", 1.0), pan=frame.get("pan", (0.0, 0.0)),
                  duck=e.get("music_duck", True), style=e.get("style", "fncs"),
                  speed_up=float(e.get("speed_up", 1.75) or 0), sfx_every=float(e.get("sfx_density", 3) or 0))


def _prepare(cfg, horizontal: Path, peak_offset: float, forced_action: float | None = None,
             forced_trigger: float | None = None):
    """Finds the reaction (loudest point before chat peaked) and the trigger that caused it (the first
    sudden event before the reaction), then tightens the clip without ever cutting between the two.
    Returns (action time in the final clip, keep ranges, seconds removed, original duration, trigger, action)
    where the last two are times in the uncut clip."""
    e = cfg["edit"]
    dur = duration(horizontal)
    lv = levels(horizontal)
    action = forced_action
    if action is None and e.get("action_from_audio", True):
        action = loudest_point(lv, peak_offset - 15, peak_offset + 1)
    reacted = action is not None        # the streamer (or the game) got audibly loud before chat peaked
    if action is None:
        action = max(0.5, peak_offset - e["reaction_delay"])   # chat reacts after the action happens
    mv = motion(horizontal) if e.get("tighten", True) or e.get("find_trigger", True) else []
    trigger = forced_trigger
    if trigger is None and e.get("find_trigger", True):
        trigger = find_trigger(lv, mv, action - e.get("trigger_window", 15), action - 0.5)
    story_start = max(0.0, (trigger if trigger is not None else action) - e.get("setup_seconds", 4))
    story_end = max(action, min(peak_offset, dur)) + 3
    keep, removed = [(0.0, dur)], 0.0
    teaser = action if e.get("teaser", False) else None
    if e.get("tighten", True) or teaser is not None:
        keep, removed = tighten(horizontal, action, dur, lv, mv, teaser_at=teaser,
                                open_on_activity=e.get("open_on_activity", True) and e.get("tighten", True),
                                min_dead=e.get("dead_air_seconds", 2.0) if e.get("tighten", True) else 10 ** 6,
                                protect=(story_start, story_end))
    final_action = remap(action, keep)
    if teaser is not None and final_action is not None:
        final_action += 1.5
    return final_action, keep, removed, dur, trigger, action, reacted


def _recent_hooks(out_root) -> list[str]:
    from .hooks import recent_hooks
    try:
        return recent_hooks(Path(out_root).parent if Path(out_root).name == "_rejected" else Path(out_root).parent)
    except Exception:
        return []


def finish_clip(cfg: dict, channel: str, horizontal: Path, moment, out_root: Path,
                peak_offset: float | None = None, credit_name: str | None = None,
                source: dict | None = None) -> Path:
    """Tighten, transcribe, AI review, viral edit, metadata. Returns the final clip folder.
    peak_offset = seconds into the clip where chat peaked.
    source = {"file", "start", "end"}: the wider recording this clip was cut from (for trimming later)."""
    c, ai, e = cfg["clip"], cfg["ai"], cfg["edit"]
    if peak_offset is None:
        peak_offset = c["pre_seconds"]
    action, keep, removed, full_dur, trigger, raw_action, reacted = _prepare(cfg, horizontal, peak_offset)
    transcript, words = ("", [])
    if c["captions"]:
        transcript, words = transcribe(horizontal, c["whisper_model"])
    q = cfg.get("quality", {})
    if q.get("banners", True):
        from .gamehud import FORTNITE as _FN
        from .action import patterns as _apat
        pats = cfg.get("game_banners") or {**_FN, "lobby": f"(?:{_FN['lobby']})|(?:{_apat(cfg, cfg.get('game', ''))['lobby']})"}
        found = read_banners(horizontal, patterns=pats)
    else:
        found = []
    peak_now = remap(peak_offset, keep) if keep else peak_offset
    confirmed = reacted
    if found and peak_now is not None:
        hit = next((t for t, k in found if k in ("win", "kill", "death") and peak_now - 20 <= t <= peak_now + 2), None)
        if hit is not None and not reacted:
            action, confirmed = hit, True        # the game itself shows when it happened
    guard = (moment.stats or {}).get("guard", "")
    if not guard and asked_for_chat(words, peak_now):
        guard = "streamer asked chat to type"
    if not guard and "loud" in moment.reason and action is not None and \
            sum(1 for a, b, w in words if abs(a - action) <= 5) < 3:
        guard = "loud noise but no speech"
    skip = ""
    if q.get("prefilter", True):          # cheap non-gameplay checks: never edit / render these
        from .prefilter import check as _prefilter
        try:
            skip = _prefilter(channel, found, min(full_dur, 90), moment.sample_messages, q)
        except Exception as ex:
            log.warning("prefilter failed: %s", ex)
    background = ""
    who = credit_name or (None if channel.startswith("vod-") else channel)
    if ai["enabled"] and ai.get("research", True) and who:
        background = as_prompt(get_context(who, out_root, ai.get("research_model", "claude-opus-5-5"),
                                           cfg.get("game", ""), ai.get("research_hours", 6)))
    dur_now = full_dur - removed
    trig_now = remap(trigger, keep) if trigger is not None else None
    review = claude_review(channel, moment.sample_messages, transcript, ai["model"], cfg.get("game", ""),
                           background, video=horizontal, words=words, action=action, trigger=trig_now,
                           duration=dur_now, reason=moment.reason) if ai["enabled"] else None
    rejected = bool(review) and (not review.get("keep", True) or review.get("score", 10) < ai["min_score"])
    too_short = full_dur < c.get("min_source_seconds", 6)   # the recording had only just started: no clip
    weak = ""
    ai_cut = None
    if review and not rejected and ai.get("trim", True):
        ai_cut = ai_trim(review, dur_now, action, trig_now)
    elif not review and e.get("story_trim", True):
        end_at, end_why = None, "no action found"
        if action is not None:
            end_at, end_why = reaction_end(levels(horizontal), action, dur_now,
                                           min_after=e.get("min_after_action", 4),
                                           max_after=e.get("after_action_seconds", 15))
            lobby = first_banner(found, "lobby", after=action + 1)
            if lobby is not None and lobby + 1 < end_at:
                end_at, end_why = max(action + e.get("min_after_action", 4), lobby + 1), "back to lobby screen"
        two = "second loud event" in end_why
        ai_cut = story_cut(dur_now, action, trig_now, e.get("setup_seconds", 4), e.get("lead_in_seconds", 10),
                           end=end_at, max_len=c.get("max_clip_seconds", 45) * (60 / 45 if two else 1),
                           max_lead=e.get("max_lead_seconds", 6), min_len=c.get("min_clip_seconds", 12),
                           min_lead=e.get("min_lead_seconds", 0))
        log.info("[%s] clip end: %s", channel, end_why)
    if not rejected:
        if ai_cut:
            apply_cuts(horizontal, [ai_cut])
            words = [(a - ai_cut[0], b - ai_cut[0], w) for a, b, w in words if ai_cut[0] <= a and b <= ai_cut[1]]
            if action is not None:
                action -= ai_cut[0]
            removed += dur_now - (ai_cut[1] - ai_cut[0])

    shift = ai_cut[0] if (ai_cut and not rejected) else 0.0
    found_now = [(round(t - shift, 1), k) for t, k in found if t >= shift]
    length_now = full_dur - removed
    after = {t for t, k in found_now if k == "lobby" and action is not None and t > action}
    st = moment.stats or {}
    viral, viral_why = viral_score(
        game_action=st.get("game_action", 0), chat_score=moment.score or 0, cue_share=st.get("cue_share", (st.get("cue", 0) / st["rate"]) if st.get("rate") else 0),
        chatters=st.get("uniq", 0), reacted=bool(confirmed), words=words, action=action, banners=found_now,
        length=length_now, guard=guard, lobby_share=len(after) / max(1.0, length_now - (action or 0)))
    low_score = ""
    if not review and viral < q.get("min_viral", 45):   # no AI: the viral score is the quality gate
        low = f"viral score {viral} < {q.get('min_viral', 45)}: " + "; ".join(w for w in viral_why if w.startswith("-")) \
            or f"viral score {viral}"
        if q.get("low_score_to_rejected", False) or guard:   # a real false alarm (chat asked to type, noise
            rejected, weak = True, (f"{guard}: " if guard else "") + low   # without speech) or the old behaviour
        else:                                             # a rough score: show the edited clip, labelled
            low_score = low
    hook, options = "", []
    name = who or channel
    if e["hook"]:
        options = normalize_hooks(review) or hook_options(name, moment.sample_messages, moment.reason, words=words, action=action,
                                                            recent=_recent_hooks(out_root))
        if not e.get("hook_emoji", True):
            options = [{**o, "text": split_emoji(o["text"])[0]} for o in options]
        if not review and options:   # no AI: don't give clips in a row the same stock hook
            fresh = [o for o in options if split_emoji(o["text"])[0].strip() not in _RECENT_HOOKS]
            options = fresh + [o for o in options if o not in fresh]
        hook = options[0]["text"] if options else pick_hook(None)
        _RECENT_HOOKS.append(split_emoji(hook)[0].strip())
    description = (review or {}).get("description") or (
        fallback_description(name, cfg.get("game", ""), moment.sample_messages, moment.reason) if who else "")
    credit = f"twitch.tv/{who}" if e["credit"] and who else ""
    highlights = (review or {}).get("highlight_words", [])
    # always edit before anything judges the clip: a raw, unzoomed cut makes a good moment look bad
    frame = frame_clip(cfg, horizontal)
    if too_short:
        rejected, weak = True, f"the recording had only {full_dur:.1f} s of this moment (stream or recording just started)"
    elif skip:
        rejected, weak = True, "skipped before editing (not gameplay): " + skip
    else:
        _render_vertical(cfg, horizontal, words, hook, highlights, credit, action if confirmed else None, frame)
        log.info("[%s] framing: %s, fill %.2f", channel, frame["how"], frame["fill"])
    meta = {"channel": channel, "peak_time": moment.peak_time,
            "peak_local": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(moment.peak_time))
            if moment.peak_time > 1e9 else None,
            "score": moment.score, "reason": moment.reason, "stats": moment.stats, "hook": hook,
            "hook_options": options, "description": description, "weak": weak, "reacted": reacted,
            "framing": frame, "viral": viral, "viral_reasons": viral_why, "banners": found_now[:40],
            "guard": guard,
            "credit": credit, "highlights": highlights, "words": [[round(a, 2), round(b, 2), w] for a, b, w in words],
            "action": round(action, 2) if action is not None else None,
            "length": round(full_dur - removed, 1), "dead_air_cut": round(removed, 1),
            "chat": moment.sample_messages, "transcript": transcript, "background": background, "ai": review}
    from .sensitive import check as _sensitive
    flag = _sensitive(moment.sample_messages, transcript)
    if flag:
        meta["sensitive"] = flag
    if source:
        s0 = source["start"]
        if ai_cut and len(keep) == 1:       # show the tightened range in the review page's trim panel
            source = {**source, "start": s0 + ai_cut[0], "end": s0 + ai_cut[1]}
        meta.update({"source": source["file"], "source_start": round(source["start"], 2), "source_end": round(source["end"], 2),
                     "peak_in_source": round(s0 + peak_offset, 2),
                     "action_in_source": round(s0 + raw_action, 2),
                     "trigger_in_source": round(s0 + trigger, 2) if trigger is not None else None})
    meta["trigger_at"] = round(trigger, 1) if trigger is not None else None
    folder = horizontal.parent
    if low_score:
        meta["low_score"] = low_score
    (folder / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    if review:
        (folder / "post.txt").write_text(
            f"{review.get('title', '')}\n\n{review.get('caption', '')}\n\n{description}\n", encoding="utf-8")
    elif description:
        (folder / "post.txt").write_text(f"{hook}\n\n{description}\n", encoding="utf-8")
    if rejected:
        dest = out_root / "_rejected" / folder.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(folder), str(dest))
        if review:
            log.info("clip rejected by AI (%s/10): %s", review.get("score"), review.get("why"))
        else:
            log.info("clip skipped: %s", weak)
        return dest
    log.info("CLIP SAVED %s  score=%.1f  %s  %.0fs (cut %.0fs dead air)  %s", folder, moment.score, moment.reason,
             full_dur - removed, removed, hook)
    return folder


def normalize_hooks(review: dict | None) -> list[dict]:
    """Claude's hook options as [{"text", "note"}], its chosen hook first."""
    if not review:
        return []
    out = []
    for h in [review.get("hook")] + list(review.get("hooks") or []):
        if isinstance(h, str):
            h = {"text": h, "note": ""}
        if isinstance(h, dict) and h.get("text") and h["text"].strip():
            text = h["text"].strip()
            same = next((o for o in out if split_emoji(o["text"])[0].upper() == split_emoji(text)[0].upper()), None)
            if same:        # the chosen hook is repeated in the list: keep the copy with emoji and note
                if len(text) > len(same["text"]):
                    same["text"] = text
                same["note"] = same["note"] or h.get("note", "")
            else:
                out.append({"text": text, "note": h.get("note", "")})
    return out[:3]


def rehook(cfg: dict, folder: Path, hook: str, style_override: dict | None = None) -> Path:
    """Re-render a clip with a different hook (picked or typed in the review page)."""
    meta_path = folder / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    horizontal = folder / "horizontal.mp4"
    words = [tuple(w) for w in meta.get("words") or []]
    if not words and cfg["clip"]["captions"] and "words" not in meta:
        _, words = transcribe(horizontal, cfg["clip"]["whisper_model"])
    frame = meta.get("framing") or frame_clip(cfg, horizontal)
    _render_vertical(cfg, horizontal, words, hook, meta.get("highlights", []), meta.get("credit", ""),
                     meta.get("action"), frame, style_override if style_override is not None else meta.get("style"))
    _save_framing(folder / "meta.json", frame)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.update({"hook": hook, "trim": "rendering" if style_override is not None else "done"})   # 1st of 2 passes
    if not (meta.get("ai") or {}).get("title") and (folder / "post.txt").exists():
        (folder / "post.txt").write_text(f"{hook}\n\n{meta.get('description', '')}\n", encoding="utf-8")
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    return folder


def restyle(cfg: dict, folder: Path, style: dict | None) -> Path:
    """Re-render a clip with new zoom / music choices (None = back to automatic)."""
    meta_path = folder / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if style is None:
        meta.pop("style", None)
    else:
        meta["style"] = style
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    nomusic = folder / "vertical_nomusic.mp4"
    if style and style.get("music"):
        # also keep a copy without music, to add a licensed trending sound inside TikTok / Shorts instead
        rehook(cfg, folder, meta.get("hook", ""), style_override={**style, "music": ""})
        shutil.copyfile(folder / "vertical.mp4", nomusic)
    else:
        nomusic.unlink(missing_ok=True)
    return rehook(cfg, folder, meta.get("hook", ""))


def retrim(cfg: dict, folder: Path, start: float, end: float) -> Path:
    """Re-cut a clip from its saved source recording (used by the review page) and redo the edit,
    keeping the AI's hook, title and caption."""
    meta_path = folder / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    src = folder / meta["source"]
    total = duration(src)
    start, end = max(0.0, float(start)), min(float(end), total)
    if end - start < 3:
        raise ValueError("clip must be at least 3 seconds")
    horizontal = cut_from_file(src, start, end, folder)
    peak = meta.get("peak_in_source", start) - start
    act = meta.get("action_in_source")
    forced = act - start if act is not None and 0 <= act - start <= end - start else None
    trg = meta.get("trigger_in_source")
    forced_trg = trg - start if trg is not None and 0 <= trg - start <= end - start else None
    pcfg = {**cfg, "edit": {**cfg["edit"], "teaser": True}} if meta.get("teaser") else cfg   # per-clip cold open
    action, keep, removed, full_dur, _, _, _ = _prepare(pcfg, horizontal, peak, forced, forced_trg)
    transcript, words = ("", [])
    if cfg["clip"]["captions"]:
        transcript, words = transcribe(horizontal, cfg["clip"]["whisper_model"])
    frame = meta.get("framing") or frame_clip(cfg, horizontal)
    _render_vertical(cfg, horizontal, words, meta.get("hook", ""), meta.get("highlights", []),
                     meta.get("credit", ""), action, frame, meta.get("style"))
    _save_framing(folder / "meta.json", frame)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))    # may have been re-marked meanwhile
    meta.update({"source_start": round(start, 2), "source_end": round(end, 2), "transcript": transcript,
                 "words": [[round(a, 2), round(b, 2), w] for a, b, w in words],
                 "action": round(action, 2) if action is not None else None,
                 "length": round(full_dur - removed, 1), "dead_air_cut": round(removed, 1), "trim": "done"})
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    return folder


# ---------------------------------------------------------------------------- live mode
class ClipWorker(threading.Thread):
    """Cuts clips one at a time so several channels don't overload the CPU. Each clip waits until
    chat has calmed down (so long moments get long clips) and the recording has caught up."""

    def __init__(self, cfg, stop):
        super().__init__(daemon=True, name="clipper")
        self.cfg, self.stop, self.jobs = cfg, stop, queue.Queue()
        self.pending: list = []
        self.covered: dict[str, list] = {}

    def _covered(self, channel, t):
        return any(s <= t <= e for s, e in self.covered.get(channel, []))

    def run(self):
        c = self.cfg["clip"]
        pad = c.get("source_padding", 20)
        while not self.stop.is_set():
            try:
                while True:
                    self.pending.append(self.jobs.get_nowait())
            except queue.Empty:
                pass
            ready = None
            for job in self.pending:
                channel, rec, moment, scorer = job
                start, end = clip_range(c, moment, list(scorer.warm) if scorer else ())
                if time.time() >= end + pad + rec.segment_seconds + 3:
                    ready = job, start, end
                    break
            if not ready:
                time.sleep(1)
                continue
            (channel, rec, moment, scorer), start, end = ready
            self.pending.remove(ready[0])
            if self._covered(channel, moment.peak_time):
                log.info("[%s] %s at %s is already in a clip, skipping", channel, moment.reason,
                         time.strftime("%H:%M:%S", time.localtime(moment.peak_time)))
                continue
            segs = rec.covering(start - pad, end + pad)
            if not segs:
                log.warning("[%s] hype detected but no video buffered (offline or just started)", channel)
                continue
            out_root = Path(self.cfg["output_dir"]) / channel
            folder = out_root / time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(moment.peak_time))
            try:
                source = join_segments(segs, folder / "source.mp4")
                t0 = segs[0][0]
                s_rel = max(0.0, start - t0)
                e_rel = min(end, segs[-1][1]) - t0
                horizontal = cut_from_file(source, s_rel, e_rel, folder)
                self.covered.setdefault(channel, []).append((t0 + s_rel, t0 + e_rel))
                self.covered[channel] = self.covered[channel][-20:]
                finish_clip(self.cfg, channel, horizontal, moment, out_root, moment.peak_time - t0 - s_rel,
                            source={"file": "source.mp4", "start": s_rel, "end": e_rel})
                if not c.get("keep_source", True):
                    source.unlink(missing_ok=True)
            except Exception:
                log.exception("[%s] failed to make clip", channel)


def sweep_buffers(buffer_dir: Path, active: set[str], max_age: float, now: float | None = None) -> int:
    """Delete buffer segments of channels that are no longer recording (left over after a swap,
    a crash or a restart) once they are older than max_age seconds. Keeps disk use bounded.
    Active channels clean up their own buffer. Returns the number of files removed."""
    now = time.time() if now is None else now
    removed = 0
    if not buffer_dir.is_dir():
        return 0
    for d in buffer_dir.iterdir():
        if not d.is_dir() or d.name in active:
            continue
        for f in d.glob("*.ts"):
            try:
                if f.stat().st_mtime < now - max_age:
                    f.unlink()
                    removed += 1
            except OSError:
                pass
        try:
            d.rmdir()          # only succeeds when empty
        except OSError:
            pass
    return removed


def _sigterm(signum, frame):
    raise KeyboardInterrupt   # launchd / kill stop the clipper like Ctrl+C, so recorders shut down


def select_recordings(heat: dict, recording: set, rec_started: dict, keep_pins: list, watch: set,
                      auto: bool, slots: int, now: float, d: dict, big_live: set | None = None,
                      viewers: dict | None = None, watchlist: set | None = None) -> list[str]:
    """Who gets a recording slot.
    big_first (default): while any watch-list / famous streamer is live (big_live), the slots go to them
    (hottest chats first); small channels (pins not on those lists, under small_viewers when the count is
    known) are only recorded when none of the big ones are live.
    Otherwise: pinned favourites (while live), plus the hottest other chats; watch-list streamers only
    compete when their chat is clearly hot (heat >= watch_min_heat) or they're already recording."""
    if d.get("big_first", True) and big_live:
        v = viewers or {}
        big = {c for c in big_live if c in heat} | {c for c in keep_pins if v.get(c, 0) >= d.get("small_viewers", 2000)}
        if big:
            pool = {c: h for c, h in heat.items() if c in big}
            n_slots = d.get("max_channels", slots) if not auto else slots
            first = [c for c in d.get("priority", []) if c in big]      # e.g. kaicenat: always a slot while live
            # then live watch-list streamers (hottest first), before the other big / famous names
            wl = watch if watchlist is None else watchlist
            first += sorted((c for c in big if c in wl and c not in first), key=lambda c: -heat.get(c, 0))
            first = first[:n_slots]
            return choose_recording(pool, rec_started, d.get("max_channels", slots) if not auto else slots,
                                    first, now, d["min_record_minutes"], d["swap_margin"])
    wmin = d.get("watch_min_heat", 1.5)
    pool = {c: h for c, h in heat.items() if c in keep_pins or c in recording
            or (c in watch and h >= wmin) or (auto and c not in watch)}
    eff = slots if auto else len(keep_pins) + d.get("watch_slots", 2)
    return choose_recording(pool, rec_started, eff, keep_pins, now, d["min_record_minutes"], d["swap_margin"])


def famous_list(cfg: dict) -> list[str]:
    from . import control
    w = control.read(cfg["output_dir"]).get("famous")
    return sorted(w) if w is not None else [c.lower() for c in cfg["discover"].get("famous", [])]


def check_live(logins: list[str], workers: int = 6) -> set[str]:
    """Which of these Twitch channels are live right now (streamlink, no keys needed)."""
    from concurrent.futures import ThreadPoolExecutor
    from .review import lookup_streamer

    def one(n):
        try:
            return n if lookup_streamer(n).get("live") else None
        except Exception:
            return None
    with ThreadPoolExecutor(workers) as ex:
        return {n for n in ex.map(one, logins) if n}


def watch_list(cfg: dict) -> list[str]:
    """Big streamers whose chats are always on the radar (review page edits win over config.toml)."""
    from . import control
    w = control.read(cfg["output_dir"]).get("watch")
    return sorted(w) if w is not None else [c.lower() for c in cfg["discover"].get("watch", [])]


def control_channels(cfg: dict):
    from . import control
    return control.read(cfg["output_dir"])["channels"]


def run_live(cfg: dict):
    """Chat radar on many channels + video recording on the hottest few."""
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not found. Install it first (see README).")
    signal.signal(signal.SIGTERM, _sigterm)   # launchd / kill stop it like Ctrl+C, so recorders shut down
    buf_age = cfg["buffer"]["minutes"] * 60 * 2   # 2x the buffer, so clips being cut are never touched
    n_old = sweep_buffers(Path(cfg["buffer_dir"]), set(), 0)
    if n_old:
        log.info("removed %d old buffer files from the last run", n_old)
    d, buf = cfg["discover"], cfg["buffer"]
    pinned = [c.lower().strip() for c in cfg["channels"] if c.strip() and "your_streamer" not in c]
    api = None
    if d["enabled"]:
        from .discover import from_config, pick_channels
        try:
            api = from_config(cfg)
        except ValueError as e:
            sys.exit(str(e))
    elif not pinned and control_channels(cfg) is None:
        log.warning("No streamers to watch yet: add some on the review page (Streamers), or in config.toml.")
    slots = d["max_channels"] if api else max(d["max_channels"], len(pinned))

    stop = threading.Event()
    worker = ClipWorker(cfg, stop)
    worker.start()
    radar: dict[str, ChannelChat] = {}
    radar_lock = threading.Lock()
    viewers: dict[str, int] = {}

    def on_msg(ch, ts, user, text):
        cc = radar.get(ch)
        if cc:
            cc.add(ts, user, text)
    chat = MultiChat(on_msg, stop)
    chat.start()

    recorders: dict[str, Recorder] = {}
    rec_stops: dict[str, threading.Event] = {}
    rec_started: dict[str, float] = {}
    missing_since: dict[str, float] = {}
    score_logs: dict[str, object] = {}
    next_discover = next_choose = next_status = 0.0
    log.info("Clips go to %s/. Press Ctrl+C to stop.", cfg["output_dir"])
    if cfg.get("review_port"):
        from .review import serve
        from .review import check_host
        host = cfg.get("review_host") or "127.0.0.1"
        try:
            check_host(host, os.environ.get("REVIEW_PASSWORD", "").strip())
            threading.Thread(target=serve, args=(cfg["output_dir"], cfg["review_port"], False, cfg), daemon=True).start()
            log.info("Review clips at http://localhost:%s", cfg["review_port"])
        except ValueError as e:
            log.error("review page not started: %s", e)

    # last-stream scan: offline favourites get their latest past stream checked once (low priority)
    bstate = {"paused": False}
    bf = cfg.get("backfill", {})
    vod_queue: list = []          # big streamers whose stream just ended (filled by the famous loop)
    if bf.get("enabled", True) and (pinned or bf.get("big_ended", True)):
        from .backfill import scan as backfill_scan

        def backfill_loop():
            stop.wait(bf.get("start_after_minutes", 5) * 60)
            while not stop.is_set():
                while vod_queue and not stop.is_set() and not bstate["paused"]:
                    ch = vod_queue.pop(0)          # a big streamer's stream that just ended
                    try:
                        log.info("[%s] ended-stream scan: %s", ch, backfill_scan(cfg, ch, stop))
                    except Exception as ex:
                        log.warning("[%s] ended-stream scan failed: %s", ch, ex)
                for ch in list(pinned):
                    if stop.is_set() or bstate["paused"]:
                        break
                    r = recorders.get(ch)
                    if r is not None and r.live:
                        continue                  # live now: the live clipper handles it
                    try:
                        log.info("[%s] last-stream scan: %s", ch, backfill_scan(cfg, ch, stop))
                    except Exception as ex:
                        log.warning("[%s] last-stream scan failed: %s", ch, ex)
                stop.wait(bf.get("check_minutes", 30) * 60)
        threading.Thread(target=backfill_loop, daemon=True, name="backfill").start()

    # AI editor: when there are new candidates, run Claude (on the owner's plan) at most every N minutes
    ae = cfg.get("ai_editor", {})
    if ae.get("enabled", True):
        import subprocess as _sp

        def ai_loop():
            from . import aieditor, control as _ctl
            stop.wait(ae.get("start_after_minutes", 3) * 60)
            while not stop.is_set():
                try:
                    root = Path(cfg["output_dir"]).resolve()
                    on = _ctl.read(cfg["output_dir"]).get("ai_editor", True)
                    if on and not bstate["paused"] and aieditor.candidates(root, ae.get("hours", 24), 1):
                        log.info("AI editor: new candidates, starting a run (low priority)")
                        _sp.run(["nice", "-n", "10", sys.executable, "-m", "afkclipper", "ai-edit",
                                 "--max", str(ae.get("max_per_run", 12))], cwd=Path(__file__).resolve().parent.parent,
                                stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, timeout=3 * 3600)
                        log.info("AI editor run finished: %s", aieditor.status(root).get("note") or
                                 {k: aieditor.status(root).get(k) for k in ("looked", "kept", "fallback")})
                except Exception as ex:
                    log.warning("AI editor loop: %s", ex)
                stop.wait(ae.get("every_minutes", 25) * 60)
        threading.Thread(target=ai_loop, daemon=True, name="ai-editor").start()

    # famous streamers: check who's live every few minutes (cheap), only live ones' chats go on the radar
    famous_live: set = set()
    big_live: set = set()

    def famous_loop():
        seen_live: set = set()
        while not stop.is_set():
            try:
                names = sorted({n for n in famous_list(cfg) + watch_list(cfg) if n not in pinned})
                live_now = check_live(names) if names else set()
                if len(seen_live) >= 3 and len(live_now) <= len(seen_live) // 4:
                    # almost everyone "went offline" at once: that's the network (or the Mac waking), not Twitch
                    log.warning("famous check: %d of %d live dropped at once, ignoring this check (network?)",
                                len(seen_live) - len(live_now), len(seen_live))
                    stop.wait(60)
                    continue
                ended = seen_live - live_now
                seen_live.clear(); seen_live.update(live_now)
                if ended and bf.get("enabled", True) and bf.get("big_ended", True):
                    for n in sorted(ended):
                        if n not in vod_queue:
                            vod_queue.append(n)
                    log.info("big streamers went offline: %s (queued their stream for the best-moments scan)",
                             ", ".join(sorted(ended)))
                famous_live.clear(); famous_live.update(live_now)
                log.info("famous streamers live now: %d of %d (%s)", len(live_now), len(names),
                         ", ".join(sorted(live_now)[:12]) + ("..." if len(live_now) > 12 else ""))
            except Exception as ex:
                log.warning("famous live check failed: %s", ex)
            stop.wait(d.get("famous_check_minutes", 5) * 60)
    threading.Thread(target=famous_loop, daemon=True, name="famous").start()

    au = cfg["audio"]
    audio_hits: queue.Queue = queue.Queue()
    pending_audio: list = []

    def audio_loop():
        """Measures the loudness of each finished buffer segment of every recorded stream."""
        watches: dict[str, LoudnessWatch] = {}
        seen: dict[str, set] = {}
        while not stop.is_set():
            for ch, rec in list(recorders.items()):
                try:
                    segs = rec.segments()[:-1]          # the newest one is still being written
                except Exception:
                    continue
                w = watches.setdefault(ch, LoudnessWatch(threshold=au["threshold"], min_jump=au["min_jump_db"],
                                                         cooldown=cfg["detect"]["cooldown_seconds"]))
                done = seen.setdefault(ch, set())
                for s0, _, p in segs:
                    if p in done:
                        continue
                    done.add(p)
                    for i, db in enumerate(levels(p)):
                        hit = w.add(s0 + i * STEP, db)
                        if hit:
                            audio_hits.put((ch, *hit))
                seen[ch] = {p for p in done if p.exists()}
            for ch in list(watches):
                if ch not in recorders:
                    watches.pop(ch)
                    seen.pop(ch, None)
            stop.wait(3)

    if au.get("enabled", True):
        threading.Thread(target=audio_loop, daemon=True, name="loudness").start()

    def start_rec(ch):
        ev = threading.Event()
        r = Recorder(ch, Path(cfg["buffer_dir"]) / ch, ev, buf["segment_seconds"], buf["minutes"],
                     buf["quality"], buf["offline_poll_seconds"])
        r.start()
        recorders[ch], rec_stops[ch], rec_started[ch] = r, ev, time.time()
        log.info("RECORDING %s (heat %.1f)", ch, radar[ch].heat if ch in radar else 0)

    def stop_rec(ch, why):
        rec_stops.pop(ch).set()
        recorders.pop(ch)
        rec_started.pop(ch, None)
        log.info("stopped recording %s (%s)", ch, why)

    from . import control
    base_game, base_games = cfg.get("game", ""), list(d.get("games", []))
    paused, ctl_seen, status_at = None, None, 0.0
    checked_pins: set = set()          # favourites already checked for being live
    try:
        while True:
            now = time.time()
            # 0. review page switch: Start/Stop clipping and the topic being clipped
            ctl = control.read(cfg["output_dir"])
            if ctl["changed"] != ctl_seen:
                ctl_seen = ctl["changed"]
                old_game = cfg.get("game")
                game = control.apply_topic(cfg, base_game, base_games)
                if game != old_game:
                    log.info("topic is now %r (from the review page)", game)
                    next_discover = now          # look for streamers in the new game right away
                # watch list edited on the review page (None = keep config.toml's channels)
                if ctl["channels"] is not None and sorted(ctl["channels"]) != sorted(pinned):
                    added = sorted(set(ctl["channels"]) - set(pinned))
                    removed_ch = sorted(set(pinned) - set(ctl["channels"]))
                    pinned[:] = ctl["channels"]
                    log.info("watch list from the review page: +%s -%s", added or "", removed_ch or "")
                    for ch in removed_ch:
                        if ch in recorders:
                            stop_rec(ch, "removed from the watch list")
                    next_discover = next_choose = now
                # auto-pick the best live streams (needs Twitch keys)
                want_auto = ctl["auto"] or d["enabled"]
                if want_auto and api is None:
                    try:
                        from .discover import from_config, pick_channels
                        api = from_config(cfg)
                        log.info("auto-pick ON: scanning everyone live in %s", cfg.get("game") or d.get("games"))
                        next_discover = now
                    except ValueError as ex:
                        log.warning("auto-pick needs Twitch keys: %s", ex)
                elif not want_auto and api is not None:
                    api = None
                    log.info("auto-pick OFF: only the watch list")
                    next_discover = now
                slots = d["max_channels"] if api else max(d["max_channels"], len(pinned))
                if ctl["paused"] != paused:
                    paused = ctl["paused"]
                    bstate["paused"] = bool(paused)
                    log.info("clipping %s (review page)", "STOPPED: not recording, not clipping" if paused else "ON")
                    if paused:
                        for ch in list(recorders):
                            stop_rec(ch, "clipping stopped from the review page")
                    next_choose = now                # resume: give out recording slots right away
            if now - status_at >= 2:
                status_at = now
                control.write_status(cfg["output_dir"], paused=bool(paused), game=cfg.get("game", ""),
                                     recording=sorted(recorders), live=sorted(c for c, r in recorders.items() if r.live),
                                     watching=len(radar), watch_list=sorted(pinned), auto=api is not None,
                                     heat={c: round(cc.heat, 2) for c, cc in radar.items()},
                                     viewers={c: v for c, v in viewers.items() if c in radar})
            # 1. refresh the radar list
            if now >= next_discover:
                if api:
                    try:
                        wanted, live = pick_channels(cfg, api)
                        try:      # with keys: the biggest live English streams on all of Twitch, any game
                            top = api.get("streams", [("first", "100"), ("type", "live"), ("language", "en")]).get("data", [])
                            big_live.clear()
                            big_live.update(x["user_login"].lower() for x in top
                                            if x.get("viewer_count", 0) >= d.get("top_live_min_viewers", 15000))
                            viewers.update({x["user_login"].lower(): x.get("viewer_count", 0) for x in top})
                        except Exception as ex:
                            log.warning("top live streams lookup failed: %s", ex)
                        viewers.update({s.login: s.viewers for s in live})
                        log.info("discover: %d live in %s above %s viewers; radar on %d chats",
                                 len(live), "/".join(d["games"]), d["min_viewers"], len(wanted))
                    except Exception as e:
                        log.warning("discover failed (%s); keeping current channels", e)
                        wanted = list(radar)
                else:
                    wanted = list(pinned)
                wanted = wanted + [w for w in watch_list(cfg) if w not in wanted]   # big streamers: always on the radar
                wanted = wanted + sorted((famous_live | big_live) - set(wanted))       # famous ones, only while live
                with radar_lock:
                    for ch in wanted:
                        missing_since.pop(ch, None)
                        if ch not in radar:
                            radar[ch] = ChannelChat(make_scorer(cfg))
                    for ch in list(radar):
                        if ch not in wanted and now - missing_since.setdefault(ch, now) >= d["drop_after_minutes"] * 60:
                            radar.pop(ch)
                            missing_since.pop(ch, None)
                            if ch in recorders:
                                stop_rec(ch, "left the top list")
                chat.set_channels(radar)
                next_discover = now + (d["refresh_minutes"] * 60 if api else 120)   # pick up streamers going live

            # 2. tick every chat: hype moments + heat
            for ch, cc in list(radar.items()):
                moment = cc.tick(now)
                st = cc.scorer.last_stats
                if ch in recorders and recorders[ch].live:
                    f = score_logs.get(ch)
                    if f is None:
                        (Path(cfg["output_dir"]) / ch).mkdir(parents=True, exist_ok=True)
                        f = score_logs[ch] = open(Path(cfg["output_dir"]) / ch / "score_log.csv", "a", encoding="utf-8")
                    f.write(f"{now:.0f},{st['rate']},{st['uniq']},{st['cue']},{st['score']},{st['clip_votes']},"
                            f"{cc.influx},{cc.heat:.2f}\n")
                if moment and paused:
                    continue
                if moment:
                    if ch in recorders and recorders[ch].live:
                        log.info("[%s] HYPE score=%.1f (%s) rate=%s/s chatters=%s", ch, moment.score,
                                 moment.reason, moment.stats["rate"], moment.stats["uniq"])
                        worker.jobs.put((ch, recorders[ch], moment, cc.scorer))
                    else:
                        log.info("[%s] hype on a stream we weren't recording (score %.1f); moving it up",
                                 ch, moment.score)
                        cc.heat = max(cc.heat, 10.0)

            # 2b. loud moments: clip them if chat reacted too, or if they're extreme on their own
            while not audio_hits.empty():
                pending_audio.append(audio_hits.get())
            for hit in list(pending_audio):
                ch, ts, z, jump = hit
                cc = radar.get(ch)
                if cc is None or ch not in recorders:
                    pending_audio.remove(hit)
                    continue
                chat_score = cc.scorer.max_score(ts - 5, ts + au["wait_seconds"])
                confirmed = chat_score >= au["chat_min"]
                alone = au.get("alone_z", 0) and z >= au["alone_z"]
                if confirmed or alone or now >= ts + au["wait_seconds"]:
                    pending_audio.remove(hit)
                    if not (confirmed or alone):
                        log.info("[%s] loud moment (+%.0f dB) but chat didn't react, skipped", ch, jump)
                        continue
                    msgs = [f"{m.user}: {m.text}" for m in list(cc.scorer.msgs) if ts - 5 <= m.ts <= ts + 25][-20:]
                    reason = f"loud streamer (+{jump:.0f} dB)" + (" + chat" if confirmed else "")
                    m = Moment(peak_time=ts + cfg["edit"]["reaction_delay"], score=round(max(z, chat_score), 1),
                               reason=reason, stats={"audio_z": z, "audio_jump_db": jump, "chat_score": chat_score},
                               sample_messages=msgs, onset=ts)
                    log.info("[%s] %s (z=%.1f, chat %.1f)", ch, reason, z, chat_score)
                    worker.jobs.put((ch, recorders[ch], m, cc.scorer))

            # 3. every 30 s: give recording slots to the hottest chats
            if now >= next_choose and not paused:
                heat = {c: cc.heat for c, cc in radar.items()}
                # with auto-pick, favourites only hold a slot while they're actually live (or still being checked)
                keep_pins = [p for p in pinned if p in radar and (api is None or p in viewers
                             or (p in recorders and (recorders[p].live or now - rec_started.get(p, now) < 120))
                             or p not in checked_pins)]
                checked_pins.update(p for p in pinned if p in recorders and now - rec_started.get(p, now) >= 120)
                # watch-list streamers only compete for a slot when their chat is clearly hot (or already recording)
                chosen = select_recordings(heat, set(recorders), rec_started, keep_pins,
                                           set(watch_list(cfg)) | famous_live | big_live,
                                           api is not None, slots, now, d,
                                           big_live=famous_live | big_live, viewers=viewers,
                                           watchlist=set(watch_list(cfg)))
                for ch in list(recorders):
                    if ch not in chosen:
                        stop_rec(ch, f"cooler than others, heat {heat.get(ch, 0):.1f}")
                for ch in chosen:
                    if ch not in recorders:
                        start_rec(ch)
                next_choose = now + 30
            if now >= next_status:
                hot = sorted(radar.items(), key=lambda kv: -kv[1].heat)[:8]
                log.info("radar: %s", "  ".join(
                    f"{'*' if c in recorders else ''}{c} {cc.heat:+.1f} ({cc.influx} new/min)" for c, cc in hot))
                for f in score_logs.values():
                    f.flush()
                sweep_buffers(Path(cfg["buffer_dir"]), set(recorders), buf_age, now)
                next_status = now + 60
            time.sleep(max(0.0, 1 - (time.time() - now)))
    except KeyboardInterrupt:
        log.info("stopping...")
        stop.set()
        for ev in rec_stops.values():
            ev.set()
        time.sleep(2)


def run_discover(cfg: dict):
    from .discover import from_config, pick_channels
    d = cfg["discover"]
    picked, live = pick_channels(cfg, from_config(cfg))
    print(f"Live now in {' / '.join(d['games'])} with at least {d['min_viewers']:,} viewers: {len(live)}\n")
    for i, s in enumerate(live[:50], 1):
        mark = "  <- on radar" if s.login in picked else ""
        print(f"{i:>3}. {s.name:<22} {s.viewers:>8,} viewers  [{s.language}]  {s.title[:60]}{mark}")
    print(f"\nChat radar would read {len(picked)} chats and record the {d['max_channels']} with the biggest surge.")


# ---------------------------------------------------------------------------- VOD mode
def _save_chat(messages, path: Path):
    """Pass chat through while saving it, so the VOD can be re-scored without downloading again."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    with tmp.open("w", encoding="utf-8") as f:
        for m in messages:
            f.write(json.dumps({"time_in_seconds": m.get("time_in_seconds"), "author": {"name": (m.get("author") or {}).get("name", "?")},
                                "message": m.get("message") or ""}, ensure_ascii=False) + "\n")
            yield m
    tmp.replace(path)


def _with_action(cfg: dict, url: str, moments: list, top: int, out_root: Path, cache: Path) -> list:
    """Add moments found by game action (banners + streamer reaction + loud game audio) to the chat ones,
    and rank all of them together. Code only."""
    from . import action
    from .scoring import Moment
    a = cfg.get("action") or {}
    out_root.mkdir(parents=True, exist_ok=True)
    chat_top = sorted(moments, key=lambda m: m.score, reverse=True)[:a.get("check_chat", 8)]
    found = action.find(cfg, url, out_root, [(m.peak_time, m.score) for m in chat_top], cfg.get("game", ""))
    lines = []
    try:
        for l in cache.open(encoding="utf-8"):
            m = json.loads(l)
            if m.get("time_in_seconds") is not None:
                lines.append((m["time_in_seconds"], f"{(m.get('author') or {}).get('name', '?')}: {m.get('message') or ''}"))
    except (OSError, ValueError):
        pass
    ranked = []
    for f in found:
        if f.score < a.get("min_score", 8):
            continue
        near = next((m for m in chat_top if abs(m.peak_time - f.t) <= 25), None)
        if near is not None:
            mo = near
            mo.stats = {**(mo.stats or {}), "game_action": f.score, "action_why": f.why}
            mo.reason = f"{mo.reason}; game: {', '.join(f.why)}"[:120]
        else:
            msgs = [x for t, x in lines if f.t - 10 <= t <= f.t + 15][-25:]
            mo = Moment(peak_time=f.t + 3, score=round(f.chat, 1), reason="game action: " + ", ".join(f.why),
                        stats={"game_action": f.score, "action_why": f.why}, sample_messages=msgs, onset=f.t - 8)
        ranked.append((f.score, mo))
    for m in chat_top:      # chat moments the action scan didn't confirm (e.g. menus) rank below
        if all(m is not mo for _, mo in ranked):
            ranked.append((min(m.score, 8) * 0.5, m))
    ranked.sort(key=lambda x: -x[0])
    pick = []
    for _, mo in ranked:
        if all(abs(mo.peak_time - p.peak_time) > 30 for p in pick):
            pick.append(mo)
    log.info("action scan: %d found by game action, %d chat-only; keeping %d",
             sum(1 for _, m in ranked if (m.stats or {}).get("game_action")), len(chat_top), min(top, len(pick)))
    return pick[:top]


def run_vod(cfg: dict, url: str, top: int, download: bool, video: str | None):
    from . import control
    control.apply_topic(cfg, cfg.get("game", ""), list(cfg["discover"].get("games", [])))
    scorer = make_scorer(cfg)
    vod_id = url.rstrip("/").split("/")[-1].split("?")[0]
    cache = Path(cfg["output_dir"]) / f"vod-{vod_id}" / "chat.jsonl"
    if cache.exists():   # re-scoring a VOD doesn't need to download 8 hours of chat again
        log.info("using saved chat replay %s", cache)
        chat_iter = (json.loads(l) for l in cache.open(encoding="utf-8"))
    elif "twitch.tv" in url or url.isdigit():
        from .vodchat import iter_chat
        chat_iter = _save_chat(iter_chat(url), cache)
    else:   # YouTube etc.
        from chat_downloader import ChatDownloader
        chat_iter = ChatDownloader().get_chat(url)
    moments, warm, t, n = [], [], 0.0, 0
    log.info("downloading chat replay (can take a few minutes for long streams)...")
    for m in chat_iter:
        ts = m.get("time_in_seconds")
        if ts is None or ts < 0:
            continue
        while t < ts:
            mo = scorer.tick(t)
            if mo:
                moments.append(mo)
            if scorer.warm and scorer.warm[-1] == t:
                warm.append(t)
            t += 1
        scorer.add(ts, (m.get("author") or {}).get("name", "?"), m.get("message") or "")
        n += 1
    for _ in range(60):
        mo = scorer.tick(t)
        if mo:
            moments.append(mo)
        t += 1
    log.info("read %d chat messages, found %d hype moments", n, len(moments))
    best = sorted(moments, key=lambda m: m.score, reverse=True)[:top]
    if (cfg.get("action") or {}).get("enabled", True) and ("twitch.tv" in url or url.isdigit()) and not video:
        best = _with_action(cfg, url, moments, top, Path(cfg["output_dir"]) / f"vod-{vod_id}", cache)
    vod_id = url.rstrip("/").split("/")[-1]
    streamer = None
    try:
        import subprocess
        streamer = subprocess.run(["yt-dlp", "-q", "--skip-download", "--print", "uploader_id", url],
                                  capture_output=True, text=True, timeout=60).stdout.strip().lower() or None
    except Exception:
        pass
    out_root = Path(cfg["output_dir"]) / f"vod-{vod_id}"
    out_root.mkdir(parents=True, exist_ok=True)
    c = cfg["clip"]
    rows = []
    for i, m in enumerate(sorted(best, key=lambda m: m.peak_time), 1):
        hms = time.strftime("%H:%M:%S", time.gmtime(m.peak_time))
        rows.append({"rank_time": hms, "seconds": m.peak_time, "score": m.score, "reason": m.reason, "game_action": (m.stats or {}).get("game_action"),
                     "link": f"{url}?t={int(max(0, clip_range(c, m, warm)[0]))}s", "stats": m.stats,
                     "chat": m.sample_messages[-8:]})
        print(f"{i:>2}. {hms}  score {m.score:>5.1f}  {m.reason:<28} {rows[-1]['link']}")
    (out_root / "moments.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    if not (download or video):
        log.info("saved %s. Add --download to cut these clips.", out_root / "moments.json")
        return
    pad = c.get("source_padding", 20)
    for m in best:
        start, end = clip_range(c, m, warm)
        start = max(0.0, start)
        folder = out_root / time.strftime("%H-%M-%S", time.gmtime(m.peak_time))
        if (folder / "meta.json").exists() or (out_root / "_rejected" / folder.name / "meta.json").exists():
            log.info("already cut %s, skipping", folder.name)
            continue
        try:
            src0 = max(0.0, start - pad)
            folder.mkdir(parents=True, exist_ok=True)
            raw = folder / "source.mp4"
            if video:
                import subprocess
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{src0:.2f}", "-i", str(video),
                                "-t", f"{end + pad - src0:.2f}", "-c", "copy", str(raw)], check=True)
            else:
                import subprocess
                subprocess.run(["yt-dlp", "-q", "-f", "best[height<=1080]", "--download-sections",
                                f"*{src0:.0f}-{end + pad:.0f}", "--force-keyframes-at-cuts", "-o", str(raw), url],
                               check=True)
            horizontal = cut_from_file(raw, start - src0, end - src0, folder)
            finish_clip(cfg, f"vod-{vod_id}", horizontal, m, out_root, m.peak_time - start, credit_name=streamer,
                        source={"file": "source.mp4", "start": start - src0, "end": end - src0})
            if not c.get("keep_source", True):
                raw.unlink(missing_ok=True)
        except Exception:
            log.exception("failed to make clip at %s", m.peak_time)


def load_env(path: Path) -> list[str]:
    """Read KEY=value lines from clipper/.env into the environment (keys already set win).
    Returns the names that were set; values are never logged."""
    import os
    names = []
    if not path.exists():
        return names
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and v and not os.environ.get(k):
            os.environ[k] = v
            names.append(k)
    return names


def main(argv=None):
    load_env(Path(__file__).resolve().parent.parent / ".env")
    ap = argparse.ArgumentParser(prog="afkclipper", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config.toml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="watch live channels and clip hype moments")
    sub.add_parser("discover", help="list who is live in the game right now, biggest first")
    rv = sub.add_parser("review", help="open the clip review page in your browser")
    rv.add_argument("--port", type=int, default=8765)
    rv.add_argument("--no-browser", action="store_true")
    v = sub.add_parser("vod", help="find hype moments in a past Twitch broadcast")
    v.add_argument("url")
    v.add_argument("--top", type=int, default=10)
    v.add_argument("--download", action="store_true", help="download and cut the clips with yt-dlp")
    v.add_argument("--video", help="use an already-downloaded copy of the VOD instead")
    v.add_argument("--min-viral", type=int, help="only keep clips with at least this viral score")
    ds = sub.add_parser("dossier", help="prepare the AI editor's dossier for one clip (clips/<id>)")
    ds.add_argument("clip_id")
    ae = sub.add_parser("apply-edit", help="apply an AI edit decision JSON file to one clip")
    ae.add_argument("clip_id"); ae.add_argument("decision_json")
    ai = sub.add_parser("ai-edit", help="run the AI editor (Claude on your plan) over new candidates")
    ai.add_argument("--max", type=int, default=12, help="most candidates to look at in this run")
    ai.add_argument("--only", nargs="*", help="judge only these clip ids (clips/<id>), e.g. for a test")
    ai.add_argument("--skip-cull", action="store_true", help="send them straight to the edit pass")
    ck = sub.add_parser("ai-check", help="run the AI self-check on finished AI picks (clips/<id> ...)")
    ck.add_argument("ids", nargs="+")
    args = ap.parse_args(argv)

    cfg = load_config(Path(args.config))
    Path(cfg["output_dir"]).mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S",
                        handlers=[logging.StreamHandler(),
                                  logging.FileHandler(Path(cfg["output_dir"]) / "afkclipper.log", encoding="utf-8")])
    if args.cmd == "run":
        run_live(cfg)
    elif args.cmd == "discover":
        run_discover(cfg)
    elif args.cmd == "ai-check":
        from . import aieditor
        root = Path(cfg["output_dir"]).resolve()
        usage = {"in": 0, "out": 0}
        print(json.dumps({**aieditor.self_check(cfg, root, [root / i for i in args.ids], usage), "usage": usage}))
    elif args.cmd in ("dossier", "apply-edit", "ai-edit"):
        from . import aieditor
        root = Path(cfg["output_dir"]).resolve()
        if args.cmd == "dossier":
            print(aieditor.build_dossier(cfg, root / args.clip_id))
        elif args.cmd == "apply-edit":
            dec = json.loads(Path(args.decision_json).read_text())
            print(aieditor.apply_decision(cfg, root, root / args.clip_id, dec))
        else:
            print(json.dumps(aieditor.run(cfg, max_clips=args.max, only=args.only, skip_cull=args.skip_cull)))
    elif args.cmd == "review":
        from .review import serve
        try:
            serve(cfg["output_dir"], args.port, not args.no_browser, cfg)
        except ValueError as e:
            sys.exit(str(e))
    else:
        if args.min_viral is not None:
            cfg.setdefault("quality", {})["min_viral"] = args.min_viral
        run_vod(cfg, args.url, args.top, args.download, args.video)


if __name__ == "__main__":
    main()
