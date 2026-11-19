"""Read Twitch chat anonymously (no account, no OAuth) over Twitch's public IRC."""
from __future__ import annotations

import logging
import random
import socket
import ssl
import threading
import time
from typing import Callable

HOST, PORT = "irc.chat.twitch.tv", 6697


def parse_privmsg(line: str):
    """Return (user, channel, text) for a PRIVMSG line, else None."""
    tags = {}
    if line.startswith("@"):
        raw_tags, _, line = line[1:].partition(" ")
        for kv in raw_tags.split(";"):
            k, _, v = kv.partition("=")
            tags[k] = v
    if not line.startswith(":"):
        return None
    prefix, _, rest = line[1:].partition(" ")
    if not rest.startswith("PRIVMSG "):
        return None
    _, _, rest = rest.partition(" ")
    channel, _, text = rest.partition(" :")
    user = tags.get("display-name") or prefix.split("!", 1)[0]
    return user, channel.lstrip("#"), text


class TwitchChat(threading.Thread):
    def __init__(self, channel: str, on_message: Callable[[float, str, str], None], stop: threading.Event):
        super().__init__(daemon=True, name=f"chat-{channel}")
        self.channel = channel.lower()
        self.on_message = on_message
        self.stop = stop
        self.log = logging.getLogger(f"chat.{self.channel}")

    def run(self):
        backoff = 2
        while not self.stop.is_set():
            try:
                self._session()
                backoff = 2
            except Exception as e:  # network blips, Twitch restarts, etc.
                self.log.warning("chat disconnected (%s); reconnecting in %ss", e, backoff)
            if self.stop.wait(backoff):
                return
            backoff = min(backoff * 2, 60)

    def _session(self):
        ctx = ssl.create_default_context()
        with socket.create_connection((HOST, PORT), timeout=30) as raw, ctx.wrap_socket(raw, server_hostname=HOST) as s:
            s.settimeout(330)  # Twitch PINGs about every 5 minutes
            nick = f"justinfan{random.randint(10000, 99999)}"
            for cmd in ("CAP REQ :twitch.tv/tags", "PASS SCHMOOPIIE", f"NICK {nick}", f"JOIN #{self.channel}"):
                s.sendall((cmd + "\r\n").encode())
            self.log.info("connected to #%s chat", self.channel)
            buf = b""
            while not self.stop.is_set():
                data = s.recv(65536)
                if not data:
                    raise ConnectionError("server closed connection")
                buf += data
                *lines, buf = buf.split(b"\r\n")
                for raw_line in lines:
                    line = raw_line.decode("utf-8", "replace")
                    if line.startswith("PING"):
                        s.sendall(("PONG" + line[4:] + "\r\n").encode())
                    elif line.startswith(":tmi.twitch.tv RECONNECT"):
                        raise ConnectionError("server asked to reconnect")
                    else:
                        parsed = parse_privmsg(line)
                        if parsed:
                            self.on_message(time.time(), parsed[0], parsed[2])


class MultiChat(threading.Thread):
    """One anonymous connection that reads many channels' chats at once.
    Call set_channels() any time; joins are throttled to stay inside Twitch's limits."""

    JOINS_PER_10S = 15

    def __init__(self, on_message: Callable[[str, float, str, str], None], stop: threading.Event):
        super().__init__(daemon=True, name="chat-radar")
        self.on_message, self.stop = on_message, stop
        self.log = logging.getLogger("chat")
        self._want: set[str] = set()
        self._lock = threading.Lock()

    def set_channels(self, channels):
        with self._lock:
            self._want = {c.lower() for c in channels}

    def run(self):
        backoff = 2
        while not self.stop.is_set():
            try:
                self._session()
                backoff = 2
            except Exception as e:
                self.log.warning("chat disconnected (%s); reconnecting in %ss", e, backoff)
            if self.stop.wait(backoff):
                return
            backoff = min(backoff * 2, 60)

    def _session(self):
        ctx = ssl.create_default_context()
        with socket.create_connection((HOST, PORT), timeout=30) as raw, ctx.wrap_socket(raw, server_hostname=HOST) as s:
            s.settimeout(1)
            for cmd in ("CAP REQ :twitch.tv/tags", "PASS SCHMOOPIIE", f"NICK justinfan{random.randint(10000, 99999)}"):
                s.sendall((cmd + "\r\n").encode())
            joined: set[str] = set()
            join_times: list[float] = []
            buf, last_data = b"", time.time()
            while not self.stop.is_set():
                with self._lock:
                    want = set(self._want)
                for ch in joined - want:
                    s.sendall(f"PART #{ch}\r\n".encode())
                    joined.discard(ch)
                now = time.time()
                join_times = [t for t in join_times if now - t < 10]
                for ch in sorted(want - joined):
                    if len(join_times) >= self.JOINS_PER_10S:
                        break
                    s.sendall(f"JOIN #{ch}\r\n".encode())
                    joined.add(ch)
                    join_times.append(now)
                try:
                    data = s.recv(65536)
                except (socket.timeout, TimeoutError):
                    if time.time() - last_data > 360:
                        raise ConnectionError("no data for 6 minutes")
                    continue
                if not data:
                    raise ConnectionError("server closed connection")
                last_data = time.time()
                buf += data
                *lines, buf = buf.split(b"\r\n")
                for raw_line in lines:
                    line = raw_line.decode("utf-8", "replace")
                    if line.startswith("PING"):
                        s.sendall(("PONG" + line[4:] + "\r\n").encode())
                    elif line.startswith(":tmi.twitch.tv RECONNECT"):
                        raise ConnectionError("server asked to reconnect")
                    else:
                        p = parse_privmsg(line)
                        if p:
                            self.on_message(p[1].lower(), time.time(), p[0], p[2])
