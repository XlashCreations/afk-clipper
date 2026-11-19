"""Hook text when there is no AI key: read the mood of chat and name the streamer, so the hook at
least fits this clip instead of being a random stock line. With ANTHROPIC_API_KEY, Claude writes
the hook after watching the clip and this is only the backup."""
from __future__ import annotations

import re
from collections import Counter

MOODS = [   # (name, chat tokens that signal it, hook templates)
    ("clip", (), ["{name} DID NOT SEE THAT COMING", "{name} WAS NOT READY"]),
    ("laugh", ("kekw", "lul", "lulw", "lmao", "lmfao", "icant", "omegalul", "lol", "pepelaugh", "haha", "💀"),
     ["{name} WILL NEVER LIVE THIS DOWN", "{name} WAS NOT READY", "WORST TIMING EVER"]),
    ("win", ("w", "ez", "gg", "clutch", "goat", "gigachad", "lets", "letsgo", "lfg", "lfggg", "cracked", "insane"),
     ["{name} IS ACTUALLY CRACKED", "MASSIVE W FOR {name}", "{name} JUST DID THAT"]),
    ("loss", ("l", "rip", "f", "sadge", "unlucky", "throw", "threw", "choked", "washed", "noooo", "nooo"),
     ["{name} THREW IT ALL AWAY", "HUGE L FOR {name}", "{name} CHOKED SO HARD"]),
    ("shock", ("pog", "pogu", "pogchamp", "poggers", "omg", "holy", "wtf", "noway", "wow", "yooo", "yoo", "what", "bruh"),
     ["{name} DID NOT SEE THAT COMING", "WAIT, WHAT JUST HAPPENED", "THAT SHOULD NOT HAVE WORKED"]),
    ("scared", ("monkas", "monkaw", "d:", "scary", "jumpscare"),
     ["{name} GOT SO SCARED", "{name} JUMPED OUT OF THEIR SEAT"]),
    ("confused", ("?", "??", "???", "huh", "what?", "aware"),
     ["WHAT WAS {name} THINKING", "NOBODY KNOWS WHAT HAPPENED HERE"]),
]


def mood(chat_lines: list[str], reason: str = "") -> str | None:
    if "clip" in reason and "spike" not in reason:
        return "clip"
    votes: Counter = Counter()
    for line in chat_lines:
        text = line.split(": ", 1)[-1].lower()
        toks = set(re.findall(r"[a-z:]+|\?+|💀", text))
        if text.count("?") >= 2:
            toks.add("???")
        for name, cues, _ in MOODS:
            if toks & set(cues):
                votes[name] += 1
    if not votes:
        return None
    best, n = votes.most_common(1)[0]
    return best if n >= 2 else None


def fallback_hook(name: str, chat_lines: list[str], reason: str = "", seed: int = 0) -> str | None:
    """A hook that matches chat's mood, e.g. "CLIX HAD CHAT CRYING". None if chat gives no clear mood."""
    m = mood(chat_lines, reason)
    if m is None:
        if "loud" in reason:
            return f"{name.upper()} WAS NOT READY"[:40]
        return None
    templates = next(t for n, _, t in MOODS if n == m)
    hook = templates[seed % len(templates)].format(name=name.upper())
    if len(hook.split()) > 7 or len(hook) > 38:          # long streamer names: drop the name
        hook = next((t for t in templates if "{name}" not in t), hook.replace(name.upper(), "THEY"))
    return hook

# --- quote hooks: the streamer's own words at the moment beat any template -------------------------
_FILLER = {"I", "A", "THE", "AND", "SO", "LIKE", "UM", "UH", "YEAH", "OH", "OK", "OKAY", "IT", "TO", "YOU",
           "IS", "WAS", "BUT", "THAT", "THIS", "OF", "IN", "ON", "WHAT", "JUST", "BRO", "DUDE", "MY", "ME"}
_BLOCK = re.compile(r"\b(n[i1]gg(a|er)s?|f[a@]gg?(ot)?s?|retard(ed)?s?|tranny|porn|kill (my|your)self|kys|rape[ds]?|pedo(phile)?s?)\b", re.I)
STRONG_QUOTE = re.compile(r"[!?]|\b(SHOT|SHOTS|HIT|KILL\w*|DEAD|DIED|DIE|ONE.?SHOT|BOX\w*|CRACKED|INSANE|CRAZY|"
                          r"HOW|WHY|NO WAY|OH MY|WHAT|LET'?S GO|WIN|WON|LOST|THREW|CLUTCH|SNIPE\w*|HEADSHOT|STORM|"
                          r"F\*+K\w*|NOT DEAD|IMPOSSIBLE|UNREAL|SICK\w*)\b")
