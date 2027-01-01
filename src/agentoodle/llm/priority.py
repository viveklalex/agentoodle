"""Priority of the model calls made in the current task: high (a person is waiting), normal (agent work),
low (background: summaries, extraction, Overseer polling). The inference gateway serves high first, and ages
waiting requests so low ones are never starved.

    with llm_priority("high"):
        await OllamaClient().chat(...)
"""
from __future__ import annotations

import contextlib
import contextvars

LEVELS = ("high", "normal", "low")
_current: contextvars.ContextVar[str] = contextvars.ContextVar("llm_priority", default="normal")

IN_TALK: contextvars.ContextVar[bool] = contextvars.ContextVar("llm_in_talk", default=False)      # somebody has just spoken and listens for the answer: seconds of silence are long


def current() -> str:
    return _current.get()


def set_priority(level: str) -> None:
    _current.set(level if level in LEVELS else "normal")


@contextlib.contextmanager
def llm_priority(level: str):
    token = _current.set(level if level in LEVELS else "normal")
    try:
        yield
    finally:
        _current.reset(token)
