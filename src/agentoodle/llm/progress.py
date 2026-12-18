"""Live progress of a chat request (phase + the answer text so far), so the chat can show the answer as it is written.

The chat page sends a request_id with its message and polls GET /api/v1/chat/progress/{request_id} while it waits.
Kept in memory in the API process: it is only a live view; the finished answer is stored in the chat session.
"""
from __future__ import annotations

import contextvars
import time
from typing import Any

_current: contextvars.ContextVar[str | None] = contextvars.ContextVar("chat_request_id", default=None)
_store: dict[str, dict[str, Any]] = {}
_TTL = 1800


def start(request_id: str | None) -> None:
    if not request_id:
        return
    _current.set(request_id)
    _store[request_id] = {"phase": "Reading your message", "text": "", "updated": time.time(), "done": False}
    for key in [k for k, v in _store.items() if time.time() - v["updated"] > _TTL]:
        _store.pop(key, None)


def phase(name: str) -> None:
    rid = _current.get()
    if rid and rid in _store:
        _store[rid].update(phase=name, updated=time.time())


def text(value: str) -> None:
    rid = _current.get()
    if rid and rid in _store:
        _store[rid].update(text=value, updated=time.time())


def streaming() -> bool:
    return _current.get() in _store


def finish() -> None:
    rid = _current.get()
    if rid and rid in _store:
        _store[rid].update(done=True, phase="Done", updated=time.time())


def get(request_id: str) -> dict[str, Any]:
    return _store.get(request_id) or {"phase": "", "text": "", "done": False, "unknown": True}
