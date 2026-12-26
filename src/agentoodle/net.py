"""One kept line to the programs the platform asks all day long (the vectors, the helper on the person's computer). A new line for every question cost 70 of its 90 milliseconds
from inside a container (2026-12-26)."""
from __future__ import annotations

from functools import lru_cache
from typing import Any

import httpx


@lru_cache(maxsize=1)
def line() -> httpx.Client:
    return httpx.Client(limits=httpx.Limits(max_connections=None, max_keepalive_connections=20, keepalive_expiry=50))


def _ask(how: str, url: str, **about: Any) -> httpx.Response:
    try:
        return line().request(how, url, **about)
    except httpx.RemoteProtocolError:                 # the other side had closed the kept line before it heard the question
        return line().request(how, url, **about)


def post(url: str, **about: Any) -> httpx.Response:
    return _ask("POST", url, **about)


def get(url: str, **about: Any) -> httpx.Response:
    return _ask("GET", url, **about)
