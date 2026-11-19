"""Run with:  python -m pytest tests   (from the clipper folder)"""
import random
import subprocess
import time
from pathlib import Path

from afkclipper.chat import parse_privmsg
from afkclipper.cutter import cut_from_segments, make_vertical
from afkclipper.recorder import FMT
from afkclipper.scoring import HypeScorer


def simulate(events, seconds, **kw):
    """events: list of (ts, user, text). Returns moments."""
    s = HypeScorer(**kw)
    events = sorted(events)
    i, out = 0, []
    for t in range(seconds):
        while i < len(events) and events[i][0] <= t:
            s.add(*events[i])
            i += 1
        m = s.tick(t)
        if m:
            out.append(m)
    return out


def background(seconds, per_sec=2.0, seed=1):
    rnd = random.Random(seed)
    ev = []
    for t in range(seconds):
        for _ in range(int(per_sec + rnd.random())):
            ev.append((t + rnd.random(), f"user{rnd.randint(1, 80)}", rnd.choice(
                ["hi", "what is this song", "nice car", "gta 6 looks crazy", "how long until heist", "true"])))
    return ev


def test_quiet_chat_makes_no_clips():
    assert simulate(background(600), 600) == []


def test_spike_is_detected_at_the_right_time():
    ev = background(600)
    rnd = random.Random(2)
    for t in range(400, 412):   # 12 seconds of chaos
        for _ in range(15):
            ev.append((t + rnd.random(), f"hype{rnd.randint(1, 300)}", rnd.choice(["KEKW", "LMAO", "NO WAY", "OMEGALUL"])))
    moments = simulate(ev, 600)
    assert len(moments) == 1
    assert 400 <= moments[0].peak_time <= 420
    assert moments[0].reason.startswith("chat spike")


def test_clip_it_votes_force_a_clip():
    ev = background(300) + [(200, "a", "CLIP IT"), (203, "b", "clip that"), (206, "c", "clip")]
    moments = simulate(ev, 300)
    assert any(m.reason.endswith("clip") or "clip requests" in m.reason for m in moments)


def test_cooldown_prevents_duplicate_clips():
    ev = background(600)
    for t in list(range(300, 306)) + list(range(320, 326)):
        for k in range(20):
            ev.append((t + k / 20, f"h{k}{t}", "LUL"))
    assert len(simulate(ev, 600, cooldown=45)) == 1


def test_parse_privmsg():
    line = "@badge-info=;display-name=CoolGuy;emotes= :coolguy!coolguy@coolguy.tmi.twitch.tv PRIVMSG #xqc :KEKW no way"
    assert parse_privmsg(line) == ("CoolGuy", "xqc", "KEKW no way")
    assert parse_privmsg(":tmi.twitch.tv 001 justinfan1 :Welcome") is None


def test_cut_and_vertical(tmp_path: Path):
    """Fake a recorded buffer of three 10 s segments, then cut 12 s across two of them."""
    t0 = time.mktime(time.strptime("20261119-200000", FMT))
    segs = []
    for i in range(3):
        start = t0 + 10 * i
        p = tmp_path / (time.strftime(FMT, time.localtime(start)) + ".ts")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", "10", "-c:v", "libx264", "-c:a", "aac",
                        str(p)], check=True)
        segs.append((start, start + 10, p))
    out = tmp_path / "clip"
    h = cut_from_segments(segs[0:2], t0 + 4, t0 + 16, out)
    srt = out / "captions.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nNO WAY HE DID THAT\n\n", encoding="utf-8")
    v = make_vertical(h, "blur", srt)
    probe = lambda f, e: subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", e,
                                         "-of", "csv=p=0", str(f)], capture_output=True, text=True).stdout.strip()
    assert abs(float(probe(h, "format=duration")) - 12) < 0.5
    assert probe(v, "stream=width,height") == "1080,1920"
    has_audio = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_name",
                                "-of", "csv=p=0", str(v)], capture_output=True, text=True).stdout.strip()
    assert has_audio == "aac"


