"""Agentoodle Memory Tool — 100% EvoMind-only (WEM bi-temporal assertions + CDM decision patches).

Zero legacy flat `.md` files, zero `.earlier` backups, zero dual-writes.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any

from sqlalchemy import or_, select

from agentoodle.evomind.contracts import EvoEvent, utcnow
from agentoodle.evomind.storage import EvoAssertion, EvoEntity, emit_event, ensure_schema

ALWAYS = ("owner.md", "memory.md")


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


def at_hand() -> str:
    """Standing EvoMind WEM owner memories placed in front of every agent."""
    try:
        from agentoodle.db import SessionLocal

        with SessionLocal() as db:
            rows = db.execute(
                select(EvoAssertion, EvoEntity.canonical_name)
                .join(EvoEntity, EvoEntity.entity_id == EvoAssertion.entity_id)
                .where(
                    EvoAssertion.cell_id == "default",
                    EvoAssertion.scope == "owner_private",
                    EvoAssertion.status == "validated",
                    EvoAssertion.valid_to.is_(None),
                    or_(
                        EvoAssertion.source_id.like("memory_tool:%"),
                        EvoAssertion.source_id.like("owner_doc:%"),
                        EvoAssertion.source_id.like("owner_fact:%"),
                        EvoAssertion.source_id == "api",
                    ),
                )
                .order_by(EvoAssertion.recorded_at.desc())
                .limit(30)
            ).all()
            if rows:
                lines = [f"- {ent_name} · {a.predicate}: {str(a.value_json)[:280]}" for a, ent_name in rows]
                return "### EvoMind owner memory\n" + "\n".join(lines)
    except Exception:
        pass
    return ""


SPEC = {"type": "function", "function": {
    "name": "memory",
    "description": "What is known from before in EvoMind, and what later work needs. Standing owner memories stand in front of you already. Choose an action:\n"
                   "- search: look for `query` in EvoMind world assertions, decision patches, earlier work, and old coding-agent chats. "
                   "For the last/latest/recent conversation with a coding agent (Antigravity, Claude Code, Cursor, Codex, Gemini, OpenCode…), "
                   "pass `agent` (exact slug, e.g. `antigravity`, `claude_code`) and `recent=true` (you may leave `query` empty) — returns newest sessions directly in `old_chats`.\n"
                   "- open: the whole of `name` (a memory document name, or the id of an earlier result that search gave you).\n"
                   "- jobs: the record of all jobs of the last `hours` (24 when not given): what was done and when, newest first.\n"
                   "- noticed: what the watching part of the platform wrote down.\n"
                   "- add: put `text` at the end of EvoMind document `name` (created when missing).\n"
                   "- write: `text` is the whole new version of EvoMind document `name` (old version stays in bi-temporal history).\n"
                   "- forget: revoke EvoMind document `name`.\n"
                   "Worth keeping: what the person likes, decided or corrected; facts that stay true; a way of working that did or did not succeed.",
    "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["search", "open", "jobs", "noticed", "add", "write", "forget"]}, "query": {"type": "string"},
                                                    "agent": {"type": "string", "description": "Optional coding-agent slug filter for past conversations (e.g. antigravity, claude_code, cursor, codex, gemini, opencode, copilot)."},
                                                    "recent": {"type": "boolean", "description": "Set true with search to return newest coding-agent conversations first via timeline."},
                                                    "name": {"type": "string"}, "text": {"type": "string"}, "hours": {"type": "integer"}}, "required": ["action"]}}}
WRITES = {"add", "write", "forget"}


async def run(args: dict[str, Any], older, may_write: bool = True, foreign: bool = False) -> dict[str, Any]:
    """Run an EvoMind memory action (`search`, `open`, `jobs`, `noticed`, `add`, `write`, `forget`)."""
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
            asked = (("earlier_work", "work_memory_search"), ("the_persons_world", "world_recall"), ("old_chats", "history_search"))
            said = await asyncio.gather(*(older(tool, hist_args if tool == "history_search" else {"query": query}) for _, tool in asked), return_exceptions=True)
            out: dict[str, Any] = {"ok": True, **{k: ({"ok": False, "error": str(r)} if isinstance(r, BaseException) else r) for (k, _), r in zip(asked, said)}}
        else:
            if not query:
                return {"ok": False, "error": "query is missing: what are you looking for?"}
            asked = (("earlier_work", "work_memory_search"), ("the_persons_world", "world_recall"), ("old_chats", "history_search"))
            said = await asyncio.gather(*(older(tool, {"query": query}) for _, tool in asked), return_exceptions=True)
            out = {"ok": True, **{k: ({"ok": False, "error": str(r)} if isinstance(r, BaseException) else r) for (k, _), r in zip(asked, said)}}
        try:
            from agentoodle.db import SessionLocal
            from agentoodle.evomind import cdm, wem

            with SessionLocal() as db:
                out["evomind_world"] = wem.current_assertions(
                    db,
                    query=query,
                    cell_id="default",
                    allowed_scopes=["owner_private", "project", "agent_private", "collective"],
                    limit=10,
                )
                out["evomind_patches"] = cdm.find_applicable_patches(db, situation=query, cell_id="default", limit=5)
        except Exception as exc:
            out["evomind_error"] = str(exc)
        return out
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
                doc_names = list(db.scalars(
                    select(EvoEntity.canonical_name)
                    .join(EvoAssertion, EvoAssertion.entity_id == EvoEntity.entity_id)
                    .where(
                        EvoEntity.cell_id == "default",
                        EvoEntity.scope == "owner_private",
                        EvoEntity.entity_type == "document",
                        EvoAssertion.status == "validated",
                        EvoAssertion.valid_to.is_(None),
                    )
                    .distinct()
                    .order_by(EvoEntity.canonical_name.asc())
                ))
                return {"ok": False, "error": f"There is no {rel_name}.", "there_are": doc_names}
        except Exception as exc:
            return {"ok": False, "error": f"EvoMind read failed: {exc}"}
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
                return {"ok": False, "error": f"There is no {rel_name}."}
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
