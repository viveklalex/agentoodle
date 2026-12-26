"""The one memory: plain text files that agents write, rewrite and tidy themselves, and one search over them and over everything the platform kept before.

owner.md (who the person is, what they like) and memory.md (lasting facts, and where the rest stands) are in front of every agent from the start; any other file is
opened when it is needed. The earlier version of a file is kept when it is rewritten or removed, so nothing is lost by a wrong pen stroke.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ALWAYS = ("owner.md", "memory.md")
OLD = ".earlier"


def root() -> Path:
    return Path(os.environ.get("AGENTOODLE_MEMORY_DIR") or "data/memory")


def _file(name: Any) -> Path | None:
    """The file of that name; None for anything that is not a plain name inside the memory."""
    name = str(name or "").strip().replace("\\", "/").lower()
    name = name if name.endswith(".md") else f"{name}.md"
    return root() / name if re.fullmatch(r"[\w-][\w .-]*(/[\w-][\w .-]*)*\.md", name) and ".." not in name else None


def _files() -> list[Path]:
    base = root()
    return sorted(p for p in base.rglob("*.md") if OLD not in p.relative_to(base).parts) if base.is_dir() else []


def _name(p: Path) -> str:
    return p.relative_to(root()).as_posix()


def _put_aside(file: Path) -> None:
    if file.is_file():
        old = root() / OLD / f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S-%f}-{_name(file).replace('/', '_')}"
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_bytes(file.read_bytes())


def _write(file: Path, text: str) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    fresh = file.with_name(f".{file.name}.{os.getpid()}.new")
    fresh.write_text(text, encoding="utf-8")
    fresh.replace(file)


def at_hand() -> str:
    """What every agent has in front of it: the two standing files whole, and what the others are about."""
    parts = [f"### {n}\n{text}" for n in ALWAYS if (f := root() / n).is_file() and (text := f.read_text(encoding="utf-8").strip())]
    rest = [f"- {_name(p)}: {next((ln.strip('# ').strip() for ln in p.read_text(encoding='utf-8', errors='replace').splitlines() if ln.strip()), '')}" for p in _files() if _name(p) not in ALWAYS]
    return "\n\n".join([*parts, *(["### Other files, open them when they concern your task\n" + "\n".join(rest)] if rest else [])])


def _passages(query: str) -> list[dict[str, Any]]:
    words = {w for w in re.findall(r"\w+", query.lower()) if len(w) > 2}
    found = []
    for p in _files():
        for part in re.split(r"\n\s*\n", p.read_text(encoding="utf-8", errors="replace")):
            hits = len(words & set(re.findall(r"\w+", f"{_name(p)} {part}".lower())))
            if hits:
                found.append((hits, {"file": _name(p), "text": part.strip()}))
    return [f for _, f in sorted(found, key=lambda x: -x[0])]


SPEC = {"type": "function", "function": {
    "name": "memory",
    "description": "What is known from before, and what later work needs. The files owner.md and memory.md stand in front of you already. Choose an action:\n"
                   "- search: look for `query` in these files, in all earlier work and results, in what was learned about the person's world, and in old chats.\n"
                   "- open: the whole of `name` (a file, or the id of an earlier result that search gave you).\n"
                   "- jobs: the record of all jobs of the last `hours` (24 when not given): what was done and when, newest first, and what went wrong, how often and why; with `name` the number of a job, that job. What was done last or on a day stands here; search finds by meaning, not by time.\n"
                   "- noticed: what the watching part of the platform wrote down: its decisions and why, what waits for approval, trust, forecasts, the newest entries of the connected apps; `query` says what you want to know.\n"
                   "- add: put `text` at the end of file `name` (made when it is not there).\n"
                   "- write: `text` is the whole new content of file `name`: to put right, shorten or bring order into it. Open it first, so that nothing is lost.\n"
                   "- forget: remove file `name`.\n"
                   "Worth keeping: what the person likes, decided or corrected; facts that stay true; a way of working that did or did not succeed. Not worth it: what is only true today.",
    "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["search", "open", "jobs", "noticed", "add", "write", "forget"]}, "query": {"type": "string"},
                                                    "name": {"type": "string"}, "text": {"type": "string"}, "hours": {"type": "integer"}}, "required": ["action"]}}}
WRITES = {"add", "write", "forget"}


async def run(args: dict[str, Any], older, may_write: bool = True, foreign: bool = False) -> dict[str, Any]:
    """`older(tool, arguments)` asks the stores from before the files. `foreign`: this job read things from outside, so what it writes down says so."""
    action = str(args.get("action") or "").strip().lower()
    if action == "search":
        query = str(args.get("query") or args.get("text") or args.get("name") or "").strip()
        if not query:
            return {"ok": False, "error": "query is missing: what are you looking for?"}
        asked = (("earlier_work", "work_memory_search"), ("the_persons_world", "world_recall"), ("old_chats", "history_search"))
        said = await asyncio.gather(*(older(tool, {"query": query}) for _, tool in asked), return_exceptions=True)
        return {"ok": True, "files": _passages(query), **{k: ({"ok": False, "error": str(r)} if isinstance(r, BaseException) else r) for (k, _), r in zip(asked, said)}}
    if action == "jobs":
        return await older("job_status", {**({"job_id": args["name"]} if args.get("name") else {}), **({"hours": args["hours"]} if args.get("hours") else {})})
    if action == "noticed":
        return await older("watch_records", {"query": str(args.get("query") or args.get("text") or args.get("name") or "")})
    if action not in {"open", *WRITES}:
        return {"ok": False, "error": "action is one of: search, open, jobs, noticed, add, write, forget."}
    name = str(args.get("name") or "").strip()
    if action == "open" and re.fullmatch(r"[0-9a-f]{8}-[0-9a-f-]{27}", name):
        found = await older("work_memory_search", {"id": name})
        return found if found.get("ok") else await older("world_recall", {"id": name})
    file = _file(name)
    if file is None:
        return {"ok": False, "error": f"{name or 'an empty name'} is no name for a memory file. Use letters, digits and - , for example travel.md or work/invoices.md."}
    if action == "open":
        return {"ok": True, "file": _name(file), "text": file.read_text(encoding="utf-8")} if file.is_file() else {"ok": False, "error": f"There is no {_name(file)}.", "there_are": [_name(p) for p in _files()]}
    if not may_write:
        return {"ok": False, "error": "This job is not to be remembered. Nothing was written."}
    if action == "forget":
        if not file.is_file():
            return {"ok": False, "error": f"There is no {_name(file)}.", "there_are": [_name(p) for p in _files()]}
        _put_aside(file)
        file.unlink()
        return {"ok": True, "forgotten": _name(file)}
    text = str(args.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "text is missing."}
    before = file.read_text(encoding="utf-8").rstrip() if file.is_file() else ""
    if foreign:
        text += "\n(written in a job that also read things from outside)"
    if action == "add" and text in before:
        return {"ok": True, "file": _name(file), "note": "It stands there already."}
    _put_aside(file)
    _write(file, (f"{before}\n\n{text}" if action == "add" and before else text) + "\n")
    return {"ok": True, "file": _name(file), "text": file.read_text(encoding="utf-8")}
