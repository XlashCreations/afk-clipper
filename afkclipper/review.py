"""Clip review page: python -m afkclipper review   ->  open http://localhost:8765

Shows every clip the clipper made, newest first. Play it, read the title and caption
Claude wrote, copy them, and mark each clip Keep / Reject / Posted. Status is saved in
the clip's meta.json, so nothing is moved or deleted.
"""
from __future__ import annotations

from . import control
import base64
import hmac
import os
import time
import json
import mimetypes
import re
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

STATUSES = ("new", "kept", "rejected", "posted")


SKIP_SUFFIXES = ("-before", "-update1", "-backup", "-old", "-archive")


def skipped(rel_parts) -> bool:
    """Backup / comparison folders never show on the page: names starting with "_" (except the AI's
    _rejected folder) or ending in -before, -update1, -backup, -old, -archive."""
    return any((p.startswith("_") and p != "_rejected") or p.endswith(SKIP_SUFFIXES) for p in rel_parts[:-1])


_UNSAFE = re.compile(r'[\\/:*?"<>|#%{}$`=@^~\[\]]')
_KEEP_CAPS = {"W", "L", "GG", "GTA", "FNCS", "OG", "NA", "EU", "1V1", "1V2", "1V3", "1V4", "MVP", "TTS", "IRL", "RP"}
_SMALL = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "of", "on", "or", "the", "to", "vs"}


def _title_case(text: str) -> str:
    words = text.split()
    out = []
    for i, w in enumerate(words):
        lw = w.lower()
        out.append(lw if i and lw in _SMALL else (w if w.upper() in _KEEP_CAPS else lw[:1].upper() + lw[1:]))
    return " ".join(out)


def yt_title(title: str, streamer: str = "", game: str = "") -> str:
    """Video title for YouTube, also used as the download file name (YouTube suggests the file name as the
    title): "Clix Had Chat Crying - Fortnite Clip". No emoji or file-unsafe characters, about 90 characters max."""
    def clean(t):
        t = "".join(ch if ch.isascii() and (ch.isalnum() or ch in " '!,.&-()+_") else " " for ch in (t or ""))
        return " ".join(_UNSAFE.sub(" ", t).split()).strip(" -.,")
    t = clean(title)
    if t.isupper() or t.islower():
        t = _title_case(t)
    who, g = clean(streamer), clean(game)
    if who.lower().startswith("vod-"):
        who = ""
    tail = " ".join(x for x in (g, "Clip") if x)
    if who and who.lower() not in t.lower():
        t = f"{t} - {who.capitalize() if who.islower() else who}" if t else (who.capitalize() if who.islower() else who)
    if not t:
        t = "Stream Highlight"
    name = f"{t} - {tail}"
    if len(name) > 90:   # cut the title part at a word boundary
        room = 90 - len(tail) - 3
        t = t[:room].rsplit(" ", 1)[0].rstrip(" -,.") if " " in t[:room] else t[:room]
        name = f"{t} - {tail}"
    return name


def _streamer(meta: dict, rel: str) -> str:
    credit = meta.get("credit") or ""
    if "twitch.tv/" in credit:
        return credit.rsplit("/", 1)[-1]
    ch = meta.get("channel") or rel.split("/")[0]
    return "" if ch.startswith("vod-") else ch


def find_clips(root: Path, cfg: dict | None = None) -> list[dict]:
    clips = []
    for meta_path in root.glob("**/meta.json"):
        folder = meta_path.parent
        if skipped(folder.relative_to(root).parts + ("x",)):
            continue
        if not (folder / "vertical.mp4").exists() and not (folder / "horizontal.mp4").exists():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rel = folder.relative_to(root).as_posix()
        ai = meta.get("ai") or {}
        status = meta.get("review") or ("rejected" if "/_rejected/" in f"/{rel}/" else "new")
        post = (folder / "post.txt").read_text(encoding="utf-8") if (folder / "post.txt").exists() else ""
        clips.append({
            "id": rel, "channel": meta.get("channel", rel.split("/")[0]),
            "when": meta.get("peak_local") or folder.name, "mtime": meta_path.stat().st_mtime,
            "score": meta.get("score"), "reason": meta.get("reason", ""), "hook": meta.get("hook", ""),
            "viral": meta.get("viral"), "viral_reasons": meta.get("viral_reasons") or [],
            "ai_score": ai.get("score"), "why": ai.get("why", "") or meta.get("weak", ""),
            "ai_status": meta.get("ai_status"), "ai_scores": meta.get("ai_scores") or {},
            "ai_why": meta.get("ai_why", ""), "ai_hashtags": ai.get("hashtags") or [],
            "viewer_why": ai.get("viewer_why", ""), "ai_check": meta.get("ai_check", ""),
            "sensitive": meta.get("sensitive", ""),
            "inapp_line": _inapp_line(meta),
            "low_score": meta.get("low_score", ""),
            "qc": _qc_note(folder),
            "ai_check_info": ai.get("check") or {}, "ai_feedback": (meta.get("ai_feedback") or {}).get("tags") or [],
            "title": ai.get("title", ""), "caption": ai.get("caption", ""), "post": post.strip(),
            "chat": (meta.get("chat") or [])[-8:], "status": status,
            "video": "vertical.mp4" if (folder / "vertical.mp4").exists() else "horizontal.mp4",
            "v": int(max((folder / f).stat().st_mtime for f in ("vertical.mp4", "horizontal.mp4")
                         if (folder / f).exists())),
            "length": meta.get("length"), "dead_air_cut": meta.get("dead_air_cut"),
            "source": meta.get("source") if meta.get("source") and (folder / meta["source"]).exists() else None,
            "source_start": meta.get("source_start"), "source_end": meta.get("source_end"),
            "trim": meta.get("trim"), "trim_error": meta.get("trim_error"),
            "hook_options": meta.get("hook_options") or [], "description": meta.get("description", ""),
            "style": meta.get("style") or {}, "layout": (meta.get("framing") or {}).get("layout") or "blur",
            "has_cam": bool((meta.get("framing") or {}).get("head")),
            "no_music_file": (folder / "vertical_nomusic.mp4").exists(),
            "_chat_all": meta.get("chat") or [],
            "_streamer": _streamer(meta, rel), "_game": meta.get("game", ""),
            "reject_reason": meta.get("reject_reason", ""), "past_stream": rel.startswith("vod-"),
        })
    clips.sort(key=lambda c: -c["mtime"])
    # YouTube-ready title / download file name, unique across the page (oldest clip keeps the plain name)
    game = control.read(root)["topic"]
    tracks = list_tracks(cfg)
    seen: dict[str, int] = {}
    for c in reversed(clips):
        base = yt_title(c["title"] or split_hook(c["hook"]), c.get("_streamer", ""), game or c.get("_game", ""))
        n = seen.get(base.lower(), 0) + 1
        seen[base.lower()] = n
        c["yt_title"] = base if n == 1 else f"{base} ({n})"
        c["download_name"] = c["yt_title"] + ".mp4"
        who = c.get("_streamer") or ""
        c["music_suggest"] = suggest_track(c.pop("_chat_all", []), c.get("reason", ""), tracks)
        c["kit"] = posting_kit_ai(c) or posting_kit(c["yt_title"], who, game or c.get("_game", ""), c.get("description", ""))
    for c in clips:
        c.pop("_streamer", None); c.pop("_game", None)
    return clips


def posting_kit_ai(c: dict) -> dict | None:
    """The AI editor's own title / description / hashtags, when it picked this clip."""
    if c.get("ai_status") != "kept" or not c.get("title"):
        return None
    who = c.get("_streamer") or ""
    return {"title": c["title"], "description": c.get("caption") or c.get("description", ""),
            "hashtags": c.get("ai_hashtags") or [], "credit": f"Credit: twitch.tv/{who}" if who else ""}


def posting_kit(title: str, streamer: str, game: str, description: str = "") -> dict:
    """What to paste when posting: title, description, 3-5 hashtags and the streamer credit."""
    def tag(t):
        return "#" + re.sub(r"[^A-Za-z0-9]", "", t).lower()
    tags = [t for t in (tag(game) if game else "", tag(streamer) if streamer else "", "#twitchclips", "#gaming") if len(t) > 1]
    if game.lower().startswith("fortnite"):
        tags.append("#fortniteclips")
    credit = f"Credit: twitch.tv/{streamer}" if streamer else ""
    desc = description or (f"{streamer} on stream" + (f" playing {game}" if game else "") + "." if streamer else "")
    return {"title": title, "description": desc, "hashtags": tags[:5], "credit": credit}


def split_hook(hook: str) -> str:
    return "".join(ch for ch in (hook or "") if ch.isascii()).strip()


REJECT_REASONS = ("boring start", "too long", "no payoff", "bad crop", "bad hook", "bad captions")


def _inapp_line(meta: dict) -> str:
    """The in-app song to add when posting: the owner's pick on this page, else the AI editor's suggestion."""
    from .songs import line
    picked = (meta.get("style") or {}).get("inapp")
    return line(picked) if picked else str((meta.get("ai") or {}).get("inapp_song") or "")


def _qc_note(folder: Path) -> str:
    """The render quality check's remaining issues for this clip ('' when fine)."""
    try:
        q = json.loads((folder / "qc.json").read_text())
    except (OSError, ValueError):
        return ""
    note = "; ".join(q.get("issues") or [])
    return (("Fixed: " + q["fixed"] + ". ") if q.get("fixed") else "") + (("Check: " + note) if note else "")


def set_status(root: Path, clip_id: str, status: str, reason: str | None = None) -> bool:
    if status not in STATUSES or (reason and reason not in REJECT_REASONS):
        return False
    folder = (root / clip_id).resolve()
    if root.resolve() not in folder.parents:
        return False
    meta_path = folder / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["review"] = status
    if reason:
        meta["reject_reason"] = reason          # saved for tuning the clipper later
    elif status != "rejected":
        meta.pop("reject_reason", None)
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    return True


