"""Find who is live right now in a game category on Twitch, biggest first.

Uses Twitch's official API (Helix). It needs a free Client ID and Client Secret:
  1. Go to https://dev.twitch.tv/console/apps and log in with any Twitch account
  2. "Register Your Application": any name, OAuth Redirect URL http://localhost, category "Other",
     client type "Confidential"
  3. Copy the Client ID, click "New Secret" and copy the secret
  4. Set them as environment variables TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET
     (or put them in config.toml under [discover])
"""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass

log = logging.getLogger("discover")
API = "https://api.twitch.tv/helix"


@dataclass
class LiveStream:
    login: str
    name: str
    viewers: int
    game: str
    title: str
    language: str
    started_at: str


class TwitchAPI:
    def __init__(self, client_id: str, client_secret: str, opener=urllib.request.urlopen):
        if not client_id or not client_secret:
            raise ValueError("Twitch Client ID and Secret are needed for discovery (see README, 'Find streamers')")
        self.client_id, self.client_secret, self._open = client_id, client_secret, opener
        self._token, self._token_exp = "", 0.0
        self._game_ids: dict[str, str] = {}

    def _token_now(self) -> str:
        if time.time() > self._token_exp - 300:
            data = urllib.parse.urlencode({"client_id": self.client_id, "client_secret": self.client_secret,
                                           "grant_type": "client_credentials"}).encode()
            with self._open(urllib.request.Request("https://id.twitch.tv/oauth2/token", data=data), timeout=20) as r:
                tok = json.load(r)
            self._token, self._token_exp = tok["access_token"], time.time() + tok.get("expires_in", 3600)
        return self._token

    def get(self, path: str, params: list[tuple[str, str]]) -> dict:
        url = f"{API}/{path}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"Client-Id": self.client_id,
                                                   "Authorization": f"Bearer {self._token_now()}"})
        with self._open(req, timeout=20) as r:
            return json.load(r)

    def game_ids(self, names: list[str]) -> dict[str, str]:
        missing = [n for n in names if n not in self._game_ids]
        if missing:
            data = self.get("games", [("name", n) for n in missing]).get("data", [])
            found = {g["name"].lower(): g["id"] for g in data}
            for n in missing:
                if n.lower() in found:
                    self._game_ids[n] = found[n.lower()]
                else:
                    log.warning("Twitch has no category named %r (check the exact name on twitch.tv)", n)
        return {n: self._game_ids[n] for n in names if n in self._game_ids}

    def live_in_games(self, game_names: list[str], languages: list[str] = (), min_viewers: int = 0,
                      limit: int = 100) -> list[LiveStream]:
        """Live streams in these categories, most viewers first. Twitch already sorts by viewers,
        so we stop paging as soon as streams drop below min_viewers."""
        ids = list(self.game_ids(game_names).values())
        if not ids:
            return []
        out, cursor = [], None
        while len(out) < limit:
            params = [("game_id", i) for i in ids] + [("first", "100"), ("type", "live")]
            params += [("language", l) for l in languages]
            if cursor:
                params.append(("after", cursor))
            page = self.get("streams", params)
            data = page.get("data", [])
            for s in data:
                if s["viewer_count"] < min_viewers:
                    return sorted(out, key=lambda x: -x.viewers)[:limit]
                out.append(LiveStream(s["user_login"].lower(), s["user_name"], s["viewer_count"], s["game_name"],
                                      s.get("title", ""), s.get("language", ""), s.get("started_at", "")))
            cursor = page.get("pagination", {}).get("cursor")
            if not cursor or not data:
                break
        return sorted(out, key=lambda x: -x.viewers)[:limit]


def from_config(cfg: dict) -> TwitchAPI:
    d = cfg["discover"]
    return TwitchAPI(d.get("client_id") or os.environ.get("TWITCH_CLIENT_ID", ""),
                     d.get("client_secret") or os.environ.get("TWITCH_CLIENT_SECRET", ""))


def pick_channels(cfg: dict, api: TwitchAPI) -> tuple[list[str], list[LiveStream]]:
    """Channels for the chat radar: always-list first, then the biggest live streamers, minus the never-list."""
    d = cfg["discover"]
    never = {c.lower() for c in d.get("never", [])}
    always = [c.lower() for c in cfg.get("channels", []) if c.strip() and c.lower() not in never]
    allowed = {c.lower() for c in d.get("only", [])}
    live = api.live_in_games(d["games"], d.get("languages", []), d["min_viewers"], limit=max(100, d["radar_channels"]))
    picked = list(always)
    for s in live:
        if len(picked) >= d["radar_channels"] + len(always):
            break
        if s.login in never or s.login in picked or (allowed and s.login not in allowed):
            continue
        picked.append(s.login)
    return picked, live
