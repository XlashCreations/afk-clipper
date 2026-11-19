"""Offline tests for the Twitch VOD chat replay pager (no network)."""
import io
import json

import pytest

from afkclipper.vodchat import iter_chat, video_id


def _page(comments, has_next):
    edges = [{"node": {"id": cid, "contentOffsetSeconds": t,
                       "commenter": {"displayName": who},
                       "message": {"fragments": [{"text": txt}]}}} for cid, t, who, txt in comments]
    return [{"data": {"video": {"comments": {"edges": edges, "pageInfo": {"hasNextPage": has_next}}}}}]


def _fake(pages):
    calls = []

    class Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def opener(req, timeout=30):
        body = json.loads(req.data)
        calls.append(body[0]["variables"]["contentOffsetSeconds"])
        return Resp(json.dumps(pages[len(calls) - 1]).encode())
    return opener, calls


def test_video_id():
    assert video_id("https://www.twitch.tv/videos/2929881837") == "2929881837"
    assert video_id("https://www.twitch.tv/videos/2929881837?t=1h2m") == "2929881837"
    with pytest.raises(ValueError):
        video_id("https://www.twitch.tv/clix")


def test_pages_dedupe_and_offsets():
    opener, calls = _fake([
        _page([("a", 0, "x", "hi"), ("b", 5, "y", "W")], True),
        _page([("b", 5, "y", "W"), ("c", 9, "z", "KEKW")], True),   # overlaps previous page
        _page([("c", 9, "z", "KEKW")], True),                       # stuck on one second -> +1
        _page([], False),
    ])
    msgs = list(iter_chat("https://www.twitch.tv/videos/123456789", opener=opener))
    assert [m["message"] for m in msgs] == ["hi", "W", "KEKW"]
    assert msgs[2]["author"]["name"] == "z" and msgs[2]["time_in_seconds"] == 9
    assert calls == [0, 5, 9, 10]


def test_api_error_raises():
    opener, _ = _fake([[{"errors": [{"message": "PersistedQueryNotFound"}]}]])
    with pytest.raises(RuntimeError, match="PersistedQueryNotFound"):
        list(iter_chat("https://www.twitch.tv/videos/123456789", opener=opener))


SERVICE_ERR = [{"errors": [{"message": "service error", "path": ["video", "comments"]}]}]


def test_transient_error_is_retried():
    opener, calls = _fake([SERVICE_ERR, _page([("a", 3, "x", "hi")], False)])
    msgs = list(iter_chat("https://www.twitch.tv/videos/123456789", opener=opener, sleep=lambda s: None))
    assert [m["message"] for m in msgs] == ["hi"] and calls == [0, 0]


def test_stuck_spot_is_skipped():
    opener, calls = _fake([SERVICE_ERR, SERVICE_ERR, _page([("a", 12, "x", "later")], False)])
    msgs = list(iter_chat("https://www.twitch.tv/videos/123456789", opener=opener, retries=2,
                          skip_seconds=10, sleep=lambda s: None))
    assert [m["message"] for m in msgs] == ["later"] and calls == [0, 0, 10]


def test_errors_past_the_end_finish_cleanly():
    """Twitch answers 'service error' past the end of a VOD; that should end the chat, not crash."""
    opener, calls = _fake([_page([("a", 5, "x", "gg")], True)] + [SERVICE_ERR] * 50)
    msgs = list(iter_chat("https://www.twitch.tv/videos/123456789", opener=opener, retries=1,
                          skip_seconds=10, sleep=lambda s: None))
    assert [m["message"] for m in msgs] == ["gg"]
    assert calls == [0, 5, 15, 25, 35]