def test_viral_edit(tmp_path: Path):
    from afkclipper.editor import build_ass, render
    words = [(0.5 + i * 0.4, 0.85 + i * 0.4, w) for i, w in enumerate("no way they did that 💀 bro".split())]
    ass = build_ass(tmp_path / "e.ass", duration=10, words=words, hook="Worst heist ever 💀", highlights=["way"],
                    credit="twitch.tv/x", cta="follow")
    txt = ass.read_text(encoding="utf-8")
    assert "WORST HEIST EVER" in txt and "💀" not in txt and "twitch.tv/x" in txt and "FOLLOW" in txt
    assert txt.count("Style: Cap") == 1 and txt.count(",Cap,") == 6   # one event per spoken word
    src = tmp_path / "horizontal.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=220", "-t", "6", "-c:v", "libx264", "-c:a", "aac", str(src)],
                   check=True)
    for layout in ("blur", "crop", "split"):
        out = render(src, words=words, hook="test", action_time=2, layout=layout, facecam=[0.7, 0.7, 0.3, 0.3])
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0",
                            str(out)], capture_output=True, text=True).stdout.split()
        assert "1080,1920" in r
    assert not (tmp_path / "_fonts").exists()


def test_discover_ranks_and_filters():
    import io, json
    from afkclipper.discover import TwitchAPI, pick_channels

    def fake_open(req, timeout=0):
        url = req.full_url
        if "oauth2/token" in url:
            body = {"access_token": "t", "expires_in": 5000}
        elif "/games" in url:
            body = {"data": [{"id": "123", "name": "Grand Theft Auto VI"}]}
        else:
            assert "game_id=123" in url and "language=en" in url
            body = {"data": [
                {"user_login": "Big", "user_name": "Big", "viewer_count": 90000, "game_name": "GTA VI", "language": "en"},
                {"user_login": "banned", "user_name": "banned", "viewer_count": 50000, "game_name": "GTA VI", "language": "en"},
                {"user_login": "mid", "user_name": "Mid", "viewer_count": 4000, "game_name": "GTA VI", "language": "en"},
                {"user_login": "tiny", "user_name": "tiny", "viewer_count": 20, "game_name": "GTA VI", "language": "en"},
            ], "pagination": {"cursor": "x"}}
        return io.BytesIO(json.dumps(body).encode())

    api = TwitchAPI("id", "secret", opener=fake_open)
    cfg = {"channels": ["myfav"], "discover": {"games": ["Grand Theft Auto VI"], "languages": ["en"],
           "min_viewers": 1000, "radar_channels": 5, "never": ["banned"], "only": []}}
    picked, live = pick_channels(cfg, api)
    assert [s.login for s in live] == ["big", "banned", "mid"]      # stopped paging below 1000 viewers
    assert picked == ["myfav", "big", "mid"]


def test_heat_finds_the_chat_with_new_people_flooding_in():
    from afkclipper.radar import ChannelChat
    calm, surging = ChannelChat(HypeScorer()), ChannelChat(HypeScorer())
    rnd = random.Random(3)
    for t in range(400):
        for _ in range(3):       # same 40 regulars chatting in both
            calm.add(t, f"reg{rnd.randint(1, 40)}", "hi")
            surging.add(t, f"reg{rnd.randint(1, 40)}", "hi")
        if t >= 340:             # last minute: lots of brand-new chatters in one chat
            for k in range(6):
                surging.add(t, f"new{t}_{k}", "what just happened")
        calm.tick(t)
        surging.tick(t)
    assert surging.heat > 5 > abs(calm.heat)


def test_choose_recording_prefers_hot_and_avoids_flapping():
    from afkclipper.radar import choose_recording
    heat = {"a": 1.0, "b": 8.0, "c": 3.0, "pin": -1.0}
    assert set(choose_recording(heat, {}, 3, ["pin"], now=0)) == {"pin", "b", "c"}
    rec = {"a": 0.0, "c": 0.0}
    # "b" is much hotter than "a", but "a" only just started recording: keep it
    assert set(choose_recording(heat, rec, 2, [], now=60)) == {"a", "c"}
    # after 5 minutes the hotter channel takes the coolest slot
    assert set(choose_recording(heat, rec, 2, [], now=400)) == {"b", "c"}
    # slightly hotter is not enough to swap
    assert set(choose_recording({"a": 3.0, "c": 3.2, "b": 4.0}, rec, 2, [], now=400)) == {"a", "c"}


