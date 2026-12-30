"""How much a model really reads at once: found by trying, not by a number somebody typed in (owner's wish, 2026-12-25).

What a provider says and what it serves differ: a model was set to 65,536 tokens and read 278,000 without a mistake, while the same prompt hung for minutes on
another evening. So each model is asked for a word hidden in a text of 10,000 tokens, then twice as much, until it does not answer or answers wrongly. The
largest text it understood is its window from then on. A real call that is refused or gets no answer makes the window smaller at once, and it is measured
again after a while.
"""
from __future__ import annotations

import logging
import random
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from agentoodle.llm import registry

logger = logging.getLogger("agentoodle.llm.window")

FIRST = 10_000                      # tokens of the first text
AGAIN = timedelta(days=7)
WAIT = 120.0                        # seconds without an answer: too much for it
_WORDS = "river stone window garden paper winter market yellow quiet travel bread morning silver bridge letter forest candle harbour simple evening".split()


def _text(chars: int) -> tuple[str, str]:
    """A text of about that length and the word hidden in it."""
    rnd = random.Random()
    word = "".join(rnd.choice("BCDFGHKLMNPRSTVZ") + rnd.choice("AEIOU") for _ in range(4))
    lines, size = [], 0
    while size < chars:
        line = " ".join(rnd.choices(_WORDS, k=12))
        lines.append(line)
        size += len(line) + 1
    lines.insert(rnd.randrange(len(lines)), f"The password of this text is {word}.")
    return "\n".join(lines), word


async def _reads(client: httpx.AsyncClient, target: registry.Target, chars: int) -> int:
    """The tokens it read, when it found the word; else 0."""
    text, word = _text(chars)
    try:
        await registry.take(target)
        strict_openai = any(
            h in (getattr(target, "base_url", "") or "").lower()
            for h in ("generativelanguage.googleapis.com", "api.openai.com", "api.groq.com", "api.mistral.ai", "api.cloudflare.com")
        )
        body = {
            "model": target.model, "messages": [{"role": "user", "content": f"{text}\n\nWhat is the password of this text? Answer with that one word."}],
            "max_tokens": 200, "temperature": 0, **(target.extra or {})}
        if not strict_openai:
            body["chat_template_kwargs"] = {"enable_thinking": False}
        r = await client.post(target.url("chat/completions"), headers=target.headers(), json=body)
        r.raise_for_status()
        said = r.json()
        found = word in str(said["choices"][0]["message"].get("content") or "").upper()
        return int((said.get("usage") or {}).get("prompt_tokens") or chars // 4) if found else 0
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        logger.info("%s did not read about %s characters: %s", target.model, chars, type(exc).__name__)
        return 0


async def measure(target: registry.Target, client: httpx.AsyncClient | None = None) -> int:
    """The largest text it understood, in tokens; 0 when it did not even answer for the smallest."""
    own = client or httpx.AsyncClient(timeout=WAIT)
    best, per_token, size = 0, 5.0, FIRST
    try:
        while True:
            # A single failure can be the provider's bad minute; twice in a row is the model's limit.
            read = await _reads(own, target, int(size * per_token)) or await _reads(own, target, int(size * per_token))
            if not read:
                break
            per_token, best = size * per_token / read, max(best, read)
            size = best * 2
        if best:                                            # between the last that went well and the first that did not
            best = max(best, await _reads(own, target, int(best * 1.5 * per_token)))
        return best
    finally:
        if client is None:
            await own.aclose()


def _write(target: registry.Target, tokens: int, at: datetime) -> None:
    from agentoodle.db import SessionLocal

    data = registry.load(fresh=True)
    models = [{**m, "ctx": int(tokens), "measured": at.isoformat()} if (m.get("provider"), m.get("name")) == (target.provider, target.model) else m
              for m in data.get("models") or []]
    with SessionLocal() as db:
        registry.save(db, {**data, "models": models})


_tried: dict[tuple[str, str], float] = {}


def due() -> registry.Target | None:
    """A model at a provider that the platform uses and whose window is not known, or was measured long ago."""
    data, now = registry.load(), datetime.now(timezone.utc)
    known = {(m.get("provider"), m.get("name")): m for m in data.get("models") or []}
    for role in registry.ROLES:
        t = registry.role_target(role) if role not in ("embedding", "image") else None
        entry = known.get((t.provider, t.model)) if t else None
        if entry is None or t.adapter != "openai" or registry._is_local(t.provider):
            continue
        at = entry.get("measured")
        if time.time() - _tried.get((t.provider, t.model), 0) < 3600:
            continue                                        # it did not answer a moment ago; the others have their turn
        if not at or now - datetime.fromisoformat(at) > AGAIN:
            return t
    return None


async def keep_known() -> None:
    """Called now and then by the worker."""
    t = due()
    if t is None:
        return
    _tried[(t.provider, t.model)] = time.time()
    tokens = await measure(t)
    if tokens:
        _write(t, tokens, datetime.now(timezone.utc))
        logger.info("%s reads %s tokens at once (was set to %s)", t.model, tokens, t.ctx)


def step_back(target: registry.Target, messages: list[dict[str, Any]]) -> int:
    """A long talk was refused or got no answer: the window for the next try, three quarters of it. 0 when the talk was short, so its length was not the cause."""
    from agentoodle.llm.context import CHARS_PER_TOKEN, _size

    tokens = int(sum(_size(m) for m in messages) / CHARS_PER_TOKEN)
    if tokens <= FIRST:
        return 0
    registry.narrowed[(target.provider, target.model)] = less = max(FIRST, tokens * 3 // 4)
    return less


def stepped(target: registry.Target, helped: bool) -> None:
    """The try with less went well: that is its window until it is measured again, a day from now. It failed too: length was not the cause."""
    less = registry.narrowed.pop((target.provider, target.model), 0)
    if helped and less:
        try:
            _write(target, less, datetime.now(timezone.utc) - AGAIN + timedelta(days=1))
        except Exception as exc:  # noqa: BLE001 - the answer is there; the size is learned the next time
            logger.warning("could not keep the smaller window: %s", type(exc).__name__)
