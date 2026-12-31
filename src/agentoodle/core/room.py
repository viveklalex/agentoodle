"""Room in a long talk. What a job read many steps ago is sent to the model again with every step: one job had read its own talk of 240,000 tokens 52 times (2026-12-25).

Nothing is thrown away. What makes room is kept whole on the shelf, and where it stood are its beginning and the way back to it (`result_read`). Two things make room:
  - an answer that was asked for again with the very same call: the newer one stands further down;
  - when the talk is longer than MOST, the oldest long results and thoughts, until it is at LEAST. Then nothing changes until it is full again, so that the beginning of the
    talk stays the same from step to step (a model's service reads a beginning it knows for a fraction of the price).
What the last step brought is never touched.
"""
from __future__ import annotations

import json
import re
from typing import Any

from agentoodle.orchestration import shelf

MOST, LEAST = 160_000, 80_000                               # characters
SMALL = 1_200                                               # what is shorter stays: the note in its place would be as long
BEGINS = 500
PICTURES = 3                                                # the newest pictures stay in sight
_REF = re.compile(r'ref "(r[0-9a-f]{10})"')


def _put_away(text: str, job: Any, why: str, what: str = "") -> str:
    """The beginning, and the way to the whole. The text itself when it cannot be kept."""
    known = _REF.search(text)                               # it is a part of a longer result already: the way to the whole of that
    ref = known.group(1) if known else shelf.keep(text, job)
    return f"{text[:BEGINS]}\n… [{what}{len(text)} characters, {why}. {shelf.how(ref)}]" if ref else text


def _asked(messages: list[dict[str, Any]]) -> dict[int, str]:
    """For each result in the talk the call it answers."""
    out, open_calls = {}, []
    for i, m in enumerate(messages):
        if m.get("role") == "assistant":
            open_calls = [json.dumps(c.get("function") or {}, sort_keys=True, default=str) for c in m.get("tool_calls") or []]
        elif m.get("role") == "tool" and open_calls:
            out[i] = open_calls.pop(0)
    return out


def _long(m: dict[str, Any]) -> int:
    return len(str(m.get("content") or "")) + len(str(m.get("thinking") or ""))


def made(messages: list[dict[str, Any]], job: Any, away: set[int], most: int = MOST) -> list[dict[str, Any]]:
    """The talk as it is sent. The talk itself is not changed; `away` remembers from step to step what has made room."""
    last_step = max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=len(messages))
    asked = _asked(messages)
    newest = {call: i for i, call in asked.items()}
    again = {i for i, call in asked.items() if newest[call] != i and len(str(messages[i].get("content") or "")) > SMALL}
    seen = [i for i, m in enumerate(messages) if m.get("images")][:-PICTURES]
    if not (again or seen or away) and sum(map(_long, messages)) <= most:
        return messages

    out = list(messages)
    for i in seen:
        out[i] = {**{k: v for k, v in out[i].items() if k != "images"}, "content": f"{out[i].get('content') or ''}\n[The picture itself is not shown any more. Look at it again if you need it.]".strip()}
    for i in again:
        out[i] = {**out[i], "content": _put_away(str(out[i]["content"]), job, "of an earlier time: you made the same call again later, its newer answer stands further down")}

    def make_room(i: int) -> None:
        m = dict(out[i])
        if m.get("role") == "tool" and i not in again and len(str(m.get("content") or "")) > SMALL:
            m["content"] = _put_away(str(m["content"]), job, "put away to make room")
        if len(str(m.get("thinking") or "")) > SMALL:
            m["thinking"] = _put_away(str(m["thinking"]), job, "put away to make room", "an earlier thought of ")
        out[i] = m

    for i in away:
        make_room(i)
    if sum(map(_long, out)) > most:
        for i in range(last_step):
            if sum(map(_long, out)) <= most * LEAST // MOST:
                break
            if i not in away and (messages[i].get("role") == "tool" or messages[i].get("thinking")):
                make_room(i)
                away.add(i)
    return out
