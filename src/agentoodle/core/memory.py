"""The memory tool: documents the agents write, rewrite and tidy themselves, and one search over them and over everything else the platform kept.

owner.md (who the person is, what they like) and memory.md (lasting facts, and where the rest stands) are in front of every agent from the start, with what the person's
own vault holds as true; any other document is opened when it is needed. They are facts of EvoMind (evomind/wem.py): the earlier version of a document stays in its
history when it is rewritten or removed, so nothing is lost by a wrong pen stroke.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from sqlalchemy import select

from agentoodle.evomind.contracts import EvoEvent, utcnow
from agentoodle.evomind.storage import EvoAssertion, EvoEntity, emit_event, ensure_schema

logger = logging.getLogger("agentoodle.memory")
ALWAYS = ("owner.md", "memory.md")
OWNER_FACT = "owner_fact:"          # the source of what was taken over from the person's vault, with the number it has there


def _norm_name(name: Any) -> str | None:
    clean = str(name or "").strip().replace("\\", "/").lower()
    clean = clean if clean.endswith(".md") else f"{clean}.md"
    return clean if re.fullmatch(r"[\w-][\w .-]*(/[\w-][\w .-]*)*\.md", clean) and ".." not in clean else None


def _evomind_doc_rows(db, rel_name: str):
    ent = db.scalar(
        select(EvoEntity).where(
            EvoEntity.cell_id == "default",
            EvoEntity.scope == "owner_private",
            EvoEntity.entity_type == "document",
            EvoEntity.canonical_name == rel_name,
        )
    )
    if ent is None:
        return None, []
    rows = db.scalars(
        select(EvoAssertion).where(
            EvoAssertion.cell_id == "default",
            EvoAssertion.entity_id == ent.entity_id,
            EvoAssertion.status == "validated",
            EvoAssertion.valid_to.is_(None),
        )
    ).all()
    return ent, rows


def _doc_text_from_rows(rows) -> str:
    if not rows:
        return ""
    doc_row = next((r for r in rows if r.predicate == "document"), None)
    if doc_row is not None:
        return str(doc_row.value_json or "").strip()

    def _sec_key(r) -> int:
        m = re.search(r"(\d+)$", r.predicate or "")
        return int(m.group(1)) if m else 9999

    return "\n\n".join(str(r.value_json or "").strip() for r in sorted(rows, key=_sec_key) if str(r.value_json or "").strip())


def _documents(db) -> dict[str, str]:
    """All documents, whole, by name."""
    rows: dict[str, list[EvoAssertion]] = {}
    for row, name in db.execute(
        select(EvoAssertion, EvoEntity.canonical_name)
        .join(EvoEntity, EvoEntity.entity_id == EvoAssertion.entity_id)
        .where(EvoEntity.cell_id == "default", EvoEntity.scope == "owner_private", EvoEntity.entity_type == "document",
               EvoAssertion.status == "validated", EvoAssertion.valid_to.is_(None))
        .order_by(EvoEntity.canonical_name, EvoAssertion.recorded_at)
    ):
        rows.setdefault(name, []).append(row)
    return {name: text for name, its in rows.items() if (text := _doc_text_from_rows(its))}


def _owner_facts(db) -> list[str]:
    return [str(v) for v in db.scalars(select(EvoAssertion.value_json).where(
        EvoAssertion.cell_id == "default", EvoAssertion.scope == "owner_private", EvoAssertion.status == "validated", EvoAssertion.valid_to.is_(None),
        EvoAssertion.source_id.like(f"{OWNER_FACT}%")).order_by(EvoAssertion.created_at, EvoAssertion.assertion_id)) if v]


def at_hand() -> str:
    """What every agent has in front of it: the two standing documents and the facts about the person whole, and what the other documents are about."""
    from agentoodle.db import SessionLocal

    try:
        with SessionLocal() as db:
            there, facts = _documents(db), _owner_facts(db)
    except Exception as exc:  # noqa: BLE001 - an agent works without its memory rather than not at all, and it is said
        logger.warning("the standing memory could not be read: %s: %s", type(exc).__name__, str(exc)[:200])
        return ""
    parts = [f"### {n}\n{there[n]}" for n in ALWAYS if n in there]
    if facts:
        parts.append("### What is known about the person and what they do\n" + "\n".join(f"- {f}" for f in facts))
    rest = [f"- {n}: {next((ln.strip('# ').strip() for ln in text.splitlines() if ln.strip()), '')}" for n, text in there.items() if n not in ALWAYS]
    return "\n\n".join([*parts, *(["### Other documents, open them when they concern your task\n" + "\n".join(rest)] if rest else [])])


def _passages(query: str) -> list[dict[str, Any]]:
    """The passages of the documents, and the facts about the person, in which words of the question stand; those with the most of them first."""
    from agentoodle.db import SessionLocal

    words = {w for w in re.findall(r"\w+", query.lower()) if len(w) > 2}
    with SessionLocal() as db:
        parts = [(name, part) for name, text in _documents(db).items() for part in re.split(r"\n\s*\n", text)] + [("about the person", f) for f in _owner_facts(db)]
    found = [(len(words & set(re.findall(r"\w+", f"{name} {part}".lower()))), {"file": name, "text": part.strip()}) for name, part in parts]
    return [f for hits, f in sorted(found, key=lambda x: -x[0]) if hits]


SPEC = {"type": "function", "function": {
    "name": "memory",
    "description": "What is known from before, and what later work needs. The documents owner.md and memory.md stand in front of you already. Choose an action:\n"
                   "- search: look for `query` in these documents, in all earlier work and results, in what was learned about the person's world, and in old chats with coding agents. "
                   "For the last or latest conversation with a coding agent (Antigravity, Claude Code, Cursor, Codex, Gemini, OpenCode…) give `agent` (its slug, e.g. antigravity, claude_code) and `recent`=true; "
                   "`query` may then be left out: its newest sessions come back in `old_chats`.\n"
                   "- open: the whole of `name` (a document, or the id of an earlier result that search gave you).\n"
                   "- jobs: the record of all jobs of the last `hours` (24 when not given): what was done and when, newest first, and what went wrong, how often and why; with `name` the number of a job, that job. What was done last or on a day stands here; search finds by meaning, not by time.\n"
                   "- noticed: what the watching part of the platform wrote down: its decisions and why, what waits for approval, trust, forecasts, the newest entries of the connected apps; `query` says what you want to know.\n"
                   "- add: put `text` at the end of document `name` (made when it is not there).\n"
                   "- write: `text` is the whole new content of document `name`: to put right, shorten or bring order into it. Open it first, so that nothing is lost.\n"
                   "- forget: remove document `name`.\n"
                   "Worth keeping: what the person likes, decided or corrected; facts that stay true; a way of working that did or did not succeed. Not worth it: what is only true today.",
    "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["search", "open", "jobs", "noticed", "add", "write", "forget"]}, "query": {"type": "string"},
                                                    "agent": {"type": "string", "description": "Optional coding-agent slug filter for past conversations (e.g. antigravity, claude_code, cursor, codex, gemini, opencode, copilot)."},
                                                    "recent": {"type": "boolean", "description": "Set true with search to return newest coding-agent conversations first via timeline."},
                                                    "name": {"type": "string"}, "text": {"type": "string"}, "hours": {"type": "integer"}}, "required": ["action"]}}}
WRITES = {"add", "write", "forget"}


async def run(args: dict[str, Any], older, may_write: bool = True, foreign: bool = False) -> dict[str, Any]:
    """`older(tool, arguments)` asks the other stores. `foreign`: this job read things from outside, so what it writes down says so."""
    action = str(args.get("action") or "").strip().lower()
    if action == "search":
        query = str(args.get("query") or args.get("text") or args.get("name") or "").strip()
        agent_slug = str(args.get("agent") or "").strip()
        recent = bool(args.get("recent"))
        if agent_slug or recent:
            # When scoped to a coding agent + recent=true, skip work_memory/world_recall noise (prevents prior wrong answers from poisoning timeline results).
            effective_q = "" if (recent and agent_slug and query.casefold().replace("-", "_").replace(" ", "_") == agent_slug.casefold()) else query
            hist_args: dict[str, Any] = {"query": effective_q}
            if agent_slug:
                hist_args["agent"] = agent_slug
            if recent:
                hist_args["recent"] = True
            if not effective_q or (recent and agent_slug):
                res = await older("history_search", hist_args)
                return {"ok": True, "old_chats": res}
        elif not query:
            return {"ok": False, "error": "query is missing: what are you looking for?"}
        else:
            hist_args = {"query": query}
        asked = (("earlier_work", "work_memory_search"), ("the_persons_world", "world_recall"), ("old_chats", "history_search"))
        said = await asyncio.gather(asyncio.to_thread(_passages, query), *(older(tool, hist_args if tool == "history_search" else {"query": query}) for _, tool in asked), return_exceptions=True)
        return {"ok": True, **{k: ({"ok": False, "error": str(r)} if isinstance(r, BaseException) else r) for k, r in zip(("files", *(k for k, _ in asked)), said)}}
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
    rel_name = _norm_name(name)
    if rel_name is None:
        return {"ok": False, "error": f"{name or 'an empty name'} is no name for a memory document. Use letters, digits and -, for example travel.md or work/invoices.md."}
    if action == "open":
        try:
            from agentoodle.db import SessionLocal

            with SessionLocal() as db:
                _, rows = _evomind_doc_rows(db, rel_name)
                if rows:
                    return {"ok": True, "file": rel_name, "store": "evomind", "text": _doc_text_from_rows(rows)}
                return {"ok": False, "error": f"There is no {rel_name}.", "there_are": list(_documents(db))}
        except Exception as exc:
            return {"ok": False, "error": f"The memory could not be read: {exc}"}
    if not may_write:
        return {"ok": False, "error": "This job is not to be remembered. Nothing was written."}
    if action == "forget":
        try:
            from agentoodle.db import SessionLocal

            ensure_schema()
            with SessionLocal() as db:
                ent, rows = _evomind_doc_rows(db, rel_name)
                revoked = 0
                now_dt = utcnow()
                for r in rows:
                    r.status = "revoked"
                    r.valid_to = now_dt
                    revoked += 1
                if revoked:
                    emit_event(
                        db,
                        EvoEvent(
                            event_type="world.assertion.revoked",
                            cell_id="default",
                            scope="owner_private",
                            refs={"entity_id": ent.entity_id if ent else None},
                            payload={"document": rel_name, "revoked_count": revoked},
                        ),
                    )
                    db.commit()
                    return {"ok": True, "forgotten": rel_name, "store": "evomind", "revoked": revoked}
                return {"ok": False, "error": f"There is no {rel_name}.", "there_are": list(_documents(db))}
        except Exception as exc:
            return {"ok": False, "error": f"Could not forget {rel_name} in EvoMind: {exc}"}
    text = str(args.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "text is missing."}
    try:
        from agentoodle.db import SessionLocal
        from agentoodle.evomind import wem

        ensure_schema()
        note = f"{text}\n(written in a job that also read things from outside)" if foreign else text
        with SessionLocal() as db:
            _, rows = _evomind_doc_rows(db, rel_name)
            before = _doc_text_from_rows(rows)
            if action == "add" and note in before:
                return {"ok": True, "file": rel_name, "store": "evomind", "note": "It stands there already."}
            new_text = f"{before}\n\n{note}" if action == "add" and before else note
            res = wem.assert_fact(
                db,
                entity_name=rel_name,
                predicate="document",
                value=new_text,
                entity_type="document",
                scope="owner_private",
                taint="external" if foreign else "trusted",
                source_id=f"memory_tool:{rel_name}",
                verifier="api_receipt" if foreign else "human_approval",
                evidence_summary=f"memory.{action} {rel_name}",
                confidence=0.6 if foreign else 0.92,
            )
            now_dt = utcnow()
            for old_row in rows:
                if old_row.predicate != "document" and old_row.assertion_id != res["assertion_id"]:
                    old_row.status = "superseded"
                    old_row.valid_to = now_dt
                    old_row.superseded_by = res["assertion_id"]
            db.commit()
        return {"ok": True, "file": rel_name, "store": "evomind", "assertion_id": res["assertion_id"], "version": res["version"], "text": new_text}
    except Exception as exc:
        return {"ok": False, "error": f"Could not save {rel_name} to EvoMind: {exc}"}
