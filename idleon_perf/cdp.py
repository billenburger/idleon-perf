"""Minimal stdlib Chrome DevTools Protocol client.

The game runs on Electron 11; launched with ``--remote-debugging-port`` it exposes CDP on
localhost. No third-party websocket package is needed: the handshake and framing below are
the small subset of RFC 6455 a CDP client uses (text frames, client-side masking, fragments).
"""
from __future__ import annotations

import base64
import collections
import json
import os
import socket
import struct
import time
import urllib.request


# Everything idleon-perf connects to is on this PC. The DevTools addresses come from the game's
# own /json answers, so CDP() checks them too rather than trusting them.
LOOPBACK = ("127.0.0.1", "localhost", "[::1]")


def list_targets(port: int, timeout: float = 2.0) -> list[dict]:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=timeout) as r:
        return json.load(r)


def page_ws_url(port: int) -> str | None:
    try:
        targets = list_targets(port)
    except OSError:
        return None
    for t in targets:
        if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
            return t["webSocketDebuggerUrl"]
    return None


def browser_ws_url(port: int) -> str | None:
    """The browser target's websocket (SystemInfo, Target domains), or None if it's not up."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2.0) as r:
            return json.load(r).get("webSocketDebuggerUrl")
    except OSError:
        return None


def renderer_pids(port: int) -> list[int]:
    """PIDs of the browser's renderer processes (the game page lives in one)."""
    url = browser_ws_url(port)
    if not url:
        return []
    c = CDP(url, timeout=5.0)
    try:
        info = c.call("SystemInfo.getProcessInfo")["processInfo"]
    finally:
        c.close()
    return [p["id"] for p in info if p.get("type") == "renderer"]


def encode_frame(payload: bytes, mask: bytes) -> bytes:
    """Encode one masked, final text frame (clients must mask, RFC 6455 5.3)."""
    n = len(payload)
    head = bytearray([0x81])
    if n < 126:
        head.append(0x80 | n)
    elif n < 1 << 16:
        head.append(0x80 | 126)
        head += struct.pack(">H", n)
    else:
        head.append(0x80 | 127)
        head += struct.pack(">Q", n)
    masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    return bytes(head) + mask + masked


def decode_frame(buf: bytes) -> tuple[tuple[int, bool, bytes] | None, bytes]:
    """Split one frame off ``buf``: ((opcode, fin, payload), rest), or (None, buf) if the
    frame isn't complete yet."""
    if len(buf) < 2:
        return None, buf
    b1, b2 = buf[0], buf[1]
    n, off = b2 & 0x7F, 2
    if n == 126:
        if len(buf) < 4:
            return None, buf
        n, off = struct.unpack(">H", buf[2:4])[0], 4
    elif n == 127:
        if len(buf) < 10:
            return None, buf
        n, off = struct.unpack(">Q", buf[2:10])[0], 10
    mask = None
    if b2 & 0x80:  # server frames are never masked; tolerate it anyway
        if len(buf) < off + 4:
            return None, buf
        mask, off = buf[off:off + 4], off + 4
    if len(buf) < off + n:
        return None, buf
    payload = buf[off:off + n]
    if mask:
        payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    return (b1 & 0x0F, bool(b1 & 0x80), payload), buf[off + n:]


class CDPError(RuntimeError):
    pass


class CDP:
    """One websocket session to a page target. Events are buffered, so a ``call`` never
    swallows an event another caller is waiting for (see ``wait_event``)."""

    def __init__(self, ws_url: str, timeout: float = 30.0):
        if not ws_url.startswith("ws://"):
            raise CDPError(f"not a DevTools websocket address: {ws_url!r}")
        hostport, path = ws_url[5:].split("/", 1)
        host, port = hostport.rsplit(":", 1)
        if host not in LOOPBACK:
            raise CDPError(f"refusing to connect to {host}: idleon-perf only talks to this PC")
        self.sock = socket.create_connection((host, int(port)), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\n"
             f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
             "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise CDPError("connection closed during handshake")
            buf += chunk
        status, self._buf = buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in status.split(b"\r\n")[0]:
            raise CDPError(f"handshake failed: {status[:200]!r}")
        self._id = 0
        self._partial = b""
        self.events: collections.deque[dict] = collections.deque(maxlen=10_000)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def _read_message(self) -> dict:
        while True:
            frame, self._buf = decode_frame(self._buf)
            if frame is not None:
                opcode, fin, payload = frame
                if opcode == 0x8:
                    raise CDPError("websocket closed by the game")
                if opcode in (0x9, 0xA):  # ping/pong: CDP doesn't use them
                    continue
                self._partial += payload
                if fin:
                    msg, self._partial = self._partial, b""
                    return json.loads(msg)
                continue
            chunk = self.sock.recv(1 << 20)
            if not chunk:
                raise CDPError("websocket closed by the game")
            self._buf += chunk

    def send(self, method: str, **params) -> int:
        self._id += 1
        data = json.dumps({"id": self._id, "method": method, "params": params}).encode()
        self.sock.sendall(encode_frame(data, os.urandom(4)))
        return self._id

    def call(self, method: str, **params) -> dict:
        mid = self.send(method, **params)
        while True:
            msg = self._read_message()
            if msg.get("id") == mid:
                if "error" in msg:
                    raise CDPError(f"{method}: {msg['error']}")
                return msg.get("result", {})
            if "method" in msg:
                self.events.append(msg)

    def wait_event(self, method: str, timeout: float) -> dict | None:
        deadline = time.monotonic() + timeout
        for i, ev in enumerate(self.events):
            if ev["method"] == method:
                del self.events[i]
                return ev
        self.sock.settimeout(0.5)
        try:
            while time.monotonic() < deadline:
                try:
                    msg = self._read_message()
                except socket.timeout:
                    continue
                if msg.get("method") == method:
                    return msg
                if "method" in msg:
                    self.events.append(msg)
        finally:
            self.sock.settimeout(30.0)
        return None

    def evaluate(self, expression: str, *, await_promise: bool = False):
        r = self.call("Runtime.evaluate", expression=expression, returnByValue=True,
                      awaitPromise=await_promise)
        if "exceptionDetails" in r:
            ex = r["exceptionDetails"]
            raise CDPError(ex.get("exception", {}).get("description") or ex.get("text"))
        return r["result"].get("value")
