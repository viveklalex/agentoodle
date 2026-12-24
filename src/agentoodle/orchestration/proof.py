"""What an agent really saved and where it is, from the record of its calls. Code only."""
from __future__ import annotations

import json
import re
from typing import Any


def plain(text: Any) -> str:
    return " ".join(re.findall(r"[^\W_]+", str(text).replace("\\n", " ").lower()))


def saved_texts(used_tools: list[dict[str, Any]]) -> dict[str, tuple[int, str]]:
    """Every text file this agent saved: its place -> (number of the call that wrote it last, what stands in it)."""
    from agentoodle.tools.gateway import what_is_written

    out: dict[str, tuple[int, str]] = {}
    for n, u in enumerate(used_tools, 1):
        r, args = u.get("result"), u.get("arguments")
        if isinstance(r, dict) and r.get("ok") and isinstance(args, dict) and u.get("name") in {"document_write", "workspace_write"}:
            path, text = what_is_written(str(u["name"]), args)
            if re.search(r"\.(md|txt|html?|pdf|docx)$", path, re.I):
                out[str(r.get("path_on_computer") or path)] = (n, text)
    return out


def record_of_files(used_tools: list[dict[str, Any]], most: int = 12) -> str:
    """The files this agent saved and what stands in them, from the calls themselves. An agent that had saved a resume wrote that it could not, and one that
    had saved the word "placeholder" wrote that the resume was done, and was believed (2026-12-24)."""
    rows = sorted(saved_texts(used_tools).items(), key=lambda x: -x[1][0])[:most]
    return "\n".join('- {}: {} words, begins: "{}"'.format(place, len(re.findall(r"\w+", t)), " ".join(t.split())[:140]) for place, (_, t) in rows)


def with_files(answer: str, used_tools: list[dict[str, Any]], most: int = 8) -> str:
    """The answer, with the finished documents this agent saved and does not mention. Code only."""
    from agentoodle.tools.documents import KINDS

    low = answer.lower()
    left = [p for p in saved_texts(used_tools) if p.rsplit(".", 1)[-1].lower() in KINDS and re.split(r"[\\/]", p)[-1].lower() not in low][-most:]
    return answer + ("\n\nAlso saved here:\n" + "\n".join(f"- {p}" for p in left) if left and answer.strip() else "")


def real_places(text: str, request: str, used_tools: list[dict[str, Any]]) -> str:
    """The answer with the place where a file really is. A small model writes a folder from memory ("…/Agentoodle/outputs/report.md" for a file in
    "…/Agentoodle"), and the person looks in vain, or finds an older file of that name. Only a full path with the name of exactly one file saved
    by this agent is put right, and not when the person or a tool call that worked named that very place. Code only."""
    saved: dict[str, set[str]] = {}
    known = [request]
    for u in used_tools:
        r = u.get("result")
        if isinstance(r, dict) and r.get("ok", True):
            known.append(json.dumps(u.get("arguments") or {}, ensure_ascii=False))
            if place := str(r.get("path_on_computer") or "").replace("\\", "/"):
                saved.setdefault(place.rsplit("/", 1)[-1].lower(), set()).add(place)
    named = " ".join(known).replace("\\\\", "/").replace("\\", "/").lower()

    def put_right(m: re.Match) -> str:
        said = m.group().replace("\\", "/")
        places = saved.get(said.rsplit("/", 1)[-1].lower()) or set()
        return m.group() if len(places) != 1 or said.lower() in named or said.lower() == next(iter(places)).lower() else next(iter(places))

    return re.sub(r"(?<![\w/])(?:[A-Za-z]:[\\/]|/(?:home|Users|app)/)[^\n\"'`*<>|?]*?\.\w{1,5}\b", put_right, text) if saved else text