def test_vod_chat_pages_by_time():
    import io, json
    from afkclipper.vodchat import iter_chat
    pages = {0: [(0, "a", "hi"), (5, "b", "yo"), (9, "c", "KEKW")], 9: [(9, "c", "KEKW"), (12, "d", "LUL")]}
    calls = []

    def fake_open(req, timeout=0):
        body = json.loads(req.data)[0]
        off = body["variables"]["contentOffsetSeconds"]
        calls.append(off)
        rows = pages.get(off, [])
        edges = [{"node": {"id": f"{t}{u}", "contentOffsetSeconds": t, "commenter": {"displayName": u},
                           "message": {"fragments": [{"text": m}]}}} for t, u, m in rows]
        resp = [{"data": {"video": {"comments": {"edges": edges, "pageInfo": {"hasNextPage": off == 0}}}}}]
        return io.BytesIO(json.dumps(resp).encode())

    out = list(iter_chat("https://www.twitch.tv/videos/2929881837", opener=fake_open))
    assert [(m["time_in_seconds"], m["author"]["name"]) for m in out] == [(0, "a"), (5, "b"), (9, "c"), (12, "d")]
    assert calls == [0, 9]


def test_review_lists_and_marks_clips(tmp_path: Path):
    import json
    from afkclipper.review import find_clips, set_status
    d = tmp_path / "clix" / "2026-11-16_18-00-00"
    d.mkdir(parents=True)
    (d / "vertical.mp4").write_bytes(b"x")
    (d / "meta.json").write_text(json.dumps({"channel": "clix", "score": 5, "ai": {"title": "T", "caption": "C"}}))
    clips = find_clips(tmp_path)
    assert [(c["channel"], c["status"], c["title"]) for c in clips] == [("clix", "new", "T")]
    assert set_status(tmp_path, "clix/2026-11-16_18-00-00", "kept")
    assert find_clips(tmp_path)[0]["status"] == "kept"
    assert not set_status(tmp_path, "../../etc", "kept")
    assert not set_status(tmp_path, "clix/2026-11-16_18-00-00", "bogus")


def test_streamer_context_is_researched_once_and_cached(tmp_path: Path):
    from types import SimpleNamespace as NS
    from afkclipper.context import as_prompt, get_context
    calls = []

    class FakeMessages:
        def create(self, **kw):
            calls.append(kw)
            if len(calls) == 1:     # first turn pauses mid web search
                return NS(stop_reason="pause_turn", content=[NS(type="server_tool_use")])
            return NS(stop_reason="end_turn", content=[NS(type="text", text='Found it: {"summary": "Clix is a Fortnite pro",'
                      ' "recent": ["Nov 10: won a cash cup"], "running_jokes": ["the 200 pump"], "pronouns": "he",'
                      ' "avoid": []}')])

    client = NS(beta=NS(messages=FakeMessages()))
    ctx = get_context("clix", tmp_path, "claude-opus-5-5", "Fortnite", client=client, now=1000)
    assert ctx["summary"].startswith("Clix") and len(calls) == 2
    assert calls[0]["tools"][0]["type"] == "web_search_20260209"
    assert calls[1]["messages"][1]["role"] == "assistant"          # resumed the paused turn
    assert get_context("clix", tmp_path, "claude-opus-5-5", client=client, now=1000 + 3600) == ctx
    assert len(calls) == 2                                          # cached, no new search
    get_context("clix", tmp_path, "claude-opus-5-5", client=client, now=1000 + 7 * 3600)
    assert len(calls) == 3                                          # expired after 6 hours
    p = as_prompt(ctx)
    assert "won a cash cup" in p and "200 pump" in p and "Pronouns: he" in p


def test_clip_length_follows_the_hype():
    from afkclipper.main import DEFAULTS, clip_range
    from afkclipper.scoring import Moment
    c = DEFAULTS["clip"]
    short = clip_range(c, Moment(1000, 5, "x", onset=998), warm=[996, 997, 998, 1000, 1002])
    assert short == (970, 1009)                            # 30 s before the peak, 7 after
    long_ = clip_range(c, Moment(1000, 5, "x", onset=990), warm=list(range(985, 1050, 3)))
    assert long_[0] == 970 and long_[1] == 1055            # chat stayed hyped until 1048
    capped = clip_range(c, Moment(1000, 5, "x", onset=990), warm=list(range(900, 1200, 2)))
    assert capped[1] - capped[0] == c["max_seconds"] and capped[0] <= 1000 <= capped[1]


