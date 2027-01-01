"""Who may use the microphone's door: only a page that got a ticket from the platform. Both sides hold the same token; the page never sees it."""
from __future__ import annotations

import hashlib
import hmac
import time

LASTS = 120


def make(token: str, now: float | None = None) -> str:
    until = str(int((now or time.time()) + LASTS))
    return f"{until}.{hmac.new(token.encode(), f'voice:{until}'.encode(), hashlib.sha256).hexdigest()}"


def good(token: str, ticket: str, now: float | None = None) -> bool:
    until, _, sign = str(ticket or "").partition(".")
    return until.isdigit() and int(until) >= (now or time.time()) and hmac.compare_digest(make(token, int(until) - LASTS).partition(".")[2], sign)
