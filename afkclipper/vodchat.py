"""Download the chat replay of a past Twitch broadcast.

Uses the same (unofficial) GraphQL API the Twitch website uses to show chat replay, paging by
video time. If Twitch changes it again, this is the one file to update.
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.request

log = logging.getLogger("vodchat")
GQL = "https://gql.twitch.tv/gql"
CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"   # Twitch website's public client id
QUERY_HASH = "b70a3591ff0f4e0313d126c6a1502d79a1c02baebb288227c582044aa76adf6a"   # VideoCommentsByOffsetOrCursor


def video_id(url: str) -> str:
    m = re.search(r"(?:videos/|^)(\d{6,})", url)
    if not m:
        raise ValueError(f"not a Twitch VOD link: {url}")
    return m.group(1)


def _post(body, opener=urllib.request.urlopen, retries=4):
    req = urllib.request.Request(GQL, data=json.dumps(body).encode(), method="POST",
                                 headers={"Client-Id": CLIENT_ID, "Content-Type": "application/json"})
    for attempt in range(retries):
        try:
            with opener(req, timeout=30) as r:
                return json.load(r)
        except Exception as e:
            if attempt == retries - 1:
                raise
            log.warning("chat page failed (%s), retrying", e)
            time.sleep(2 * (attempt + 1))


def _transient(errors) -> bool:
    """Twitch sometimes answers 'service error' / timeouts for a page; those are worth retrying."""
    msgs = " ".join(str(e.get("message", "")) for e in errors).lower()
    return any(w in msgs for w in ("service error", "timeout", "unavailable", "internal"))


def iter_chat(url: str, opener=urllib.request.urlopen, retries=5, skip_seconds=10, max_skips=30,
              sleep=time.sleep):
    """Yields dicts: {"time_in_seconds", "author": {"name"}, "message"} in time order."""
    vid = video_id(url)
    offset, seen, pages, skips, in_a_row = 0, set(), 0, 0, 0
    while True:
        for attempt in range(retries):
            res = _post([{"operationName": "VideoCommentsByOffsetOrCursor",
                          "variables": {"videoID": vid, "contentOffsetSeconds": offset},
                          "extensions": {"persistedQuery": {"version": 1, "sha256Hash": QUERY_HASH}}}], opener)
            page = res[0] if isinstance(res, list) else res
            errors = page.get("errors")
            if not errors or not _transient(errors):
                break
            log.warning("Twitch chat hiccup at %ss (%s), retrying", offset, errors[0].get("message"))
            sleep(2 * (attempt + 1))
        if errors and _transient(errors) and pages and in_a_row >= 3:
            # Twitch answers "service error" past the end of the video: treat a run of failures as the end
            log.warning("Twitch chat keeps failing from %ss on; assuming that's the end of the chat", offset - 3 * skip_seconds)
            return
        if errors and _transient(errors) and skips < max_skips:
            # one spot keeps failing: skip a little ahead rather than losing the whole stream
            skips += 1
            in_a_row += 1
            log.warning("skipping chat at %ss..%ss after repeated Twitch errors", offset, offset + skip_seconds)
            offset += skip_seconds
            continue
        if errors:
            raise RuntimeError(f"Twitch chat API error: {errors}")
        in_a_row = 0
        video = (page.get("data") or {}).get("video")
        if video is None:
            raise RuntimeError("Twitch returned no video. The VOD may be deleted, subscriber-only, or the API changed.")
        comments = video.get("comments") or {}
        edges = comments.get("edges") or []
        new_last = offset
        for e in edges:
            n = e["node"]
            if n["id"] in seen:
                continue
            seen.add(n["id"])
            t = n["contentOffsetSeconds"]
            new_last = max(new_last, t)
            text = "".join(f.get("text", "") for f in (n.get("message") or {}).get("fragments") or [])
            who = (n.get("commenter") or {}).get("displayName") or "?"
            yield {"time_in_seconds": t, "author": {"name": who}, "message": text}
        pages += 1
        if pages % 200 == 0:
            log.info("chat replay: %s read up to %s", vid, time.strftime("%H:%M:%S", time.gmtime(new_last)))
        if not edges or not (comments.get("pageInfo") or {}).get("hasNextPage"):
            return
        # next page starts where this one ended; +1 if a page is all one second, to avoid looping
        offset = new_last if new_last > offset else offset + 1
        if len(seen) > 200000:
            seen = {i for i in list(seen)[-5000:]}
