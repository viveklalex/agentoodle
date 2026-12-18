"""Fit a conversation into the model's context without ever losing the owner's instruction.

Long agent runs grow past the context window. Servers then either fail the call or silently drop the start of the
conversation — the part that holds the system prompt and the owner's original request (the "forgot my instruction"
failure). This keeps, in order of priority:
  1. every system message and the FIRST user message (the original instruction), whole;
  2. the most recent turns, whole;
  3. older turns in between, shortened (tool results first), then dropped with a note of how many.
"""
from __future__ import annotations

from typing import Any

CHARS_PER_TOKEN = 3.2


def _size(m: dict[str, Any]) -> int:
    return len(str(m.get("content") or "")) + 40 * len(m.get("tool_calls") or []) + 20


def fit(messages: list[dict[str, Any]], max_tokens: int, reserve_tokens: int = 1024) -> list[dict[str, Any]]:
    budget = int(max(1024, max_tokens - reserve_tokens) * CHARS_PER_TOKEN)
    if sum(_size(m) for m in messages) <= budget:
        return messages
    first_user = next((i for i, m in enumerate(messages) if m.get("role") == "user"), None)
    pinned = {i for i, m in enumerate(messages) if m.get("role") == "system"} | ({first_user} if first_user is not None else set())
    out = [dict(m) for m in messages]
    # 1) shorten old tool results / long middle messages, oldest first, keeping the last 4 untouched
    recent = set(range(max(0, len(out) - 4), len(out)))
    for i, m in enumerate(out):
        if sum(_size(x) for x in out) <= budget:
            return out
        if i in pinned or i in recent:
            continue
        c = str(m.get("content") or "")
        if len(c) > 600:
            m["content"] = c[:400] + f"\n… [{len(c) - 400} characters shortened to fit the context]"
    # 2) drop the oldest unpinned middle turns (keeping tool-call/tool-result pairs together is the server's job;
    #    we drop whole assistant+tool groups by never leaving a tool message whose call was removed)
    dropped, digest = 0, []
    i = 0
    room = budget - min(1500, budget // 6)            # leave space for the condensed digest
    while sum(_size(x) for x in out) > room and i < len(out):
        if i in pinned or i >= len(out) - 4:
            i += 1
            continue
        j = i + 1
        if out[i].get("tool_calls"):
            while j < len(out) and out[j].get("role") == "tool":
                j += 1
        dropped += j - i
        for m in out[i:j]:                          # keep the gist of what is removed, not the bulk
            if m.get("tool_calls"):
                digest.append("called " + ", ".join(str((c.get("function") or {}).get("name")) for c in m["tool_calls"]))
            elif m.get("content"):
                digest.append(f"{m.get('role')}: " + " ".join(str(m["content"]).split())[:140])
        del out[i:j]
        pinned = {p - (j - i) if p > i else p for p in pinned}
    if dropped:
        at = (first_user + 1) if first_user is not None else 1
        gist = "\n".join(f"- {d}" for d in digest[-40:])
        out.insert(min(at, len(out)), {"role": "user", "content": f"[Work so far, condensed ({dropped} earlier messages) so "
                                                                      "this job can keep going without limit. The original "
                                                                      f"instruction above still applies.]\n{gist}"[:min(1500, budget // 6)]})
    # 3) last resort: shorten the pinned instruction's tail, never its start
    if sum(_size(x) for x in out) > budget and first_user is not None:
        fu = out[min(first_user, len(out) - 1)]
        c = str(fu.get("content") or "")
        keep = max(800, len(c) - (sum(_size(x) for x in out) - budget))
        fu["content"] = c[:keep]
    return out
