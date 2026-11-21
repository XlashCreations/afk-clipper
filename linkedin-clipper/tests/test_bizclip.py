"""Run with: python -m pytest tests (from the linkedin-clipper folder)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bizclip import captions, config, pick, render, timeline  # noqa: E402


def words(text, t=0.0, gap=0.05, pause_after=None, pause=1.5):
    out = []
    for w in text.split():
        out.append({"w": w, "s": round(t, 3), "e": round(t + 0.3, 3)})
        t += 0.3 + gap
        if pause_after and w == pause_after:
            t += pause
    return out


def test_long_pause_is_cut_short_pause_kept():
    ws = words("one two three. four five", pause_after="three.")
    segs = timeline.segments(ws)
    assert len(segs) == 2
    assert timeline.length(segs) < ws[-1]["e"] - ws[0]["s"] - 1.0


def test_fillers_removed_and_words_mapped():
    ws = words("so um this works")
    out = timeline.out_words(ws, timeline.segments(ws))
    assert [w["w"] for w in out] == ["so", "this", "works"]
    assert out[0]["s"] >= 0 and all(a["s"] <= b["s"] for a, b in zip(out, out[1:]))


def test_segments_on_frame_grid():
    for s, e in timeline.segments(words("a b c d e f", t=1.013, pause_after="c")):
        assert abs(s * 30 - round(s * 30)) < 1e-6 and abs(e * 30 - round(e * 30)) < 1e-6


def test_clip_words_snaps_to_sentence_start():
    ws = words("end of last. Big claim here today. Next bit")
    got = timeline.clip_words(ws, ws[3]["s"] - 0.4, ws[6]["e"] + 0.2)
    assert got[0]["w"] == "Big" and got[-1]["w"] == "today."


def clip(**kw):
    c = {"video_id": "v1", "start": 10, "end": 55, "scores": {"hook": 5, "complete": 4, "value": 4, "ending": 5},
         "why": "", "headline": "h", "hook_text": "h", "keywords": [], "takeaway": "t", "post": "p", "hashtags": []}
    c.update(kw)
    return c


def test_rubric_bar(tmp_path, monkeypatch):
    monkeypatch.setattr("bizclip.history.FILE", tmp_path / "h.json")
    cfg = config.load()
    weak = clip(start=100, end=150, scores={"hook": 5, "complete": 5, "value": 3, "ending": 5})
    short = clip(start=200, end=205)
    good = clip()
    overlap = clip(start=20, end=60)
    kept, notes = pick.check({"clips": [weak, short, good, overlap]}, cfg, [{"id": "v1"}])
    assert kept == [good]
    assert len(notes) == 3


def test_piecewise_expression():
    assert render.piecewise([(0.0, 10), (2.0, 10), (3.5, 20)]) == "if(lt(t,3.500),10,20)"
    assert render.piecewise([(0.0, 5)]) == "5"


def test_captions_highlight_and_keywords():
    ass = captions.build(words("we made $5 million"), 2.0, config.load(), {"keywords": ["million"], "headline": "x"},
                         render.LAYOUTS["framed"])
    assert "$5" in ass.upper() and "Dialogue" in ass
