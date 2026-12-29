"""Local loopback WebSocket relay connecting Agentoodle to the user's real Edge/Chrome profile.

Matches ``deploy/edge-extension/background.js`` (MV3 extension using ``chrome.tabs`` and
``chrome.debugger``). Bound strictly to ``127.0.0.1`` with zero external dependencies.

When the extension is connected, ``BrowserController`` uses the user's REAL already-open,
already-logged-in browser tabs (no blank isolated profile, no repeated login walls, no
first-visit location modals). When not connected, ``BrowserController`` falls back seamlessly
to CDP port attach or its managed persistent Playwright context.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import struct
import time
from typing import Any

from agentoodle.web import cdp_browser

logger = logging.getLogger(__name__)

DEFAULT_RELAY_PORT = 9223
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def relay_port() -> int:
    try:
        return int(os.getenv("AGENTOODLE_EXTENSION_RELAY_PORT") or DEFAULT_RELAY_PORT)
    except ValueError:
        return DEFAULT_RELAY_PORT


class _ServerSocket:
    """Minimal RFC 6455 server-side WebSocket connection (loopback only)."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer
        self.closed = False

    async def send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        length = len(payload)
        head = bytearray([0x81])
        if length < 126:
            head.append(length)
        elif length < 65536:
            head.append(126)
            head.extend(struct.pack("!H", length))
        else:
            head.append(127)
            head.extend(struct.pack("!Q", length))
        self.writer.write(bytes(head) + payload)
        await self.writer.drain()

    async def send_pong(self, data: bytes) -> None:
        head = bytearray([0x8A, len(data) & 0x7F])
        self.writer.write(bytes(head) + data)
        await self.writer.drain()

    async def recv_text(self) -> str:
        chunks: list[bytes] = []
        while True:
            hdr = await self.reader.readexactly(2)
            opcode = hdr[0] & 0x0F
            masked = bool(hdr[1] & 0x80)
            length = hdr[1] & 0x7F
            if length == 126:
                length = struct.unpack("!H", await self.reader.readexactly(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", await self.reader.readexactly(8))[0]
            mask = await self.reader.readexactly(4) if masked else b""
            data = await self.reader.readexactly(length) if length else b""
            if masked:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
            if opcode == 0x8:
                self.closed = True
                raise ConnectionError("Extension relay disconnected")
            if opcode == 0x9:
                await self.send_pong(data)
                continue
            if opcode == 0xA:
                continue
            chunks.append(data)
            if opcode in (0x1, 0x0):
                raw = b"".join(chunks)
                try:
                    return raw.decode("utf-8")
                except UnicodeDecodeError:
                    continue

    async def close(self) -> None:
        self.closed = True
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except Exception:
            pass


class ExtensionRelay:
    """Loopback WebSocket hub bridging ``BrowserController`` <-> ``deploy/edge-extension``."""

    def __init__(self, port: int | None = None) -> None:
        self.port = int(port or relay_port())
        self._server: asyncio.AbstractServer | None = None
        self._client: _ServerSocket | None = None
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._next_id = 0
        self._active_tab_id: int | None = None

    @property
    def is_connected(self) -> bool:
        return self._client is not None and not self._client.closed

    @property
    def active_tab_id(self) -> int | None:
        return self._active_tab_id

    async def start(self) -> None:
        if self._server is not None:
            return
        self._server = await asyncio.start_server(self._handle_conn, host="127.0.0.1", port=self.port)
        logger.info("Extension relay listening on ws://127.0.0.1:%d", self.port)

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass
            self._server = None
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError("Relay stopped"))
        self._pending.clear()

    async def _handle_conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        if peer and str(peer[0]) not in {"127.0.0.1", "::1"}:
            writer.close()
            return
        try:
            header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
            lines = header.decode("latin-1", errors="replace").split("\r\n")
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            ws_key = headers.get("sec-websocket-key")
            if not ws_key:
                writer.close()
                return
            accept = base64.b64encode(hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
            resp = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            )
            writer.write(resp.encode("ascii"))
            await writer.drain()
        except Exception:
            try:
                writer.close()
            except Exception:
                pass
            return

        sock = _ServerSocket(reader, writer)
        old = self._client
        self._client = sock
        if old is not None and not old.closed:
            await old.close()
        logger.info("Edge/Chrome extension relay client connected")
        try:
            while not sock.closed:
                raw = await sock.recv_text()
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                cid = msg.get("id")
                fut = self._pending.pop(cid, None) if isinstance(cid, int) else None
                if fut is not None and not fut.done():
                    fut.set_result(msg)
        except Exception:
            pass
        finally:
            if self._client is sock:
                self._client = None
            await sock.close()
            logger.info("Edge/Chrome extension relay client disconnected")

    async def call(self, cmd: str, params: dict[str, Any] | None = None, *, timeout: float = 10.0) -> dict[str, Any]:
        if not self.is_connected or self._client is None:
            return {"ok": False, "error": "extension_not_connected"}
        self._next_id += 1
        cid = self._next_id
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[cid] = fut
        try:
            await self._client.send_text(json.dumps({"id": cid, "cmd": cmd, "params": params or {}}))
            reply = await asyncio.wait_for(fut, timeout=timeout)
            return reply if isinstance(reply, dict) else {"ok": False, "error": "bad_reply"}
        except Exception as exc:
            self._pending.pop(cid, None)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    async def list_tabs(self) -> list[dict[str, Any]]:
        r = await self.call("list_tabs", {})
        if r.get("ok") and isinstance(r.get("result"), list):
            return [t for t in r["result"] if isinstance(t, dict)]
        return []

    async def open_or_focus_url(self, url: str, *, reuse_host: bool = True) -> dict[str, Any]:
        target = str(url or "").strip()
        if not target:
            return {"ok": False, "error": "empty_url"}
        if "://" not in target:
            target = "https://" + target
        want_host = cdp_browser.normalize_host(target)
        reused = False
        tab_id: int | None = None
        if reuse_host and want_host:
            tabs = await self.list_tabs()
            exact = next((t for t in tabs if str(t.get("url") or "").rstrip("/") == target.rstrip("/")), None)
            same = exact or next((t for t in tabs if cdp_browser.host_matches(str(t.get("url") or ""), [want_host])), None)
            if same and isinstance(same.get("id"), int):
                tab_id = same["id"]
                reused = True
                if exact:
                    self._active_tab_id = tab_id
                    return {
                        "ok": True,
                        "reused": True,
                        "tab_id": tab_id,
                        "url": str(same.get("url") or target),
                        "title": str(same.get("title") or ""),
                        "driver": "extension_relay",
                    }
        r = await self.call("navigate", {"url": target, **({"tabId": tab_id} if tab_id is not None else {})})
        if not r.get("ok"):
            return r
        res = r.get("result") or {}
        if isinstance(res.get("id"), int):
            self._active_tab_id = res["id"]
        return {
            "ok": True,
            "reused": reused,
            "tab_id": res.get("id"),
            "url": str(res.get("url") or target),
            "title": str(res.get("title") or ""),
            "driver": "extension_relay",
        }

    async def eval_js(self, expression: str, *, tab_id: int | None = None, timeout: float = 8.0) -> Any:
        tid = tab_id if tab_id is not None else self._active_tab_id
        if tid is None:
            tabs = await self.list_tabs()
            active = next((t for t in tabs if t.get("active")), None) or (tabs[0] if tabs else None)
            tid = active.get("id") if active else None
        if tid is None:
            raise RuntimeError("No active tab in extension relay")
        r = await self.call(
            "cdp",
            {
                "tabId": int(tid),
                "method": "Runtime.evaluate",
                "params": {"expression": expression, "returnByValue": True},
            },
            timeout=timeout,
        )
        if not r.get("ok"):
            raise RuntimeError(str(r.get("error") or "extension_eval_failed"))
        res = r.get("result") or {}
        exc_details = res.get("exceptionDetails")
        if exc_details:
            raise RuntimeError(str(exc_details.get("text") or "js_exception"))
        return ((res.get("result") or {}).get("value"))

    async def status(self) -> dict[str, Any]:
        return {
            "listening": self._server is not None,
            "port": self.port,
            "connected": self.is_connected,
            "active_tab_id": self._active_tab_id,
            "ts": round(time.time(), 3),
        }


_GLOBAL_RELAY: ExtensionRelay | None = None


def get_extension_relay() -> ExtensionRelay:
    global _GLOBAL_RELAY
    if _GLOBAL_RELAY is None:
        _GLOBAL_RELAY = ExtensionRelay()
    return _GLOBAL_RELAY