PROFANITY = {"FUCK", "FUCKING", "FUCKED", "FUCKIN", "SHIT", "BITCH", "DUMBASS", "ASSHOLE"}


def is_blocked(text: str) -> bool:
    return bool(_BLOCK.search(text or ""))


def censor_word(text: str) -> str:
    from .editor import censor_word as cw
    return cw(text)


def quote_hook(words, action: float | None, lo: float = 3.0, hi: float = 5.0) -> str:
    """The streamer's own words at the action as a quoted hook ('' if nothing clean enough).

    Only whole short phrases (3-7 words, split at punctuation or a pause) count: fragments of
    a longer sentence read as nonsense on screen. Whisper mishears game audio a lot, so the
    rules are strict and the chat hook takes over when no phrase passes."""
    if not words or action is None:
        return ""
    phrases, cur = [], []
    for s, e, t in words:
        if cur and s - cur[-1][1] > 0.6:
            phrases.append(cur)
            cur = []
        cur.append((s, e, t))
        if t.strip().endswith((".", "?", "!", ",")):
            phrases.append(cur)
            cur = []
    if cur:
        phrases.append(cur)
    best, best_score = "", 0.0
    for ph in phrases:
        if not 3 <= len(ph) <= 7:
            continue
        mid = (ph[0][0] + ph[-1][1]) / 2
        if not action - lo <= mid <= action + hi:
            continue
        text = " ".join(re.sub(r"[^\w'’!?]", "", w[2]) for w in ph).strip().upper()
        toks = [re.sub(r"\W", "", t) for t in text.split()]
        content = [t for t in toks if t and t not in _FILLER and len(t) >= 3]
        masked = sum(t in PROFANITY for t in toks)
        if (len(content) < 2 or toks[0] in _FILLER - {"I", "WHAT", "OH"} or len(set(toks)) < len(toks)
                or masked > 1 or is_blocked(text)):
            continue
        score = len(content) + (1.0 if ph[-1][2].strip().endswith(("!", "?")) else 0) - abs(mid - action) * 0.2
        if score > best_score:
            best, best_score = text.rstrip(",."), score
    return f'"{censor_word(best).upper()}"' if best else ""


# --- chat hooks: quote what chat actually typed, instead of "CHAT WENT CRAZY" templates -------------------
_EMOTES = {"kekw", "lul", "lulw", "omegalul", "icant", "pepelaugh", "pog", "pogu", "pogchamp", "poggers", "sadge",
           "monkas", "monkaw", "aware", "copium", "kappa", "pepega", "5head", "ez", "w", "l", "f", "lol", "lmao",
           "lmfao", "xd", "gg", "wtf", "omg", "kek", "bruh", "rip", "ww", "www", "ll", "lll", "o7", "hi", "hii",
           "hiii", "hello", "clip", "clipit", "clip it", "+1", "yo", "yoo", "yooo"}
_CHAT_SKIP = re.compile(r"https?://|www\.|^[!/]|@\w|\b(sub|subs|gift|gifted|prime|raid|bits|follow|giveaway|code)\b", re.I)


def _norm_chat(text: str) -> str:
    text = re.sub(r"(.)\1{3,}", r"\1\1\1", text.strip())            # NOOOOOOOO -> NOOO
    words = [w for w in text.split() if w.lower().strip("!?.,") not in _EMOTES and not re.fullmatch(r"[A-Z][a-z]+[A-Z]\w*", w)]
    return " ".join(words).strip(" ,.")


def chat_quotes(chat_lines: list[str], n: int = 2) -> list[str]:
    """The best real chat messages to quote on screen, e.g. 'HE'S ACTUALLY MAXED'. Prefers what several
    viewers typed; a message only one viewer typed must be specific (an action/emotion word)."""
    groups: dict[str, dict] = {}
    for line in chat_lines or []:
        user, _, text = line.partition(": ")
        if not text:
            user, text = "", line
        if _CHAT_SKIP.search(text) or is_blocked(text):
            continue
        t = _norm_chat(text)
        toks = re.findall(r"[A-Za-z0-9']+", t)
        if not 2 <= len(toks) <= 6 or len(t) > 32 or sum(w.upper() in PROFANITY for w in toks) > 1:
            continue
        if sum(1 for w in toks if w.upper() not in _FILLER and len(w) >= 3) < 1:
            continue
        key = " ".join(w.lower() for w in toks)
        g = groups.setdefault(key, {"text": t, "users": set()})
        g["users"].add(user or line)
    scored = []
    for key, g in groups.items():
        users, text = len(g["users"]), g["text"].upper()
        if users < 2 and not STRONG_QUOTE.search(text):
            continue
        scored.append((users * 2 + (1 if STRONG_QUOTE.search(text) else 0) + min(len(key.split()), 4) * 0.3, text))
    scored.sort(reverse=True)
    return [censor_word(t) for _, t in scored[:n]]


