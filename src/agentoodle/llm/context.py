"""Fit a conversation into the model's context without ever losing the owner's instruction.

Long agent runs grow past the context window. Servers then either fail the call or silently drop the start of the
conversation — the part that holds the system prompt and the owner's original request (the "forgot my instruction"
failure). This keeps, in order of priority:
  1. every system message and the FIRST user message (the original instruction), whole;
  2. the most recent turns, whole;
  3. older turns in between, shortened (tool results first), then dropped with a note of how many.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any

CHARS_PER_TOKEN = 3.2


def char_cap() -> int:
    """The model gateway's prompt limit (INFER_MAX_PROMPT_CHARS, counted as JSON), with a margin."""
    return int(int(os.environ.get("INFER_MAX_PROMPT_CHARS", "60000") or 60000) * 0.95)


def _size(m: dict[str, Any]) -> int:
    # Counted the way the gateway counts it (JSON-escaped), so quotes, newlines and non-ASCII text are not undercounted.
    return len(json.dumps(str(m.get("content") or ""))) + len(json.dumps(str(m.get("thinking") or ""))) + 40 * len(m.get("tool_calls") or []) + 20


def window(model: str | None) -> tuple[int, bool]:
    """(context in tokens, does it run at a provider) of the model a call for this name goes to."""
    from agentoodle.config import get_settings
    from agentoodle.llm import registry

    s = get_settings()
    target = registry.reader_for(model or s.ollama_model)
    remote = target is not None and target.provider not in ("llamacpp", "ollama")
    return int((target.ctx if target is not None else 0) or (32768 if remote else s.ollama_num_ctx)), remote