PAGE = r"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Clip Review</title>
<style>
:root{--bg:#0f0f12;--card:#1a1a20;--line:#2a2a33;--text:#ececf1;--dim:#9a9aa8;--keep:#22c55e;--rej:#ef4444;--post:#3b82f6;--accent:#facc15}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 -apple-system,system-ui,sans-serif}
header{position:sticky;top:0;z-index:2;background:var(--bg);border-bottom:1px solid var(--line);padding:14px 20px;display:flex;gap:16px;align-items:center;flex-wrap:wrap}
h1{font-size:18px;margin:0 12px 0 0}.tabs{display:flex;gap:6px;flex-wrap:wrap}
.tabs button{background:var(--card);color:var(--text);border:1px solid var(--line);border-radius:999px;padding:6px 14px;cursor:pointer;font:inherit}
.tabs button.on{background:var(--text);color:var(--bg)}.count{opacity:.6;margin-left:4px}
select{background:var(--card);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:6px 8px;font:inherit}
.hint{color:var(--dim);font-size:13px;margin-left:auto}
.ctl{display:flex;gap:6px;align-items:center;flex-wrap:wrap}.ctl label{color:var(--dim);font-size:13px}
.ctl button{border:0;border-radius:8px;padding:7px 12px;font:600 13px system-ui;cursor:pointer;color:#fff;background:#33333d}
.ctl .go2{background:var(--keep);color:#06180e}.ctl .stop{background:var(--rej)}.ctl .save{background:var(--accent);color:#111}
.ctl button:disabled{opacity:.35;cursor:default}
#topic{width:150px;background:var(--card);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:6px 8px;font:inherit}
.state{font:700 13px system-ui;padding:5px 10px;border-radius:999px;border:1px solid var(--line)}
.state.on{color:var(--keep);border-color:var(--keep)}.state.off{color:var(--rej);border-color:var(--rej)}
main{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:18px;padding:20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;overflow:hidden;display:flex;flex-direction:column}
.card.sel{outline:2px solid var(--accent)}
video{width:100%;aspect-ratio:9/16;background:#000;display:block;max-height:560px}
.vbox{position:relative;width:100%;aspect-ratio:9/16;max-height:560px;background:#000;cursor:pointer;overflow:hidden}
.vbox img.thumb{width:100%;height:100%;object-fit:contain;display:block}
.vbox .playbig{position:absolute;inset:0;margin:auto;width:64px;height:64px;border-radius:50%;background:rgba(0,0,0,.55);
  color:#fff;font-size:26px;display:flex;align-items:center;justify-content:center;pointer-events:none}
.vbox video{position:absolute;inset:0;height:100%;max-height:none}
.vbox .vmsg{position:absolute;left:8px;right:8px;bottom:8px;color:#fff;background:rgba(200,40,40,.85);border-radius:8px;
  padding:6px 8px;font-size:13px;display:none}
.vbox.err .vmsg{display:block}.vbox.nothumb img.thumb{visibility:hidden}
.vbox.nothumb::before{content:"(no preview picture: click to play)";position:absolute;inset:0;display:flex;align-items:center;
  justify-content:center;color:var(--dim);font-size:13px;padding:20px;text-align:center}
.body{padding:12px 14px;display:flex;flex-direction:column;gap:8px}
.meta{display:flex;justify-content:space-between;color:var(--dim);font-size:13px;gap:8px}
.title{font-weight:600}.cap{color:var(--dim);font-size:14px;white-space:pre-wrap}
.badge{font-size:12px;padding:2px 8px;border-radius:999px;border:1px solid var(--line)}
.badge.kept{color:var(--keep);border-color:var(--keep)}.badge.rejected{color:var(--rej);border-color:var(--rej)}.badge.posted{color:var(--post);border-color:var(--post)}
details{font-size:13px;color:var(--dim)}details div{font-family:ui-monospace,monospace;font-size:12px;margin-top:4px}
.btns{display:grid;grid-template-columns:repeat(4,1fr);gap:6px}
.btns button{border:0;border-radius:8px;padding:9px 4px;font:600 13px system-ui;cursor:pointer;color:#fff;background:#33333d}
.viral{font:700 13px system-ui;border-radius:8px;padding:6px 8px;border:1px solid var(--line)}
.viral small{display:block;font-weight:400;color:var(--dim);margin-top:2px;line-height:1.3}
.viral.hi{color:var(--keep);border-color:var(--keep)}.viral.mid{color:var(--accent);border-color:var(--accent)}.viral.lo{color:var(--rej);border-color:var(--rej)}
.why-rej{display:flex;flex-wrap:wrap;gap:4px;margin-top:6px}
.rr{border:1px solid var(--line);background:transparent;color:var(--dim);border-radius:999px;padding:3px 8px;font:12px system-ui;cursor:pointer}
.rr:hover{color:var(--rej);border-color:var(--rej)}.rr.on{color:var(--rej);border-color:var(--rej);cursor:default}
.kit{margin-top:6px;font-size:13px}.kit div{margin:3px 0;color:var(--text)}.kit b{color:var(--dim);font-weight:600;margin-right:4px}
.kit button{margin-top:4px;border:0;border-radius:8px;padding:6px 10px;background:#33333d;color:#fff;font:600 12px system-ui;cursor:pointer}
.past{display:inline-block;margin-top:6px;font-size:12px;color:var(--post);border:1px solid var(--post);border-radius:999px;padding:1px 8px}
.sbtn{border:1px solid var(--line);background:var(--card);color:var(--text);border-radius:8px;padding:6px 12px;font:600 13px system-ui;cursor:pointer}
.banner{margin:12px 20px 0;padding:12px 14px;border:1px solid var(--accent);border-radius:12px;background:#2a2410;font-size:14px}
.banner a{color:var(--accent)}.banner code{background:#0003;padding:1px 4px;border-radius:4px}
.krow{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px;align-items:center}
.krow input{flex:1;min-width:140px;background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:7px 9px;font:inherit}
.krow button,.list button{border:0;border-radius:8px;padding:7px 12px;font:600 13px system-ui;cursor:pointer;background:var(--accent);color:#111}
.list button.rm{background:#33333d;color:#fff}
.panel{display:grid;grid-template-columns:1fr 1fr;gap:20px;margin:12px 20px 0;padding:14px;border:1px solid var(--line);border-radius:12px;background:var(--card)}
.panel h3{margin:10px 0 6px;font-size:14px;color:var(--dim)}.panel h3:first-child{margin-top:0}
.list{display:flex;flex-direction:column;gap:6px;font-size:14px}
.row{display:flex;align-items:center;gap:8px;justify-content:space-between;border:1px solid var(--line);border-radius:8px;padding:6px 8px}
.row small{color:var(--dim);display:block}.dot{width:8px;height:8px;border-radius:50%;background:#555;display:inline-block;margin-right:6px}
.dot.on{background:var(--rej)}.auto{display:flex;gap:6px;align-items:center;font-size:13px;margin-top:8px;color:var(--dim)}
@media (max-width:760px){.panel{grid-template-columns:1fr}}
.style{margin-top:6px;font-size:13px}.style summary{cursor:pointer;color:var(--dim)}
.srow{display:flex;align-items:center;gap:8px;margin-top:6px}.srow label{min-width:96px;color:var(--dim)}
.srow select{flex:1;min-width:0}.srow input[type=range]{flex:1}
.nudge button,.mini,.btns2 button{border:0;border-radius:6px;padding:4px 9px;background:#33333d;color:#fff;cursor:pointer;font:600 13px system-ui}
.btns2 .go{background:var(--accent);color:#111}.panv{color:var(--dim);margin-left:6px}
.style .note{display:block;color:var(--dim);margin-top:6px;line-height:1.35}
.dlbtn.alt{background:transparent;border:1px solid var(--line);color:var(--dim)}
.inapp{margin-top:6px;padding:6px 9px;border-radius:8px;background:rgba(120,90,255,.14);font-size:13px}
.qcnote{margin-top:6px;padding:6px 9px;border-radius:8px;background:rgba(230,160,0,.15);font-size:12px}
.nsfw{margin-top:6px;padding:7px 9px;border-radius:8px;background:#c0392b;color:#fff;font-weight:600;font-size:13px}
.vwhy{margin-top:6px;padding:7px 9px;border-radius:8px;background:rgba(80,200,120,.12);font-size:13px}
.fb{display:flex;flex-wrap:wrap;gap:4px;align-items:center;margin-top:6px;font-size:12px;color:var(--dim)}
.fb button{font-size:12px;padding:3px 8px;border-radius:12px;border:1px solid var(--line);background:none;color:inherit;cursor:pointer}
.fb button.on{background:#c0392b;border-color:#c0392b;color:#fff}.fb button.good.on{background:#2e8b57;border-color:#2e8b57}
.aibox{margin-top:6px;padding:7px 9px;border-radius:8px;border:1px solid var(--line);font-size:13px}
.aibox.kept{border-color:var(--keep)}.aibox small{display:block;color:var(--dim)}.aisw{font-size:13px;color:var(--dim)}
.dlbtn{display:block;text-align:center;margin-top:6px;border-radius:8px;padding:8px;font:600 13px system-ui;background:#33333d;color:#fff;text-decoration:none}
.dlbtn:hover{background:#44444f}
.btns .k{background:var(--keep)}.btns .r{background:var(--rej)}.btns .p{background:var(--post)}
.trim{border-top:1px solid var(--line);padding:12px 14px;display:flex;flex-direction:column;gap:8px;font-size:13px}
.trim video{aspect-ratio:16/9;max-height:none}
.trim .row{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.trim input{width:76px;background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:6px;padding:5px 6px;font:inherit}
.trim button,.trimbtn{border:0;border-radius:8px;padding:7px 10px;font:600 13px system-ui;cursor:pointer;color:#fff;background:#33333d}
.trim .go{background:var(--accent);color:#111}.trimbtn{width:100%}
.busy{color:var(--accent)}.err{color:var(--rej)}
.hk{display:block;width:100%;text-align:left;margin-top:6px;background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:7px 9px;font:600 13px system-ui;cursor:pointer}
.hk.cur{border-color:var(--accent)}.hk small{display:block;font-weight:400;color:var(--dim);margin-top:2px}
.row{display:flex;gap:6px;margin-top:6px}.hkin{flex:1;min-width:0;background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:7px 8px;font:inherit}
.hkgo{border:0;border-radius:8px;padding:7px 12px;font:600 13px system-ui;cursor:pointer;background:var(--accent);color:#111}
.empty{grid-column:1/-1;text-align:center;color:var(--dim);padding:60px 0}
.toast{position:fixed;bottom:20px;left:50%;transform:translateX(-50%);background:var(--text);color:var(--bg);padding:8px 16px;border-radius:999px;opacity:0;transition:.2s}
.toast.show{opacity:1}
@media (max-width:640px){header{padding:12px 16px}main{padding:16px}.hint{display:none}}
</style></head><body>
<header><h1>Clip Review</h1><div class="tabs" id="tabs"></div>
<select id="chan"><option value="">All streamers</option></select>
<select id="sort" onchange="best=this.value==='best';sel=0;render()"><option value="best">Best first</option><option value="new">Newest first</option></select>
<div class="ctl"><span id="health" class="state" title="when the clipper last wrote to its log">Clipper: …</span>
<span id="clipstate" class="state">Clipping: …</span>
<button id="startbtn" class="go2" onclick="setPaused(false)">Start clipping</button>
<button id="stopbtn" class="stop" onclick="setPaused(true)">Stop clipping</button></div>
<div class="ctl"><label for="topic">Topic being clipped</label>
<input id="topic" maxlength="60" placeholder="e.g. Fortnite" onkeydown="if(event.key==='Enter')saveTopic()">
<button class="save" onclick="saveTopic()">Save</button></div>
<span id="aistate" class="state" title="AI editor (Claude on your plan)">AI editor: …</span>
<label class="aisw"><input type="checkbox" id="aion" onchange="setAI(this.checked)"> AI on</label>
<select id="aimode" title="what the AI editor reviews" onchange="setAIMode(this.value)"><option value="everything">AI: review everything</option><option value="top">AI: only top candidates</option><option value="watchlive">AI: only while watch list is live</option></select>
<button class="sbtn" onclick="togglePanel()">Streamers</button>
<button class="sbtn" onclick="document.getElementById('musicfile').click()">Add music</button>
<input type="file" id="musicfile" accept=".mp3,.m4a,.wav,.aac,audio/*" multiple hidden onchange="uploadMusic(this.files)">
<span class="hint">Keys: K keep, R reject, P posted, C copy, J/L next/prev</span></header>
<div id="keysbanner" class="banner" hidden>
  <b>Auto-pick is off until Twitch keys are added.</b> Right now it only clips your pinned streamers.
  Get two free keys at <a href="https://dev.twitch.tv/console/apps" target="_blank" rel="noopener">dev.twitch.tv/console/apps</a>
  (log in → Register Your Application: any name, OAuth Redirect URL <code>http://localhost</code>, category Other, Confidential →
  Manage → copy the Client ID, click New Secret and copy it) and paste them here:
  <div class="krow"><input id="kid" placeholder="Client ID" autocomplete="off" spellcheck="false">
  <input id="ksec" type="password" placeholder="Client Secret" autocomplete="off">
  <button onclick="saveKeys()">Save &amp; test</button><span id="kmsg"></span></div>
</div>
<section id="panel" class="panel" hidden>
  <div class="pcol"><h3>Watching now</h3><div id="watchnow" class="list"></div>
    <label class="auto"><input type="checkbox" id="autobox" onchange="setAuto(this.checked)"> Auto-pick the best live streams in the topic</label>
    <h3>Find a streamer</h3>
    <div class="krow"><input id="q" placeholder="Twitch name, e.g. clix" onkeydown="if(event.key==='Enter')lookup()"><button onclick="lookup()">Search</button></div>
    <div id="found" class="list"></div>
    <h3>Pinned (always watched)</h3><div id="pins" class="list"></div>
    <h3>Watch list (big streamers: recorded only when their chat gets hot)</h3>
    <div class="krow"><input id="wq" placeholder="add a Twitch name" onkeydown="if(event.key==='Enter')addWatch()"><button onclick="addWatch()">Add</button></div>
    <div id="watchl" class="list"></div>
    <h3>Famous streamers (checked every few minutes; chat read while live, recorded only when hot)</h3>
    <div class="krow"><input id="fq" placeholder="add a Twitch name" onkeydown="if(event.key==='Enter')addFamous()"><button onclick="addFamous()">Add</button></div>
    <div id="famousl" class="list"></div></div>
  <div class="pcol"><h3>Live now in <span id="ltopic">the topic</span></h3><div id="livelist" class="list"><i>Open to load…</i></div></div>
</section>
<main id="grid"></main><div class="toast" id="toast"></div>
<script>
let clips=[],tab="new",chan="",sel=0,trimId=null,hookId=null,best=true;
if(location.hash){const h0=location.hash.slice(1);setTimeout(()=>{if(typeof T!=="undefined"&&T[h0]){tab=h0;render()}},0)}
const T={ai:"AI picked",new:"New",kept:"Kept",posted:"Posted",rejected:"Rejected"};
function inTab(c,s){return s==="ai"?(c.ai_status==="kept"&&c.ai_check!=="pending"&&c.status!=="rejected"&&!c.sensitive):c.status===s}
const FB=["Good","Too short","Too long","Boring moment","Bad hook","Bad zoom","Music off"];
async function feedback(id,tag){const c=clips.find(x=>x.id===id);if(!c)return;let t=c.ai_feedback.slice();
  if(t.includes(tag))t=t.filter(x=>x!==tag);else{t=tag==="Good"?["Good"]:t.filter(x=>x!=="Good").concat(tag)}
  const r=await fetch("api/feedback",{method:"POST",headers:{"Content-Type":"application/json","X-Review":"1"},body:JSON.stringify({id,tags:t})});
  if(r.ok){c.ai_feedback=t;toast(t.length?"Saved: "+t.join(", ")+" (the AI reads this next run)":"Feedback cleared");render()}else toast("Could not save")}
function toast(t){const e=document.getElementById("toast");e.textContent=t;e.classList.add("show");setTimeout(()=>e.classList.remove("show"),1200)}
function playCard(box){
  if(box.querySelector("video"))return;
  box.classList.remove("err");
  const v=document.createElement("video");v.controls=true;v.playsInline=true;v.preload="auto";v.src=box.dataset.src;
  v.onerror=()=>{box.classList.add("err");box.querySelector(".vmsg").textContent="Video couldn't load. Click to retry.";v.remove()};
  box.querySelector(".playbig").style.display="none";box.appendChild(v);v.play().catch(()=>{});
}
let lastList="",TRACKS=[],INAPP=[],styleOpen=null;
const ZOOMS=["auto",1,1.15,1.3,1.45,1.6];
function panText(x,y){return (x||y)?`moved ${x<0?"left":x>0?"right":""}${x&&y?", ":""}${y<0?"up":y>0?"down":""}`:"centred"}
async function loadTracks(){try{const j=await api("api/music");TRACKS=j.tracks;INAPP=j.inapp||[]}catch(e){}}
function copyText(t){navigator.clipboard.writeText(t).then(()=>toast("Copied"),()=>prompt("Copy this:",t))}
function nudge(b,dx,dy){const n=b.closest(".nudge");let x=Math.max(-1,Math.min(1,(+n.dataset.px)+dx)),y=Math.max(-1,Math.min(1,(+n.dataset.py)+dy));
  n.dataset.px=x;n.dataset.py=y;n.querySelector(".panv").textContent=panText(x,y)}
function previewTrack(b){const a=b.closest(".style").querySelector("audio");if(!a.src){toast("No music picked");return}
  if(a.paused){a.volume=0.6;a.play();b.innerHTML="&#9632;"}else{a.pause();a.currentTime=0;b.innerHTML="&#9654;"}}
function readStyle(card){const st={},el=card.querySelector(".style");
  el.querySelectorAll("[data-k]").forEach(x=>{const k=x.dataset.k,v=x.value;if(k==="game_zoom"||k==="cam_zoom"){if(v!=="auto")st[k]=+v}else if(k==="music_volume")st[k]=+v;else st[k]=v});
  const n=el.querySelector(".nudge");st.pan_x=+n.dataset.px;st.pan_y=+n.dataset.py;return st}
async function applyStyle(i){const c=visible()[i],card=document.querySelector(`.card[data-i="${i}"]`);
  try{await api("api/style",{id:c.id,style:readStyle(card)});toast("Re-rendering with your zoom / music…");c.trim="rendering";lastList="";load()}catch(e){toast("Failed: "+e.message)}}
async function resetStyle(i){const c=visible()[i];try{await api("api/style",{id:c.id,style:null});toast("Back to automatic, re-rendering…");lastList="";load()}catch(e){toast("Failed: "+e.message)}}
async function uploadMusic(files){for(const f of files){
    const r=await fetch("api/music-upload",{method:"POST",headers:{"X-Review":"1","X-Filename":encodeURIComponent(f.name)},body:f});
    const j=await r.json().catch(()=>({}));toast(r.ok?"Added "+j.name+" to your music":"Not added: "+(j.message||r.status))}
  document.getElementById("musicfile").value="";await loadTracks();lastList="";load()}
async function load(){const txt=await (await fetch("api/clips",{cache:"no-store"})).text();
  if(txt===lastList)return;lastList=txt;clips=JSON.parse(txt);render()}   // only rebuild when something changed
let ctl={paused:false,topic:""};
let st=null;
function showCtl(){const e=document.getElementById("clipstate");
  if(st===null){e.textContent="Clipper not responding";e.className="state off";e.title="The review page can't reach the clipper. Open the AFK Clipper app to start it."}
  else if(!st.running){e.textContent="Clipper not running";e.className="state off";e.title="Open the AFK Clipper app (or start.command) to start it."}
  else if(st.paused){e.textContent="Clipping: OFF";e.className="state off";e.title="Stopped from this page. Press Start clipping."}
  else{const n=(st.live||[]).length;e.textContent="Clipping: ON · "+n+" live";e.className="state on";
    e.title="Recording: "+((st.recording||[]).join(", ")||"none yet")}
  document.getElementById("startbtn").disabled=false;document.getElementById("stopbtn").disabled=false;const t=document.getElementById("topic");
  if(document.activeElement!==t)t.value=ctl.topic||""}
async function loadCtl(){try{const r=await fetch("api/status",{cache:"no-store"});if(!r.ok)throw new Error(r.status);
  const j=await r.json();st=j;ctl=j.switch||ctl}catch(e){st=null}showCtl()}
async function postCtl(body){const r=await fetch("api/control",{method:"POST",headers:{"Content-Type":"application/json","X-Review":"1"},body:JSON.stringify(body)});
  const j=await r.json();if(!r.ok)throw new Error(j.message||"failed");ctl=j;showCtl()}
async function setPaused(p){
  if(!p&&st&&st.running&&!st.paused){toast("Already clipping ("+((st.live||[]).length)+" live)");return}
  try{await postCtl({paused:p})}catch(e){toast("Couldn't reach the clipper: "+e.message+". Is AFK Clipper running?");loadCtl();return}
  toast(p?"Stopping…":"Starting…");
  for(let i=0;i<10;i++){await new Promise(r=>setTimeout(r,1000));await loadCtl();
    if(st&&st.running&&st.paused===p&&(p||(st.recording||[]).length||i>=5)){toast(p?"Clipping stopped":"Clipping started: "+((st.recording||[]).length)+" streams");return}}
  toast(st&&st.running?"The clipper didn't confirm yet; check the log":"Saved, but the clipper isn't running. Open the AFK Clipper app to start it.")}
async function saveTopic(){const v=document.getElementById("topic").value.trim();
  try{await postCtl({topic:v});document.getElementById("topic").blur();toast(v?"Topic: "+v:"Topic cleared (using config.toml)")}catch(e){toast("Failed: "+e.message)}}
loadCtl();setInterval(loadCtl,3000);
async function loadHealth(){const e=document.getElementById("health");try{const h=await (await fetch("api/health")).json();
  const ok=h.log_age!==null&&h.log_age<180;e.textContent=ok?"Clipper: running":"Clipper: quiet "+(h.log_age===null?"(no log yet)":Math.round(h.log_age/60)+" min");
  e.className="state "+(ok?"on":"off")}catch(x){e.textContent="Clipper: not responding";e.className="state off"}}
loadHealth();setInterval(loadHealth,15000);
async function api(path,body){const r=await fetch(path,body?{method:"POST",headers:{"Content-Type":"application/json","X-Review":"1"},body:JSON.stringify(body)}:{cache:"no-store"});
  const j=await r.json().catch(()=>({}));if(!r.ok)throw new Error(j.message||("error "+r.status));return j}
function row(html,btn){return `<div class="row"><div>${html}</div>${btn||""}</div>`}
let panelOpen=false;
function togglePanel(){panelOpen=!panelOpen;document.getElementById("panel").hidden=!panelOpen;if(panelOpen){loadStreamers();loadLive()}}
async function loadStreamers(){let s;try{s=await api("api/streamers")}catch(e){return}
  document.getElementById("keysbanner").hidden=s.keys.set;
  document.getElementById("autobox").checked=s.auto;document.getElementById("autobox").disabled=!s.keys.set;
  document.getElementById("ltopic").textContent=s.game||"the topic";
  if(!panelOpen)return;
  document.getElementById("watchnow").innerHTML=(s.recording.length?s.recording.map(r=>row(
    `<span class="dot ${r.live?"on":""}"></span><b>${esc(r.login)}</b><small>${r.live?"live":"offline / checking"}${r.pinned?" · pinned":" · auto-picked"}${r.heat!=null?` · chat heat ${r.heat>0?"+":""}${r.heat}`:""}${r.viewers?` · ${r.viewers.toLocaleString()} viewers`:""}</small>`)).join(""):"<i>Nothing being recorded yet.</i>")
    +(s.keys.set?(s.auto_running?"<small>Auto-pick is on: it records the live streams whose chat is jumping most above their own normal, and switches when another gets clearly hotter.</small>":"<small>Auto-pick is turning on…</small>"):"");
  document.getElementById("pins").innerHTML=s.watch.length?s.watch.map(w=>row(`<span class="dot ${w.live?"on":""}"></span><b>${esc(w.login)}</b><small>${w.live?"live, recording":w.recording?"checking / offline":"waiting"}</small>`,
    `<button class="rm" onclick="unwatch('${esc(w.login)}')">Remove</button>`)).join(""):"<i>No pinned streamers.</i>";
  document.getElementById("watchl").innerHTML=(s.watchlist||[]).length?s.watchlist.map(w=>row(`<span class="dot ${w.recording?"on":""}"></span><b>${esc(w.login)}</b><small>${w.recording?"recording (chat hot)":"on the radar"}${w.heat!=null?` · chat heat ${w.heat>0?"+":""}${w.heat}`:" · offline or quiet"}</small>`,
    `<button class="rm" onclick="unwatchList('${esc(w.login)}')">Remove</button>`)).join(""):"<i>Empty.</i>";
  const radar=new Set(s.radar||[]);const fl=(s.famous||[]);const liveF=fl.filter(n=>radar.has(n));
  document.getElementById("famousl").innerHTML=`<small>${fl.length} streamers · ${liveF.length} live and being read right now${liveF.length?": "+liveF.map(esc).join(", "):""}</small>`
    +fl.map(n=>row(`<span class="dot ${radar.has(n)?"on":""}"></span><b>${esc(n)}</b><small>${radar.has(n)?"live, chat on the radar":"offline"}</small>`,
      `<button class="rm" onclick="unFamous('${esc(n)}')">Remove</button>`)).join("")}
async function addWatch(){const n=document.getElementById("wq").value.trim();if(!n)return;
  try{await api("api/watchlist",{add:n});document.getElementById("wq").value="";toast("Added "+n+" to the watch list");loadStreamers()}catch(e){toast("Failed: "+e.message)}}
async function addFamous(){const n=document.getElementById("fq").value.trim();if(!n)return;
  try{await api("api/famous",{add:n});document.getElementById("fq").value="";toast("Added "+n);loadStreamers()}catch(e){toast("Failed: "+e.message)}}
async function unFamous(n){try{await api("api/famous",{remove:n});toast("Removed "+n);loadStreamers()}catch(e){toast("Failed: "+e.message)}}
async function unwatchList(n){try{await api("api/watchlist",{remove:n});toast("Removed "+n);loadStreamers()}catch(e){toast("Failed: "+e.message)}}
async function lookup(){const q=document.getElementById("q").value.trim();if(!q)return;const f=document.getElementById("found");f.innerHTML="<i>Checking Twitch…</i>";
  try{const r=await api("api/lookup?name="+encodeURIComponent(q));if(!r.ok){f.innerHTML=`<i>${esc(r.message)}</i>`;return}
    f.innerHTML=row(`<span class="dot ${r.live?"on":""}"></span><b>${esc(r.name)}</b><small>${r.live?`LIVE${r.category?" · "+esc(r.category):""}${r.title?" · "+esc(r.title):""}`:"offline right now"}</small>`,
      `<button onclick="watch('${esc(r.login)}')">Clip this streamer</button>`)}catch(e){f.innerHTML=`<i>${esc(e.message)}</i>`}}
async function watch(n){try{await api("api/watch",{add:n});toast("Watching "+n+(" (starts within a few seconds if live)"));loadStreamers()}catch(e){toast("Failed: "+e.message)}}
async function unwatch(n){try{await api("api/watch",{remove:n});toast("Removed "+n);loadStreamers()}catch(e){toast("Failed: "+e.message)}}
async function setAuto(on){try{await api("api/auto",{on});toast(on?"Auto-pick on":"Auto-pick off: only pinned streamers");loadStreamers()}catch(e){toast("Failed: "+e.message)}}
async function loadLive(){const l=document.getElementById("livelist");l.innerHTML="<i>Loading…</i>";
  try{const r=await api("api/live");
    if(r.needs_keys){l.innerHTML="<i>Needs the free Twitch keys (yellow box at the top). Search by name works without them.</i>";return}
    if(r.message&&!r.streams.length){l.innerHTML=`<i>${esc(r.message)}</i>`;return}
    l.innerHTML=r.streams.length?r.streams.map(x=>row(`<b>${esc(x.name)}</b><small>${x.viewers.toLocaleString()} viewers${x.heat!=null?` · chat heat ${x.heat>0?"+":""}${x.heat}`:""}${x.recording?" · recording":""}<br>${esc(x.title)}</small>`,
      `<button onclick="watch('${esc(x.login)}')">Clip</button>`)).join(""):"<i>Nobody live in this topic right now.</i>"}catch(e){l.innerHTML=`<i>${esc(e.message)}</i>`}}
async function saveKeys(){const m=document.getElementById("kmsg");m.textContent="Testing with Twitch…";
  try{const r=await api("api/keys",{client_id:document.getElementById("kid").value,client_secret:document.getElementById("ksec").value});
    document.getElementById("kid").value="";document.getElementById("ksec").value="";m.textContent=r.message;toast(r.message);loadStreamers();if(panelOpen)loadLive()}
  catch(e){m.textContent=e.message}}
loadStreamers();setInterval(()=>{loadStreamers()},10000);
loadTracks().then(()=>{lastList="";load()});
function ago(t){if(!t)return"never";const m=Math.round((Date.now()/1000-t)/60);return m<1?"just now":m<60?m+" min ago":Math.round(m/60)+" h ago"}
async function loadAI(){try{const a=await api("api/ai");const e=document.getElementById("aistate");document.getElementById("aion").checked=a.on;
  const md=document.getElementById("aimode");if(document.activeElement!==md)md.value=a.mode||"everything";
  if(!a.on){e.textContent="AI editor: off";e.className="state off"}
  else if(a.fallback){e.textContent="AI editor: paused ("+(a.fallback_reason||"").split(":")[0]+"), retrying";e.className="state off";e.title=a.fallback_reason||""}
  else{e.textContent=`AI editor (${({everything:"everything",top:"top only",watchlive:"watch list live"})[a.mode]||a.mode}): ran ${ago(a.last_run)} · looked ${a.looked??0}, kept ${a.kept??0}${a.pending?` · ${a.pending} waiting`:""}`;e.className="state on"}}catch(x){}}
async function setAIMode(m){try{await api("api/ai",{mode:m});toast("AI editor mode saved");loadAI()}catch(e){toast("Failed: "+e.message)}}
async function setAI(on){try{await api("api/ai",{on});toast(on?"AI editor on":"AI editor off: automatic clips only");loadAI()}catch(e){toast("Failed: "+e.message)}}
loadAI();setInterval(loadAI,15000);
function rank(c){return (c.ai_score??0)*1000+(c.viral??0)*10+(c.score??0)/10}
function visible(){const v=clips.filter(c=>inTab(c,tab)&&(!chan||c.channel===chan));return best?v.sort((a,b)=>rank(b)-rank(a)):v}
function esc(s){return String(s??"").replace(/[&<>"]/g,m=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[m]))}
function render(){
  document.getElementById("tabs").innerHTML=Object.keys(T).map(s=>`<button class="${s===tab?"on":""}" onclick="tab='${s}';sel=0;render()">${T[s]}<span class="count">${clips.filter(c=>inTab(c,s)&&(!chan||c.channel===chan)).length}</span></button>`).join("");
  const chs=[...new Set(clips.map(c=>c.channel))].sort(),sc=document.getElementById("chan");
  sc.innerHTML=`<option value="">All streamers</option>`+chs.map(c=>`<option ${c===chan?"selected":""}>${esc(c)}</option>`).join("");
  const v=visible(),g=document.getElementById("grid");
  if(!v.length){g.innerHTML=`<div class="empty">No ${T[tab].toLowerCase()} clips${tab==="new"?" yet. They show up here as the clipper makes them.":"."}</div>`;return}
  g.innerHTML=v.map((c,i)=>`<div class="card ${i===sel?"sel":""}" data-i="${i}">
   <div class="vbox" data-src="clip/${encodeURI(c.id)}/${c.video}?v=${c.v}" onclick="playCard(this)">
     <img class="thumb" src="clip/${encodeURI(c.id)}/thumb.jpg?v=${c.v}" alt="" loading="lazy" onerror="this.closest('.vbox').classList.add('nothumb')">
     <div class="playbig">&#9654;</div><div class="vmsg"></div></div>
   <div class="body"><div class="meta"><span>${esc(c.channel)} · ${esc(c.when)}</span>
   <span>${c.status!=="new"?`<span class="badge ${c.status}">${T[c.status]}</span>`:""} ${c.length?`${Math.round(c.length)}s · `:""}hype ${c.score??"?"}${c.ai_score!=null?` · AI ${c.ai_score}/10`:""}</span></div>
   ${c.viral!=null?`<div class="viral ${c.viral>=60?"hi":c.viral>=45?"mid":"lo"}" title="${esc((c.viral_reasons||[]).join("\n"))}">Viral score ${c.viral}/100<small>${esc((c.viral_reasons||[]).slice(0,4).join(" · "))}</small></div>`:""}
   <div class="title">${esc(c.title||c.hook||"(no title, add an Anthropic key for AI titles)")}</div>
   ${c.caption?`<div class="cap">${esc(c.caption)}</div>`:""}
   ${c.description?`<div class="cap">${esc(c.description)}</div>`:""}
   <details ${hookId===c.id?"open":""} ontoggle="hookId=this.open?'${esc(c.id)}':(hookId==='${esc(c.id)}'?null:hookId)"><summary>Hook: ${esc(c.hook||"(none)")} · change</summary>
   ${c.hook_options.map(o=>`<button class="hk ${o.text===c.hook?"cur":""}" onclick='setHook(${JSON.stringify(c.id).replace(/'/g,"&#39;")},${JSON.stringify(o.text).replace(/'/g,"&#39;")})'>${esc(o.text)}${o.note?`<small>${esc(o.note)}</small>`:""}</button>`).join("")}
   <div class="row"><input class="hkin" placeholder="or type your own hook" onkeydown="if(event.key==='Enter')setHook('${esc(c.id)}',this.value)"><button class="hkgo" onclick="setHook('${esc(c.id)}',this.previousElementSibling.value)">Use</button></div></details>
   ${c.why?`<div class="cap">AI: ${esc(c.why)}</div>`:""}
   <details><summary>Chat at the moment (${esc(c.reason)})</summary>${c.chat.map(m=>`<div>${esc(m)}</div>`).join("")}</details>
   <div class="btns"><button class="k" onclick="mark(${i},'kept')">Keep</button><button class="r" onclick="mark(${i},'rejected')">Reject</button>
   <button class="p" onclick="mark(${i},'posted')">Posted</button><button onclick="copy(${i})">Copy</button></div>
   ${c.low_score&&c.status!=="rejected"?`<div class="qcnote">Low automatic score (a rough guess, so it's shown for you to judge): ${esc(c.low_score)}</div>`:""}
   ${c.qc?`<div class="qcnote">${esc(c.qc)}</div>`:""}
   ${c.inapp_line?`<div class="inapp">&#127925; ${esc(c.inapp_line)} <button class="mini" onclick='copyText(${JSON.stringify(c.inapp_line).replace(/'/g,"&#39;")})'>Copy</button></div>`:""}
   ${c.sensitive?`<div class="nsfw">&#9888; Sensitive: not safe to post. ${esc(c.sensitive)}</div>`:""}
   ${c.ai_status==="kept"&&c.viewer_why?`<div class="vwhy"><b>Why this works for viewers:</b> ${esc(c.viewer_why)}</div>`:""}
   ${c.ai_status==="kept"?`<div class="fb"><span>Rate this AI pick:</span>${FB.map(f=>`<button class="${c.ai_feedback.includes(f)?"on":""} ${f==="Good"?"good":""}" onclick='feedback(${JSON.stringify(c.id).replace(/'/g,"&#39;")},"${f}")'>${f}</button>`).join("")}</div>`:""}
   ${c.ai_status?`<div class="aibox ${c.ai_status}"><b>AI ${c.ai_status==="kept"?"picked":"passed"}${c.ai_score!=null?` · ${c.ai_score}/10`:""}${c.ai_check==="passed"?" · self-check passed":c.ai_check==="fixed"?" · self-check fixed: "+esc(c.ai_check_info.fix||""):""}</b>
     ${Object.keys(c.ai_scores||{}).length?`<small>${Object.entries(c.ai_scores).map(([k,v])=>`${k} ${v}`).join(" · ")}</small>`:""}
     <div>${esc(c.ai_why)}</div></div>`:""}
   <details class="style" ${styleOpen===c.id?"open":""} ontoggle="if(this.open){styleOpen='${esc(c.id)}'}else if(styleOpen==='${esc(c.id)}'){styleOpen=null}"><summary>Zoom &amp; music</summary>
     <div class="srow"><label>Gameplay zoom</label><select data-k="game_zoom">${ZOOMS.map(z=>`<option value="${z}" ${String(c.style.game_zoom||"auto")===String(z)?"selected":""}>${z==="auto"?"Auto":Math.round(z*100)+"%"}</option>`).join("")}</select></div>
     ${c.layout==="stack"&&c.has_cam?`<div class="srow"><label>Facecam zoom</label><select data-k="cam_zoom">${ZOOMS.map(z=>`<option value="${z}" ${String(c.style.cam_zoom||"auto")===String(z)?"selected":""}>${z==="auto"?"Auto":Math.round(z*100)+"%"}</option>`).join("")}</select></div>`:""}
     <div class="srow"><label>Move</label><span class="nudge" data-px="${c.style.pan_x||0}" data-py="${c.style.pan_y||0}">
       <button onclick="nudge(this,-0.25,0)" title="left">&larr;</button><button onclick="nudge(this,0.25,0)" title="right">&rarr;</button>
       ${c.layout==="stack"?`<button onclick="nudge(this,0,-0.25)" title="up">&uarr;</button><button onclick="nudge(this,0,0.25)" title="down">&darr;</button>`:""}
       <small class="panv">${panText(c.style.pan_x||0,c.style.pan_y||0)}</small></span></div>
     <div class="srow"><label>Music</label><select data-k="music" onchange="this.closest('.style').querySelector('audio').src=this.value?'music/'+encodeURIComponent(this.value):''">
       <option value="">No music</option>${TRACKS.map(t=>`<option value="${esc(t)}" ${(("music" in c.style)?c.style.music===t:c.music_suggest===t)?"selected":""}>${esc(t.replace(" (original)","").replace(/\.(m4a|mp3|wav|aac)$/,""))}${t===c.music_suggest?" (suggested)":""}</option>`).join("")}</select>
       <button class="mini" onclick="previewTrack(this)" title="play / stop the track">&#9654;</button></div>
     <div class="srow"><label>In-app song</label><select data-k="inapp"><option value="">None</option>${INAPP.map(s=>`<option value="${esc(s.title)}" ${c.style.inapp===s.title?"selected":""}>${esc(s.title)} (${esc(s.artist)}): ${esc(s.use)}</option>`).join("")}</select></div>
     <small class="note">In-app songs are copyrighted: they are never burned in. Pick one and the clip is exported with game audio and voice only, then add the song from the TikTok / Reels / Shorts sound picker when you post.</small>
     <audio preload="none" src="${(("music" in c.style)?c.style.music:c.music_suggest)?"music/"+encodeURIComponent(("music" in c.style)?c.style.music:c.music_suggest):""}"></audio>
     <div class="srow"><label>Music volume</label><input type="range" data-k="music_volume" min="0" max="0.4" step="0.02" value="${c.style.music_volume??0.12}"></div>
     <div class="srow btns2"><button class="go" onclick="applyStyle(${i})">Apply</button><button onclick="resetStyle(${i})">Reset to automatic</button></div>
     <small class="note">${TRACKS.length?"These are original tracks made for you on this Mac: safe to monetise. Only add other music you have the rights to (e.g. YouTube Audio Library tracks marked no attribution required).":"The music folder is empty. Only use music you have the rights to (e.g. YouTube Audio Library, no attribution required)."}</small>
   </details>
   <div class="why-rej">${c.status==="rejected"&&c.reject_reason?`<span class="rr on">Rejected: ${esc(c.reject_reason)}</span>`:
     REASONS.map(r=>`<button class="rr" onclick="rejectWhy(${i},'${r}')" title="Reject: ${r}">${r}</button>`).join("")}</div>
   <details class="kit"><summary>Posting checklist</summary>
     <div><b>Title</b> ${esc(c.kit.title)}</div><div><b>Description</b> ${esc(c.kit.description)}</div>
     <div><b>Hashtags</b> ${esc(c.kit.hashtags.join(" "))}</div><div><b>Credit</b> ${esc(c.kit.credit)}</div>
     <button onclick="copyKit(${i})">Copy all</button></details>
   ${c.past_stream?`<span class="past">from a past stream</span>`:""}
   ${c.no_music_file?`<a class="dlbtn alt" href="download/${encodeURI(c.id)}?music=0" title="To add a trending sound inside TikTok / YouTube Shorts">Download without music</a>`:""}
   <a class="dlbtn" href="download/${encodeURI(c.id)}" download="${esc(c.download_name)}" title="Saves as: ${esc(c.download_name)}">Download for YouTube</a>
   ${c.trim==="rendering"?`<div class="busy">Re-rendering with your change...</div>`:c.trim==="failed"?`<div class="err">Re-render failed: ${esc(c.trim_error)}</div>`:""}
   ${c.source?`<button class="trimbtn" onclick="toggleTrim('${esc(c.id)}')">${trimId===c.id?"Close trim":"Trim start / end"}</button>`:""}</div>
   ${trimId===c.id&&c.source?trimPanel(c):""}</div>`).join("");
}
function fmt(t){t=Math.max(0,t);return Math.floor(t/60)+":"+(t%60).toFixed(1).padStart(4,"0")}
function trimPanel(c){return `<div class="trim" id="trim"><div>The full recording around this moment. Scrub to where the clip should start and end.</div>
  <video id="src" src="clip/${encodeURI(c.id)}/${c.source}" controls preload="metadata" playsinline></video>
  <div class="row">Start <input id="ts" type="number" step="0.5" min="0" value="${c.source_start??0}"><button onclick="setT('ts')">Use current time</button></div>
  <div class="row">End&nbsp;&nbsp; <input id="te" type="number" step="0.5" min="0" value="${c.source_end??0}"><button onclick="setT('te')">Use current time</button></div>
  <div class="row"><span id="tl"></span><button onclick="preview()">Play selection</button><button class="go" onclick="doTrim('${esc(c.id)}')">Re-render clip</button></div>
  <div style="color:var(--dim)">Hook, title and caption stay the same. Captions and the zoom are redone, and dead air is cut again.</div></div>`}
function toggleTrim(id){trimId=trimId===id?null:id;render();if(trimId)setTimeout(()=>{const f=()=>{const a=+ts.value,b=+te.value;tl.textContent=`Length ${fmt(b-a)}`};ts.oninput=te.oninput=f;f();document.getElementById("trim").scrollIntoView({block:"nearest"})},0)}
function setT(id){const v=document.getElementById("src");document.getElementById(id).value=v.currentTime.toFixed(1);document.getElementById(id).oninput()}
function preview(){const v=document.getElementById("src"),a=+ts.value,b=+te.value;v.currentTime=a;v.play();const h=()=>{if(v.currentTime>=b){v.pause();v.removeEventListener("timeupdate",h)}};v.addEventListener("timeupdate",h)}
async function doTrim(id){const a=+ts.value,b=+te.value;
  const r=await fetch("api/trim",{method:"POST",headers:{"Content-Type":"application/json","X-Review":"1"},body:JSON.stringify({id,start:a,end:b})});
  const j=await r.json().catch(()=>({message:"error"}));toast(r.ok?"Re-rendering...":j.message);if(r.ok){trimId=null;load()}}
async function setHook(id,hook){if(!hook||!hook.trim())return;
  const r=await fetch("api/hook",{method:"POST",headers:{"Content-Type":"application/json","X-Review":"1"},body:JSON.stringify({id,hook})});
  const j=await r.json().catch(()=>({message:"error"}));toast(r.ok?"Re-rendering with the new hook...":j.message);if(r.ok){hookId=null;load()}}
const REASONS=["boring start","too long","no payoff","bad crop","bad hook","bad captions"];
async function rejectWhy(i,reason){const c=visible()[i];if(!c)return;
  const r=await fetch("api/status",{method:"POST",headers:{"Content-Type":"application/json","X-Review":"1"},body:JSON.stringify({id:c.id,status:"rejected",reason})});
  if(r.ok){c.status="rejected";c.reject_reason=reason;toast("Rejected: "+reason);sel=Math.min(sel,visible().length-1);render()}else toast("Could not save")}
async function copyKit(i){const k=visible()[i].kit;const t=[k.title,"",k.description,k.credit,"",k.hashtags.join(" ")].join("\n");
  try{await navigator.clipboard.writeText(t);toast("Posting text copied")}catch(e){prompt("Copy this:",t)}}
async function mark(i,s){const c=visible()[i];if(!c)return;
  const r=await fetch("api/status",{method:"POST",headers:{"Content-Type":"application/json","X-Review":"1"},body:JSON.stringify({id:c.id,status:s})});
  if(r.ok){c.status=s;toast(T[s]);sel=Math.min(sel,visible().length-1);render()}else toast("Could not save")}
async function copy(i){const c=visible()[i];const t=c.post||[c.title||c.yt_title,c.caption,c.description].filter(Boolean).join("\n\n")||c.yt_title;
  try{await navigator.clipboard.writeText(t);toast("Title + caption copied")}catch(e){prompt("Copy this:",t)}}
document.getElementById("chan").onchange=e=>{chan=e.target.value;sel=0;render()};
document.addEventListener("keydown",e=>{if(e.metaKey||e.ctrlKey||e.altKey||e.repeat||["SELECT","INPUT","TEXTAREA"].includes(e.target.tagName)||e.target.isContentEditable)return;   // Cmd+R reload must never reject a clipconst n=visible().length;
  if(e.key==="j"||e.key==="ArrowRight"){sel=Math.min(n-1,sel+1);render();document.querySelector(".sel")?.scrollIntoView({block:"nearest"})}
  else if(e.key==="l"||e.key==="ArrowLeft"){sel=Math.max(0,sel-1);render();document.querySelector(".sel")?.scrollIntoView({block:"nearest"})}
  else if(e.key==="k")mark(sel,"kept");else if(e.key==="r")mark(sel,"rejected");else if(e.key==="p")mark(sel,"posted");else if(e.key==="c")copy(sel)});
load();setInterval(()=>{if(clips.some(c=>c.trim==="rendering")&&!trimId&&!hookId)load()},4000);
setInterval(()=>{if(trimId||hookId)return;if(!document.querySelector("video:not([paused])")||[...document.querySelectorAll("video")].every(v=>v.paused))load()},30000);
</script></body></html>"""


def _set_meta(folder: Path, **kv):
    p = folder / "meta.json"
    meta = json.loads(p.read_text(encoding="utf-8"))
    meta.update(kv)
    p.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")


_trim_lock = threading.Lock()


def start_trim(root: Path, cfg: dict | None, clip_id: str, start: float, end: float) -> tuple[bool, str]:
    """Re-cut a clip from its source recording in the background."""
    if cfg is None:
        return False, "trimming needs the clipper's config"
    folder = (root / clip_id).resolve()
    if root.resolve() not in folder.parents or not (folder / "meta.json").exists():
        return False, "unknown clip"
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    if not meta.get("source") or not (folder / meta["source"]).exists():
        return False, "this clip has no saved source recording (made before trimming existed)"
    if meta.get("trim") == "rendering":
        return False, "already re-rendering"
    if not (0 <= start < end) or end - start < 3 or end - start > 300:
        return False, "pick a start and end between 3 seconds and 5 minutes apart"
    _set_meta(folder, trim="rendering", trim_error=None)

    def work():
        from .main import retrim
        with _trim_lock:            # one re-render at a time
            try:
                retrim(cfg, folder, start, end)
            except Exception as e:
                _set_meta(folder, trim="failed", trim_error=str(e)[-300:])
    threading.Thread(target=work, daemon=True).start()
    return True, "re-rendering"


def start_rehook(root: Path, cfg: dict | None, clip_id: str, hook: str) -> tuple[bool, str]:
    """Re-render a clip with another hook in the background."""
    if cfg is None:
        return False, "changing the hook needs the clipper's config"
    folder = (root / clip_id).resolve()
    if root.resolve() not in folder.parents or not (folder / "meta.json").exists():
        return False, "unknown clip"
    hook = " ".join(str(hook).split())[:80]
    if not hook or not (folder / "horizontal.mp4").exists():
        return False, "type a hook first"
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    if meta.get("trim") == "rendering":
        return False, "already re-rendering"
    _set_meta(folder, trim="rendering", trim_error=None)

    def work():
        from .main import rehook
        with _trim_lock:
            try:
                rehook(cfg, folder, hook)
            except Exception as e:
                _set_meta(folder, trim="failed", trim_error=str(e)[-300:])
    threading.Thread(target=work, daemon=True).start()
    return True, "re-rendering"


LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def check_host(host: str, password: str) -> None:
    """The page is only reachable from this computer unless a password protects it."""
    if host not in LOCAL_HOSTS and not password:
        raise ValueError(f"review_host = {host!r} would let other devices open the review page, but no "
                         "REVIEW_PASSWORD is set in .env. Set a password first, or use review_host = \"127.0.0.1\".")


def _thumb(folder: Path, root: Path) -> None:
    """A still from the clip (made once, redone when the clip is re-rendered), shown until you press play,
    so cards are never black while videos load."""
    import subprocess
    folder = folder.resolve()
    if root.resolve() not in folder.parents:
        return
    video = folder / "vertical.mp4"
    if not video.exists():
        video = folder / "horizontal.mp4"
    thumb = folder / "thumb.jpg"
    if not video.exists() or (thumb.exists() and thumb.stat().st_mtime >= video.stat().st_mtime):
        return
    tmp = folder / "thumb.tmp.jpg"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "1.5", "-i", str(video), "-frames:v", "1",
                    "-vf", "scale=360:-2", "-q:v", "4", str(tmp)], timeout=30, check=True)
    os.replace(tmp, thumb)


AUDIO_OK = (".mp3", ".m4a", ".wav", ".aac")


def music_dir(cfg: dict | None) -> Path:
    d = Path(((cfg or {}).get("edit") or {}).get("music_dir", "music"))
    return d if d.is_absolute() else Path(__file__).resolve().parent.parent / d


def list_tracks(cfg: dict | None) -> list[str]:
    d = music_dir(cfg)
    return sorted(p.name for p in d.glob("*") if p.suffix.lower() in AUDIO_OK + (".ogg", ".flac")) if d.exists() else []


def is_audio(name: str, head: bytes) -> bool:
    """Only real audio files: the extension must match what's actually inside the file."""
    ext = Path(name).suffix.lower()
    if ext == ".mp3":
        return head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)
    if ext in (".m4a", ".aac"):
        return head[4:8] == b"ftyp" or (len(head) > 1 and head[0] == 0xFF and (head[1] & 0xF6) == 0xF0)
    if ext == ".wav":
        return head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    return False


def save_track(cfg: dict | None, name: str, data: bytes) -> str:
    safe = re.sub(r"[^A-Za-z0-9 ._()-]", "", Path(name).name).strip() or "track.mp3"
    if Path(safe).suffix.lower() not in AUDIO_OK:
        raise ValueError("only .mp3, .m4a, .wav or .aac files")
    if not data or len(data) > 60 * 1024 * 1024:
        raise ValueError("file is empty or bigger than 60 MB")
    if not is_audio(safe, data[:16]):
        raise ValueError("that file isn't a real audio file")
    d = music_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    dest = d / safe
    n = 2
    while dest.exists():
        dest = d / f"{Path(safe).stem} ({n}){Path(safe).suffix}"
        n += 1
    dest.write_bytes(data)
    return dest.name


MOOD_TRACK = {"laugh": "Goofy Bounce", "confused": "Goofy Bounce", "loss": "Goofy Bounce",
              "win": "Hype Trap", "clip": "Hype Trap", "shock": "Drift Phonk", "scared": "Suspense Riser"}


def suggest_track(chat: list, reason: str, tracks: list[str]) -> str:
    """A preset track that fits the moment's mood (laugh -> goofy, win -> hype, scare -> suspense...)."""
    from .hooks import mood
    want = MOOD_TRACK.get(mood([str(c) for c in chat or []], reason or ""), "Chill Lo-fi")
    return next((t for t in tracks if t.startswith(want)), next((t for t in tracks if "(original)" in t), ""))


def clean_style(style: dict | None, tracks: list[str]) -> dict | None:
    """Validate the review page's zoom / music choices (None = automatic)."""
    if style is None:
        return None
    out = {}
    for k in ("game_zoom", "cam_zoom"):
        v = style.get(k)
        if v not in (None, "", "auto"):
            out[k] = round(min(1.6, max(1.0, float(v))), 2)
    for k in ("pan_x", "pan_y"):
        out[k] = round(min(1.0, max(-1.0, float(style.get(k) or 0))), 2)
    if "music" in style:
        m = str(style.get("music") or "")
        if m and m not in tracks:
            raise ValueError("that track isn't in the music folder")
        out["music"] = m
        out["music_volume"] = round(min(0.5, max(0.0, float(style.get("music_volume", 0.12)))), 3)
    if style.get("inapp"):             # a trending song added in the app when posting: never burned in
        from .songs import TITLES
        if style["inapp"] not in TITLES:
            raise ValueError("unknown in-app song")
        out["inapp"] = style["inapp"]
        out["music"] = ""
    return out


def start_restyle(root: Path, cfg: dict | None, clip_id: str, style: dict | None) -> tuple[bool, str]:
    if cfg is None:
        return False, "needs the clipper's config"
    folder = (root / clip_id).resolve()
    if root.resolve() not in folder.parents or not (folder / "meta.json").exists():
        return False, "unknown clip"
    if not (folder / "horizontal.mp4").exists():
        return False, "this clip has no source recording to re-render from"
    try:
        style = clean_style(style, list_tracks(cfg))
    except (ValueError, TypeError) as e:
        return False, str(e)
    if json.loads((folder / "meta.json").read_text(encoding="utf-8")).get("trim") == "rendering":
        return False, "already re-rendering"
    _set_meta(folder, trim="rendering", trim_error=None)

    def work():
        from .main import restyle
        with _trim_lock:
            try:
                restyle(cfg, folder, style)
            except Exception as e:
                _set_meta(folder, trim="failed", trim_error=str(e)[-300:])
    threading.Thread(target=work, daemon=True).start()
    return True, "re-rendering"


NAME_RE = re.compile(r"^[A-Za-z0-9_]{3,25}$")
CONFIG_FILE = Path(__file__).resolve().parent.parent / "config.toml"


def current_watch(cfg: dict | None, root: Path) -> list[str]:
    w = control.read(root).get("watch")
    return sorted(w) if w is not None else sorted(c.lower() for c in ((cfg or {}).get("discover") or {}).get("watch", []))


def current_famous(cfg: dict | None, root: Path) -> list[str]:
    w = control.read(root).get("famous")
    return sorted(w) if w is not None else sorted(c.lower() for c in ((cfg or {}).get("discover") or {}).get("famous", []))


def save_watch_to_config(names: list[str], key: str = "watch",
                         note: str = "big streamers: chat always on the radar, recorded only when hot") -> None:
    """Rewrite only the `<key> = [...]` line in config.toml's [discover] section."""
    try:
        text = CONFIG_FILE.read_text(encoding="utf-8")
    except OSError:
        return
    line = f"{key} = [" + ", ".join(f'"{n}"' for n in names) + f"]   # {note}"
    i = text.find("\n[discover]")
    if i < 0:
        return
    j = text.find("\n[", i + 1); j = len(text) if j < 0 else j
    sec = text[i:j]
    m = re.search(rf"^{key}\s*=.*$", sec, re.M)
    sec = sec[:m.start()] + line + sec[m.end():] if m else sec.rstrip("\n") + "\n" + line + "\n"
    CONFIG_FILE.write_text(text[:i] + sec + text[j:], encoding="utf-8")
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def lookup_streamer(name: str, runner=None) -> dict:
    """Is this Twitch channel live, and what is it playing? Uses streamlink (the same tool that records
    the streams), so it works without any Twitch keys."""
    import subprocess
    import sys as _sys
    name = (name or "").strip().lstrip("@").split("/")[-1]
    if not NAME_RE.match(name):
        return {"ok": False, "message": "That doesn't look like a Twitch name (3-25 letters, numbers or _)."}
    exe = Path(_sys.executable).with_name("streamlink")
    cmd = [str(exe) if exe.exists() else "streamlink", "--json", f"https://www.twitch.tv/{name}"]
    run = runner or (lambda c: subprocess.run(c, capture_output=True, text=True, timeout=25).stdout)
    try:
        data = json.loads(run(cmd) or "{}")
    except Exception:
        data = {}
    meta = data.get("metadata") or {}
    return {"ok": True, "login": name.lower(), "live": bool(data.get("streams")),
            "category": meta.get("category") or "", "title": (meta.get("title") or "")[:120],
            "name": meta.get("author") or name}


def keys_state() -> dict:
    """Whether Twitch keys are saved. Never returns the values (at most the last 4 characters of the ID)."""
    vals = {}
    try:
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    cid = vals.get("TWITCH_CLIENT_ID") or os.environ.get("TWITCH_CLIENT_ID", "")
    sec = vals.get("TWITCH_CLIENT_SECRET") or os.environ.get("TWITCH_CLIENT_SECRET", "")
    return {"set": bool(cid and sec), "id_hint": ("…" + cid[-4:]) if cid else ""}


def test_twitch_keys(client_id: str, client_secret: str, opener=None) -> tuple[bool, str]:
    """Ask Twitch's official login endpoint for an app token with these keys."""
    import urllib.error
    import urllib.parse
    import urllib.request
    data = urllib.parse.urlencode({"client_id": client_id, "client_secret": client_secret,
                                   "grant_type": "client_credentials"}).encode()
    req = urllib.request.Request("https://id.twitch.tv/oauth2/token", data=data)
    try:
        with (opener or urllib.request.urlopen)(req, timeout=20) as r:
            ok = bool(json.load(r).get("access_token"))
        return ok, "Keys work" if ok else "Twitch didn't return a token"
    except urllib.error.HTTPError as e:
        try:
            msg = json.load(e).get("message", "")
        except Exception:
            msg = ""
        return False, f"Twitch said: {msg or e.reason} (check the Client ID and make a New Secret)"
    except Exception as e:
        return False, f"Couldn't reach Twitch: {e}"


def save_twitch_keys(client_id: str, client_secret: str) -> None:
    """Write the keys into .env (mode 600) and into this running process, without logging them."""
    lines, seen = [], set()
    try:
        lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        pass
    out = []
    for line in lines:
        k = line.split("=", 1)[0].strip() if "=" in line else ""
        if k == "TWITCH_CLIENT_ID":
            out.append(f"TWITCH_CLIENT_ID={client_id}"); seen.add(k)
        elif k == "TWITCH_CLIENT_SECRET":
            out.append(f"TWITCH_CLIENT_SECRET={client_secret}"); seen.add(k)
        else:
            out.append(line)
    if "TWITCH_CLIENT_ID" not in seen:
        out.append(f"TWITCH_CLIENT_ID={client_id}")
    if "TWITCH_CLIENT_SECRET" not in seen:
        out.append(f"TWITCH_CLIENT_SECRET={client_secret}")
    tmp = ENV_FILE.with_suffix(".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, ENV_FILE)
    os.environ["TWITCH_CLIENT_ID"], os.environ["TWITCH_CLIENT_SECRET"] = client_id, client_secret


def live_now(root: Path, cfg: dict | None, limit: int = 30) -> dict:
    """Live streams in the topic, hottest chat first (needs Twitch keys)."""
    st = keys_state()
    game = control.read(root)["topic"] or (cfg or {}).get("game", "")
    if not st["set"]:
        return {"needs_keys": True, "game": game, "streams": []}
    if not game:
        return {"needs_keys": False, "game": "", "streams": [], "message": "Type a topic first (e.g. Fortnite)."}
    from .discover import TwitchAPI
    k = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            a, b = line.split("=", 1)
            k[a.strip()] = b.strip()
    api = TwitchAPI(k.get("TWITCH_CLIENT_ID") or os.environ.get("TWITCH_CLIENT_ID", ""),
                    k.get("TWITCH_CLIENT_SECRET") or os.environ.get("TWITCH_CLIENT_SECRET", ""))
    d = (cfg or {}).get("discover", {})
    try:
        live = api.live_in_games([game], d.get("languages", ["en"]), d.get("min_viewers", 0), limit=limit)
    except Exception as e:
        return {"needs_keys": False, "game": game, "streams": [], "message": f"Twitch error: {e}"}
    status = control.read_status(root)
    heat, rec = status.get("heat") or {}, set(status.get("recording") or [])
    streams = [{"login": s.login, "name": s.name, "viewers": s.viewers, "title": s.title[:100],
                "heat": heat.get(s.login), "recording": s.login in rec} for s in live]
    streams.sort(key=lambda x: (-(x["heat"] if x["heat"] is not None else -99), -x["viewers"]))
    return {"needs_keys": False, "game": game, "streams": streams}


def make_handler(root: Path, cfg: dict | None = None, password: str = ""):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _same_origin(self) -> bool:
            """Requests that change things must come from this page on this computer (Host and, when the
            browser sends it, Origin must be localhost / 127.0.0.1), so other websites can't use them."""
            port = self.server.server_address[1]
            ok_hosts = {f"localhost:{port}", f"127.0.0.1:{port}", f"[::1]:{port}"}
            host = self.headers.get("Host", "")
            origin = self.headers.get("Origin")
            if password:          # behind a password other devices may use the page; the header check still applies
                return True
            return host in ok_hosts and (origin is None or origin.split("//", 1)[-1] in ok_hosts)

        def _authorized(self) -> bool:
            if not password:
                return True
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Basic "):
                try:
                    _, _, given = base64.b64decode(auth[6:]).decode("utf-8").partition(":")
                except Exception:
                    given = ""
                if hmac.compare_digest(given.encode(), password.encode()):   # constant-time
                    return True
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="AFK Clipper review"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False

        def _health(self) -> dict:
            log = root / "afkclipper.log"
            try:
                age = time.time() - log.stat().st_mtime
            except OSError:
                age = None
            return {"log_age": None if age is None else round(age), "pid": os.getpid()}

        def _send(self, code, body: bytes, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")      # never show a stale copy of the page or data
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self._authorized():
                return
            path = unquote(urlparse(self.path).path)
            if path == "/api/health":
                return self._send(200, json.dumps(self._health()).encode())
            if path in ("/", "/index.html"):
                return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            if path == "/api/clips":
                return self._send(200, json.dumps(find_clips(root, cfg)).encode())
            if path == "/api/control":
                return self._send(200, json.dumps(control.read(root)).encode())
            if path == "/api/streamers":
                st = control.read_status(root)
                ctl = control.read(root)
                watch = ctl["channels"] if ctl["channels"] is not None else [c.lower() for c in (cfg or {}).get("channels", [])]
                return self._send(200, json.dumps({
                    "watch": [{"login": w, "recording": w in (st.get("recording") or []), "live": w in (st.get("live") or [])}
                              for w in sorted(watch)],
                    "auto": ctl["auto"], "auto_running": bool(st.get("auto")), "keys": keys_state(),
                    "recording": [{"login": c, "live": c in (st.get("live") or []), "heat": (st.get("heat") or {}).get(c),
                                   "viewers": (st.get("viewers") or {}).get(c), "pinned": c in watch}
                                  for c in st.get("recording") or []],
                    "game": ctl["topic"] or (cfg or {}).get("game", ""),
                    "watchlist": [{"login": w, "heat": (st.get("heat") or {}).get(w), "recording": w in (st.get("recording") or []),
                                   "live": w in (st.get("live") or [])} for w in current_watch(cfg, root)],
                    "famous": current_famous(cfg, root), "radar": sorted((st.get("heat") or {}).keys())}).encode())
            if path == "/api/ai":
                from . import aieditor
                return self._send(200, json.dumps({**aieditor.status(root), "on": control.read(root)["ai_editor"],
                                                   "mode": aieditor.mode({**(cfg or {}), "output_dir": str(root)}),
                                                   "pending": len(aieditor.candidates(root, 24, 50))}).encode())
            if path == "/api/music":
                from .songs import SONGS
                return self._send(200, json.dumps({"tracks": list_tracks(cfg), "inapp": SONGS}).encode())
            if path.startswith("/music/"):
                return self._file(path[len("/music/"):], base=music_dir(cfg))
            if path == "/api/lookup":
                from urllib.parse import parse_qs
                q = parse_qs(urlparse(self.path).query).get("name", [""])[0]
                return self._send(200, json.dumps(lookup_streamer(q)).encode())
            if path == "/api/live":
                return self._send(200, json.dumps(live_now(root, cfg)).encode())
            if path == "/api/status":
                return self._send(200, json.dumps({**control.read_status(root), "switch": control.read(root)}).encode())
            if path.startswith("/clip/"):
                return self._file(path[len("/clip/"):])
            if path.startswith("/download/"):
                cid = path[len("/download/"):]
                c = next((c for c in find_clips(root, cfg) if c["id"] == cid), None)
                if not c:
                    return self._send(404, b"not found", "text/plain")
                from urllib.parse import parse_qs as _pq
                if _pq(urlparse(self.path).query).get("music", ["1"])[0] == "0" and (root / cid / "vertical_nomusic.mp4").exists():
                    return self._file(f"{cid}/vertical_nomusic.mp4", download=c["download_name"].replace(".mp4", " (no music).mp4"))
                return self._file(f"{cid}/{c['video']}", download=c["download_name"])
            self._send(404, b"not found", "text/plain")

        def _file(self, rel, download: str | None = None, base: Path | None = None):
            if rel.endswith("/thumb.jpg"):
                try:
                    _thumb((root / rel).parent, root)
                except Exception:
                    pass
            base = base or root
            f = (base / rel).resolve()
            if base.resolve() not in f.parents or not f.is_file():
                return self._send(404, b"not found", "text/plain")
            size = f.stat().st_size
            ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            start, end = 0, size - 1
            m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if m:   # Safari needs byte ranges to play video
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                end = min(end, size - 1)
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            if download:
                from urllib.parse import quote
                ascii_name = download.encode("ascii", "ignore").decode().replace('"', "")
                self.send_header("Content-Disposition",
                                 f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(download)}')
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            with open(f, "rb") as fh:
                fh.seek(start)
                left = end - start + 1
                try:
                    while left > 0:
                        chunk = fh.read(min(1 << 16, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        def do_POST(self):
            if not self._authorized():
                return
            # Only the page's own buttons may change things: they send this header, which a web page on
            # another site can't add to a request to localhost without a CORS preflight we never allow.
            if self.headers.get("X-Review") != "1" or not self._same_origin():
                return self._send(403, b'{"ok": false, "message": "forbidden"}')
            route = urlparse(self.path).path
            if route == "/api/music-upload":
                try:
                    n = int(self.headers.get("Content-Length", 0))
                    if n > 60 * 1024 * 1024:
                        raise ValueError("file is bigger than 60 MB")
                    from urllib.parse import unquote as _uq
                    name = save_track(cfg, _uq(self.headers.get("X-Filename", "")), self.rfile.read(n))
                    return self._send(200, json.dumps({"ok": True, "name": name}).encode())
                except ValueError as e:
                    return self._send(400, json.dumps({"ok": False, "message": str(e)}).encode())
            if route == "/api/feedback":
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                    from .aieditor import add_feedback
                    add_feedback(root, str(data["id"]), [str(t) for t in data.get("tags") or []][:7])
                    return self._send(200, b'{"ok": true}')
                except Exception as e:
                    return self._send(400, json.dumps({"ok": False, "message": str(e)[:200]}).encode())
            if route == "/api/ai":
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                    if "mode" in data:
                        from .aieditor import MODES
                        if data["mode"] not in MODES:
                            raise ValueError("unknown mode")
                        control.write(root, ai_mode=data["mode"])
                    if "on" in data:
                        control.write(root, ai_editor=bool(data["on"]))
                    return self._send(200, b'{"ok": true}')
                except Exception as e:
                    return self._send(400, json.dumps({"ok": False, "message": str(e)}).encode())
            if route == "/api/style":
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                    ok, msg = start_restyle(root, cfg, data["id"], data.get("style"))
                except Exception as e:
                    ok, msg = False, str(e)
                return self._send(200 if ok else 400, json.dumps({"ok": ok, "message": msg}).encode())
            if route in ("/api/watch", "/api/watchlist", "/api/famous", "/api/keys", "/api/auto"):
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                except Exception:
                    data = {}
                if route == "/api/famous":
                    cur = set(current_famous(cfg, root))
                    name = str(data.get("add") or data.get("remove") or "").strip().lstrip("@").lower()
                    if not NAME_RE.match(name):
                        return self._send(400, b'{"ok": false, "message": "not a Twitch name"}')
                    (cur.add if data.get("add") else cur.discard)(name)
                    control.write(root, famous=sorted(cur))
                    save_watch_to_config(sorted(cur), "famous", "big streamers checked every few minutes; chat read while live, recorded only when hot")
                    return self._send(200, json.dumps({"ok": True, "famous": sorted(cur)}).encode())
                if route == "/api/watchlist":
                    cur = set(current_watch(cfg, root))
                    name = str(data.get("add") or data.get("remove") or "").strip().lstrip("@").lower()
                    if not NAME_RE.match(name):
                        return self._send(400, b'{"ok": false, "message": "not a Twitch name"}')
                    (cur.add if data.get("add") else cur.discard)(name)
                    control.write(root, watch=sorted(cur))
                    save_watch_to_config(sorted(cur))
                    return self._send(200, json.dumps({"ok": True, "watch": sorted(cur)}).encode())
                if route == "/api/watch":
                    ctl = control.read(root)
                    cur = set(ctl["channels"] if ctl["channels"] is not None else
                              [c.lower() for c in (cfg or {}).get("channels", [])])
                    name = str(data.get("add") or data.get("remove") or "").strip().lstrip("@").lower()
                    if not NAME_RE.match(name):
                        return self._send(400, b'{"ok": false, "message": "not a Twitch name"}')
                    (cur.add if data.get("add") else cur.discard)(name)
                    control.write(root, channels=sorted(cur))
                    return self._send(200, json.dumps({"ok": True, "watch": sorted(cur)}).encode())
                if route == "/api/auto":
                    control.write(root, auto=bool(data.get("on", True)))
                    return self._send(200, b'{"ok": true}')
                # /api/keys: only from this computer, values are never sent back or logged
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    return self._send(403, b'{"ok": false, "message": "keys can only be set on this computer"}')
                cid = str(data.get("client_id", "")).strip()
                sec = str(data.get("client_secret", "")).strip()
                if not (re.fullmatch(r"[a-z0-9]{20,40}", cid) and re.fullmatch(r"[a-z0-9]{20,40}", sec)):
                    return self._send(400, json.dumps({"ok": False, "message": "Those don't look like Twitch keys: paste the Client ID and the Client Secret (letters and numbers only)."}).encode())
                ok, msg = test_twitch_keys(cid, sec)
                if not ok:
                    return self._send(400, json.dumps({"ok": False, "message": msg}).encode())
                save_twitch_keys(cid, sec)
                control.write(root, auto=True)          # turn auto-pick on right away
                return self._send(200, json.dumps({"ok": True, "message": "Keys work. Auto-pick is on.", "keys": keys_state()}).encode())
            if urlparse(self.path).path == "/api/control":
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                    changes = {k: data[k] for k in ("paused", "topic") if k in data}
                    return self._send(200, json.dumps({"ok": True, **control.write(root, **changes)}).encode())
                except Exception as e:
                    return self._send(400, json.dumps({"ok": False, "message": str(e)}).encode())
            if urlparse(self.path).path == "/api/trim":
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    ok, msg = start_trim(root, cfg, data["id"], float(data["start"]), float(data["end"]))
                except Exception as e:
                    ok, msg = False, str(e)
                return self._send(200 if ok else 400, json.dumps({"ok": ok, "message": msg}).encode())
            if urlparse(self.path).path == "/api/hook":
                try:
                    data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    ok, msg = start_rehook(root, cfg, data["id"], data["hook"])
                except Exception as e:
                    ok, msg = False, str(e)
                return self._send(200 if ok else 400, json.dumps({"ok": ok, "message": msg}).encode())
            if urlparse(self.path).path != "/api/status":
                return self._send(404, b"{}")
            try:
                data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                ok = set_status(root, data["id"], data["status"], data.get("reason"))
            except Exception:
                ok = False
            self._send(200 if ok else 400, json.dumps({"ok": ok}).encode())
    return H


def serve(clips_dir: str, port: int = 8765, open_browser: bool = True, cfg: dict | None = None,
          host: str | None = None):
    host = host or (cfg or {}).get("review_host") or "127.0.0.1"
    password = os.environ.get("REVIEW_PASSWORD", "").strip()
    check_host(host, password)
    root = Path(clips_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((host, port), make_handler(root, cfg, password))
    url = f"http://localhost:{port}"
    print(f"Clip review page: {url}  (Ctrl+C to stop)")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