def test_loudness_watch_flags_a_scream():
    from afkclipper.audio import LoudnessWatch
    w = LoudnessWatch(cooldown=45)
    rnd = random.Random(4)
    hits = []
    for i in range(400):
        t = i * 0.5
        db = -30 + rnd.uniform(-2, 2)
        if 150 <= t < 152:
            db = -12                                       # streamer yells for 2 s
        h = w.add(t, db)
        if h:
            hits.append(h)
    assert len(hits) == 1 and hits[0][0] == 150 and hits[0][2] > 15


def test_tighten_cuts_dead_air_but_not_the_action():
    from afkclipper.tighten import plan, remap
    # 30 s clip, 0.5 s steps: quiet+still from 2-6 s (lead-in) and 14-20 s, action at 24 s
    audio, move = [], []
    for i in range(60):
        t = i * 0.5
        dead = t < 2 or 14 <= t < 20
        audio.append(-50 if dead else -25)
        move.append(0.1 if dead else 3.0)
    keep = plan(audio, move, 30.0, action=24.0)
    assert keep[0][0] >= 1.5                               # opens on activity
    assert all(not (s < 17 < e) for s, e in keep)          # dead stretch removed
    assert any(s <= 24 <= e for s, e in keep)              # action kept
    assert remap(24.0, keep) < 24.0 - 5


def test_trim_from_review_page_rerenders(tmp_path: Path):
    import json
    from afkclipper.main import DEFAULTS, retrim
    from afkclipper.review import find_clips
    cfg = json.loads(json.dumps(DEFAULTS))
    cfg["clip"]["captions"] = False
    cfg["edit"]["speed_up"] = 0          # this test checks the trimmed length, so no speed-ups
    folder = tmp_path / "x" / "2026-11-16_18-00-00"
    folder.mkdir(parents=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=330", "-t", "40", "-c:v", "libx264", "-c:a", "aac",
                    str(folder / "source.mp4")], check=True)
    (folder / "meta.json").write_text(json.dumps({"channel": "x", "source": "source.mp4", "source_start": 10,
                                                  "source_end": 25, "peak_in_source": 20, "action_in_source": 16,
                                                  "hook": "TEST", "credit": "twitch.tv/x"}))
    retrim(cfg, folder, 5, 33)
    meta = json.loads((folder / "meta.json").read_text())
    assert meta["trim"] == "done" and meta["source_start"] == 5 and meta["source_end"] == 33
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                            str(folder / "vertical.mp4")], capture_output=True, text=True).stdout
    assert abs(float(probe) - 28) < 1
    c = find_clips(tmp_path)[0]
    assert c["source"] == "source.mp4" and c["length"] == meta["length"]


def test_keeps_the_cause_before_the_reaction():
    """Snipe at 10 s, streamer stares silently at the camera 11-16 s, then screams at 17 s.
    The silent stare is part of the story, so it must not be cut as dead air."""
    from afkclipper.tighten import find_trigger, plan
    audio, move = [], []
    for i in range(60):
        t = i * 0.5
        a, m = -28, 2.0                    # normal gameplay
        if t == 10:
            a, m = -20, 9.0                # the snipe: sudden flash and bang
        elif 11 <= t < 17:
            a, m = -50, 0.1                # dead silent stare
        elif 17 <= t < 19:
            a, m = -10, 4.0                # the reaction
        audio.append(a)
        move.append(m)
    trig = find_trigger(audio, move, 17 - 15, 17 - 0.5)
    assert trig == 10
    keep = plan(audio, move, 30.0, action=17.0, protect=(trig - 4, 17 + 3))
    assert any(s <= 10 and 17 <= e for s, e in keep)        # snipe -> stare -> reaction kept in one piece


def test_ai_review_watches_frames_and_trims_safely(tmp_path: Path):
    from types import SimpleNamespace as NS
    from afkclipper.extras import claude_review
    from afkclipper.main import ai_trim
    src = tmp_path / "h.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30",
                    "-t", "20", "-c:v", "libx264", str(src)], check=True)
    seen = {}

    class FakeMessages:
        def create(self, **kw):
            seen.update(kw)
            return NS(stop_reason="end_turn", content=[NS(type="text", text='{"what_happens": "x", "score": 8, '
                      '"keep": true, "hooks": ["A", "B", "C"], "hook": "HE FORGOT FALL DAMAGE", "highlight_words": [], '
                      '"title": "t", "caption": "c", "start_at": 6, "end_at": 18, "why": "y"}')])

    r = claude_review("clix", ["a: KEKW"], "", "claude-opus-5-5", video=src, words=[(1.0, 1.5, "no"), (1.5, 2, "way")],
                      action=12, trigger=9, duration=20, client=NS(messages=FakeMessages()))
    content = seen["messages"][0]["content"]
    assert r["hook"] == "HE FORGOT FALL DAMAGE" and r["saw_frames"] >= 8
    assert sum(c["type"] == "image" for c in content) == r["saw_frames"]
    assert "[1s] no way" in content[-1]["text"] and "about 9s" in content[-1]["text"]
    assert ai_trim(r, 20, action=12, trigger=9) == (6, 18)
    # a suggestion that would cut off the cause or the reaction is pulled back
    assert ai_trim({"start_at": 11, "end_at": 12.5}, 40, action=12, trigger=9) == (7, 15)
    assert ai_trim({"start_at": 1, "end_at": 19.5}, 20, action=12, trigger=9) is None     # nothing worth cutting