EMOJI = {"clip": "😳", "laugh": "😭", "win": "🔥", "loss": "💀", "shock": "😳", "scared": "😱",
         "confused": "😭", None: "😳"}
NOTES = {"clip": "viewers asked for this clip", "laugh": "chat was laughing", "win": "chat was hyping a big play",
         "loss": "chat was reacting to a fail", "shock": "chat was shocked", "scared": "chat got scared",
         "confused": "chat was confused", None: "generic, add an AI key for specific hooks"}
GENERIC = ["{name} DID NOT EXPECT THIS", "{name} WAS NOT READY", "THAT ESCALATED FAST"]

# Hooks that describe chat reacting (or stock bait) instead of the moment: never used, never accepted from the AI
TEMPLATE = re.compile(r"HAD CHAT|CHAT (WENT|WAS|COULD|COULDN|BEGGED|SAID CLIP|IN SHAMBLES|LOST)|IN SHAMBLES|"
                      r"THIS IS INSANE|LEFT CHAT|THE WHOLE CHAT|CHAT CRYING|WATCH TILL|WAIT FOR IT|NOBODY (SAW|EXPECTED)|"
                      r"NO WAY THIS HAPPENED|COMPLETELY LOST IT", re.I)


def is_template(hook: str) -> bool:
    return bool(TEMPLATE.search(hook or ""))


def key_phrase(hook: str) -> str:
    """The words of a hook without emoji / quotes / CHAT: prefix, for spotting reuse."""
    h = re.sub(r"^CHAT:\s*", "", (hook or "").upper())
    return " ".join(re.findall(r"[A-Z0-9']+", h))


def recent_hooks(root, n: int = 30) -> list[str]:
    """The last n hooks used on clips (newest first)."""
    import json
    from pathlib import Path
    rows = []
    for p in Path(root).glob("**/meta.json"):
        if "dossier" in p.parts:
            continue
        try:
            h = json.loads(p.read_text(encoding="utf-8")).get("hook")
        except (OSError, ValueError):
            continue
        if h:
            rows.append((p.stat().st_mtime, h))
    return [h for _, h in sorted(rows, reverse=True)[:n]]


def hook_options(name: str, chat_lines: list[str], reason: str = "", emoji: bool = True,
                 words=None, action: float | None = None, recent: list[str] | None = None) -> list[dict]:
    """Three hook options without AI, from the moment itself: what chat actually typed most (cleaned up),
    the streamer's own words at the moment, and only then a short neutral line that doesn't mention chat.
    Lines whose key phrase was used in the last 30 hooks are skipped. [{"text", "note"}, ...]"""
    m = mood(chat_lines, reason)
    used = {key_phrase(h) for h in (recent or [])}
    e = (" " + EMOJI[m]) if emoji else ""
    quote = quote_hook(words or [], action)
    chat = [{"text": f'CHAT: "{q}"{e}', "note": "what chat actually typed"}
            for q in chat_quotes(chat_lines, 3) if key_phrase(q) not in used]
    q = [{"text": quote, "note": "the streamer's own words at the moment"}] if quote and key_phrase(quote) not in used else []
    if q and STRONG_QUOTE.search(quote):
        out = q + chat
    else:
        out = chat[:1] + q + chat[1:]
    templates = next((t for n_, _, t in MOODS if n_ == m), [])
    for t in list(templates) + GENERIC:
        if len(out) >= 3:
            break
        text = t.format(name=name.upper())
        if len(text) > 38:
            text = t.format(name="THEY")
        if key_phrase(text) in used or any(key_phrase(o["text"]) == key_phrase(text) for o in out):
            continue
        out.append({"text": text + e, "note": "neutral fallback (no clear chat line)"})
    return out[:3]


def fallback_description(name: str, game: str, chat_lines: list[str], reason: str = "") -> str:
    m = mood(chat_lines, reason)
    what = {"laugh": "had chat laughing", "win": "pulled off a big play", "loss": "had a rough moment",
            "shock": "left chat stunned", "scared": "got a real scare", "confused": "confused everyone",
            "clip": "did something chat begged to have clipped"}.get(m, "had a moment chat went wild for")
    return (f"{name} {what}{' in ' + game if game else ''}. "
            f"Clipped from their live stream: twitch.tv/{name}")