def result_chars(model: str | None) -> int:
    """How much of one tool result this model gets: about a seventh of what it can read, so several fit side by side."""
    tokens, remote = window(model)
    room = int(tokens * CHARS_PER_TOKEN)
    return max(6000, (room if remote else min(room, char_cap())) // 7)


def fit(messages: list[dict[str, Any]], max_tokens: int, reserve_tokens: int = 1024, *, local: bool) -> list[dict[str, Any]]:
    """`local` has to be said by every caller: one that forgot it cut every talk with a provider's model down to the local gateway's 57,000 characters, whatever the
    model could read (found 2026-12-25, when the learning kept missing what stood in the middle of a run)."""
    budget = int(max(1024, max_tokens - reserve_tokens) * CHARS_PER_TOKEN)
    if local:                                               # the local gateway refuses longer prompts; a provider does not know that limit
        budget = min(budget, char_cap())
    if sum(_size(m) for m in messages) <= budget:
        return messages
    first_user = next((i for i, m in enumerate(messages) if m.get("role") == "user"), None)
    pinned = {i for i, m in enumerate(messages) if m.get("role") == "system"} | ({first_user} if first_user is not None else set())
    out = [dict(m) for m in messages]
    # 0) old thoughts make room before anything that was found or done; the way to the whole stays
    recent = set(range(max(0, len(out) - 4), len(out)))
    for m in (m for i, m in enumerate(out) if i not in recent and len(str(m.get("thinking") or "")) > 600):
        if sum(_size(x) for x in out) <= budget:
            return out
        m["thinking"] = _put_away(str(m["thinking"]))
    # 1) shorten old tool results / long middle messages, oldest first, keeping the last 4 untouched
    for i, m in enumerate(out):
        if sum(_size(x) for x in out) <= budget:
            return out
        if i in pinned or i in recent:
            continue
        c = str(m.get("content") or "")
        if len(c) > 600:
            m["content"] = c[:400] + f"\n… [{len(c) - 400} characters shortened to fit the context{_whole(m, c)}]"
    # 2) drop the oldest unpinned middle turns (keeping tool-call/tool-result pairs together is the server's job;
    #    we drop whole assistant+tool groups by never leaving a tool message whose call was removed)
    dropped, digest, whole, gone = 0, [], list(messages), []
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
        gone += whole[i:j]
        del out[i:j], whole[i:j]
        pinned = {p - (j - i) if p > i else p for p in pinned}
    if dropped:
        at = (first_user + 1) if first_user is not None else 1
        gist = "\n".join(f"- {d}" for d in digest[-40:])
        from agentoodle.orchestration import shelf

        # Not only results: what was said and done early in a very long talk can be read again too.
        ref = shelf.keep("\n\n".join(f"{m.get('role')}: " + (f"(thought) {m['thinking']}\n" if m.get("thinking") else "") + str(m.get("content") or "") + "".join(
            f"\ncalled {json.dumps(c.get('function') or {}, ensure_ascii=False)}" for c in m.get("tool_calls") or []) for m in gone))
        back = f"\n[{shelf.how(ref)}]" if ref else ""
        out.insert(min(at, len(out)), {"role": "user", "content": f"[Work so far, condensed ({dropped} earlier messages) so "
                                                                      "this job can keep going without limit. The original "
                                                                      f"instruction above still applies.]\n{gist}"[:min(1500, budget // 6)] + back})
    for m in out:                                   # what is left is recent: its thoughts go before its results
        if sum(_size(x) for x in out) > budget and len(str(m.get("thinking") or "")) > 600:
            m["thinking"] = _put_away(str(m["thinking"]))
    # 3) recent turns too (a few huge tool results, e.g. a full app list): middle-cut the largest non-pinned ones
    for i in sorted((i for i in range(len(out)) if i not in pinned), key=lambda i: -_size(out[i])):
        over = sum(_size(x) for x in out) - budget
        if over <= 0:
            break
        c = str(out[i].get("content") or "")
        if len(c) > 1200:
            out[i]["content"] = shorten_middle(c, max(1000, len(c) - over - 400), _whole(out[i], c))
    # 4) last resort: shorten the pinned instruction's MIDDLE. Its start (what it is) and its end (often the actual
    #    request, after long reference material) both stay: cutting the end made a planner plan its own example.
    if sum(_size(x) for x in out) > budget and first_user is not None:
        fu = out[min(first_user, len(out) - 1)]
        c = str(fu.get("content") or "")
        keep = max(800, len(c) - (sum(_size(x) for x in out) - budget))
        fu["content"] = shorten_middle(c, keep)
    return out


def _put_away(thought: str) -> str:
    from agentoodle.orchestration import shelf

    ref = shelf.keep(thought)
    return f"[An earlier thought of {len(thought)} characters made room{'. ' + shelf.how(ref) if ref else ''}]"


def _whole(message: dict[str, Any], text: str) -> str:
    """An old tool result makes room, but it is not gone: the agent can look into it again."""
    from agentoodle.orchestration import shelf

    if message.get("role") != "tool" or len(text) < 3000:
        return ""
    seen = re.search(r"ref \"(r[0-9a-f]{10})\"", text)                      # a part of a long result: the way to the whole of that
    ref = seen.group(1) if seen else shelf.keep(text)
    return f". {shelf.how(ref)}" if ref else ""


def shorten_middle(text: str, keep: int, more: str = "") -> str:
    """Keep the first and last parts of `text` (about `keep` characters in all) and mark what was removed."""
    if len(text) <= keep:
        return text
    head = keep * 2 // 5
    tail = keep - head
    return text[:head] + f"\n… [{len(text) - keep} characters shortened to fit the context{more}] …\n" + text[-tail:]


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", (text or "").lower())}


def reserve(max_tokens: int, answer: int, tools: list[dict[str, Any]] | None, think: bool = False) -> int:
    """What is kept free beside the talk: the tools as large as they are (a third of the window used to be set aside for ten small ones, and the list an agent
    had just collected was cut out of its sight, 2026-12-24), its answer, and a quarter of the window for its thoughts."""
    beside = min(int(max_tokens * 0.35), int(len(json.dumps(tools or [], ensure_ascii=False)) / CHARS_PER_TOKEN)) if tools else 0
    return beside + max(answer, max_tokens // 4 if think else 0)


def fit_tools(tools: list[dict[str, Any]] | None, messages: list[dict[str, Any]], max_tokens: int,
              share: float = 0.35) -> list[dict[str, Any]] | None:
    """Offer the tools most relevant to this conversation when all of them would not fit.

    Agents can hold hundreds of tools (every MCP server's). Their JSON schemas alone can exceed the model's context,
    and a small model chooses worse from a long list. Ranking is by word overlap between each tool's name/description
    and the instruction + recent turns; tools already used in this conversation are always kept. Nothing is taken
    from the agent's permissions — a tool not shown this turn is offered again when the conversation turns to it."""
    import json as _json
    if not tools:
        return tools
    budget = int(max_tokens * share * CHARS_PER_TOKEN)
    sizes = [len(_json.dumps(t, ensure_ascii=False)) for t in tools]
    if sum(sizes) <= budget:
        return tools
    first_user = next((str(m.get("content") or "") for m in messages if m.get("role") == "user"), "")
    recent = " ".join(str(m.get("content") or "")[:2000] for m in messages[-6:])
    want = _words(first_user) | _words(recent)
    used = {str((c.get("function") or {}).get("name")) for m in messages for c in (m.get("tool_calls") or [])}
    used |= {str(m.get("tool_name") or m.get("name") or "") for m in messages if m.get("role") == "tool"}

    def score(t: dict[str, Any]) -> float:
        f = t.get("function") or t
        name = str(f.get("name") or "")
        if name in used:
            return 1e9
        have = _words(name.replace("_", " ").replace("__", " ")) | _words(str(f.get("description") or "")[:600])
        overlap = len(want & have)
        return overlap / (1 + len(have) ** 0.5) + (0.5 if overlap and _words(name.replace("_", " ")) & want else 0)
    ranked = sorted(range(len(tools)), key=lambda i: -score(tools[i]))
    keep, total = [], 0
    for i in ranked:
        if total + sizes[i] > budget and keep:
            continue
        keep.append(i)
        total += sizes[i]
    return [tools[i] for i in sorted(keep)]