def test_hook_without_ai_matches_chat_mood():
    from afkclipper.hooks import fallback_hook
    laugh = [f"u{i}: KEKW" for i in range(5)] + ["x: LMAO he fell"]
    assert fallback_hook("clix", laugh, "chat spike", seed=0) == "CLIX WILL NEVER LIVE THIS DOWN"
    assert fallback_hook("clix", ["a: hi", "b: nice"], "chat spike") is None
    assert "CHAT" not in fallback_hook("clix", ["a: clip it"], "chat asked to clip")
    assert "{" not in fallback_hook("averyveryverylongstreamername123", ["a: W", "b: W", "c: EZ"], "chat spike")


def test_hook_options_emoji_and_music(tmp_path: Path):
    from afkclipper.editor import render
    from afkclipper.hookimg import hook_png, split_emoji
    from afkclipper.hooks import hook_options
    from afkclipper.main import normalize_hooks
    opts = hook_options("clix", ["a: KEKW", "b: LUL", "c: LMAO"], "chat spike")
    assert len(opts) == 3 and len({o["text"] for o in opts}) == 3 and all(o["note"] for o in opts)
    assert split_emoji(opts[0]["text"]) == ("CLIX WILL NEVER LIVE THIS DOWN", ["😭"])
    ai = normalize_hooks({"hook": "A B C", "hooks": [{"text": "A B C 😭", "note": "n"}, {"text": "D E F 💀", "note": "m"},
                                                      {"text": "G H I 🔥", "note": "o"}]})
    assert [o["text"] for o in ai] == ["A B C 😭", "D E F 💀", "G H I 🔥"]
    src = tmp_path / "horizontal.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=220", "-t", "6", "-c:v", "libx264", "-c:a", "aac", str(src)],
                   check=True)
    music = tmp_path / "music"
    music.mkdir()
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=660:duration=2",
                    str(music / "t.wav")], check=True)        # shorter than the clip: must loop, not cut the clip
    out = render(src, hook=opts[0]["text"], action_time=2, music_dir=music)
    d = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
                       capture_output=True, text=True).stdout
    assert abs(float(d) - 6) < 0.3 and not (tmp_path / "hook.png").exists()
    png = hook_png("TEST HOOK 😭", tmp_path / "h.png", Path("fonts/Anton-Regular.ttf"))
    assert png is None or png.stat().st_size > 1000          # None only where no colour emoji font exists


def test_quick_moments_make_short_clips():
    from afkclipper.main import story_cut
    assert story_cut(40, action=30, trigger=24) == (20, 40)       # 4 s of setup before the cause
    assert story_cut(40, action=30, trigger=None) == (20, 40)     # no cause found: 10 s before the reaction
    assert story_cut(40, action=9, trigger=5) is None             # already tight


def test_only_strong_moments_are_kept_without_ai():
    from afkclipper.main import DEFAULTS, weak_reason
    from afkclipper.scoring import Moment
    c = DEFAULTS["clip"]
    assert weak_reason(c, Moment(0, 4.5, "chat spike"), reacted=False)          # mild bump, silent streamer
    assert not weak_reason(c, Moment(0, 4.5, "chat spike"), reacted=True)       # streamer reacted
    assert not weak_reason(c, Moment(0, 12, "chat spike"), reacted=False)       # chat went wild
    assert not weak_reason(c, Moment(0, 4, "chat asked to clip"), reacted=False)
    assert not weak_reason(c, Moment(0, 5, "loud streamer (+14 dB) + chat"), reacted=False)
