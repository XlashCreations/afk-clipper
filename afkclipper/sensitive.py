"""Flag clips that are likely not safe to post (nudity / sexual scenes, including in-game ones such as GTA strip
clubs): Shorts, TikTok and Reels remove or age-restrict them.

Code only, from what chat and the streamer say (a picture-only nudity check isn't reliable without a vision
model, so the AI editor, which looks at the frames, flags those too and never picks them).
A flagged clip gets meta["sensitive"] = reason: a red badge on the review page, never an AI pick.
"""
from __future__ import annotations

import re

# chat emotes / slang that show up when the screen is sexual (substrings: emotes are glued to channel prefixes)
CHAT_CUES = re.compile(r"strip|coom|goon|horny|nsfw|nude|naked|boob|titt|\btits?\b|jerk|drool|lap\s?dance|"
                       r"\bdancer\b|thirst|\bnut\b|onlyfans|\bbussy\b|\bpeg\b|kinky|\bsexy\b", re.I)
SPEECH_CUES = re.compile(r"strip\s?club|stripper|lap\s?dance|naked|nude|topless|\bboobs?\b|titties", re.I)


def check(chat_lines=(), transcript: str = "", min_lines: int = 2) -> str:
    """'' if nothing points to sexual content, else a short reason."""
    hits = []
    for line in chat_lines or []:
        text = str(line).split(": ", 1)[-1]
        m = CHAT_CUES.search(text)
        if m:
            hits.append(m.group(0).lower())
    said = SPEECH_CUES.search(transcript or "")
    if said:
        return f"possible sexual content: the streamer says \"{said.group(0).lower()}\""
    if len(hits) >= min_lines:
        return "possible sexual content: chat reacts with " + ", ".join(sorted(set(hits))[:4])
    return ""
