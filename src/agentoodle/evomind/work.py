"""The work memory: every job has an anchor, every agent's findings, decisions, artifacts and results are tied to it (``part_of``) and to each other
(``builds_on``). Any agent can search it, so later jobs and other agents build on earlier work instead of starting from scratch.

Who may read and change what: evomind/access.py. How something is found: evomind/recall.py. Kept in PostgreSQL (evomind_assertions / evomind_edges).
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from datetime import timedelta, timezone
from functools import wraps
from inspect import signature
from typing import Any
from uuid import UUID

from sqlalchemy import delete, exists, or_, select
from sqlalchemy.orm import Session

from agentoodle import door
from agentoodle.evomind import access, recall
from agentoodle.evomind.contracts import EvoEvent, Scope, new_id, utcnow
from agentoodle.evomind.recall import PLAYBOOK as PLAYBOOK_KIND
from agentoodle.evomind.storage import EvoAssertion, EvoEdge, EvoEntity, EvoEvidence, EvoNamespace, EvoVector, emit_event, ensure_schema
from agentoodle.evomind.utils import scrub_everything, scrub_secrets
from agentoodle.models import Agent, Task

logger = logging.getLogger("agentoodle.memory")
WORK_KINDS = ("finding", "decision", "artifact", "result", "dataset", "note", "file")
THIS_JOB = "this job"


def _named(of: Callable[..., Any]) -> Callable[..., Any]:
    """The database is told who asks, for as long as this runs: the agent, or the platform when `everything` is meant (door.py)."""
    where = signature(of)

    @wraps(of)
    def run(db: Session, *args: Any, **kwargs: Any) -> Any:
        given = where.bind(db, *args, **kwargs).arguments
        if door.is_platform(db) and given.get("agent") is None or "everything" not in where.parameters and "agent" not in where.parameters:
            with door.platform(db):
                return of(db, *args, **kwargs)
        if given.get("agent") is None and of.__name__ in ("record_work", "create_assertion_node"):         # written by the platform itself
            with door.platform(db):
                return of(db, *args, **kwargs)
        task = given.get("task_id") or getattr(given.get("task"), "id", None)
        with door.asking(db, given.get("agent"), task, everything=bool(given.get("everything"))):
            return of(db, *args, **kwargs)

    return run


def _title(text: Any) -> str:
    return scrub_secrets(str(text or "")).strip()[:240]


def _get_or_create_entity(
    db: Session,
    *,
    name: str,
    entity_type: str = "note",
    scope: Scope = "project",
    cell_id: str = "default",
) -> EvoEntity:
    clean_name = scrub_secrets(str(name or "untitled")).strip()[:200] or "untitled"
    clean_type = str(entity_type or "note").strip().lower()[:64] or "note"
    ent = db.scalar(
        select(EvoEntity).where(
            EvoEntity.cell_id == cell_id,
            EvoEntity.scope == scope,
            EvoEntity.entity_type == clean_type,
            EvoEntity.called(clean_name),
        )
    )
    if ent is not None:
        return ent
    ent = EvoEntity(
        entity_id=new_id(),
        cell_id=cell_id,
        scope=scope,
        entity_type=clean_type,
        canonical_name=clean_name,
        aliases_json=[],
        attributes_json={},
    )
    db.add(ent)
    db.flush()
    return ent


def link_edge(
    db: Session,
    source_id: str,
    target_id: str,
    relationship: str,
    metadata: dict[str, Any] | None = None,
    *,
    cell_id: str = "default",
) -> EvoEdge | None:
    if not source_id or not target_id or source_id == target_id:
        return None
    rel = str(relationship or "related_to")[:100]
    existing = db.scalar(
        select(EvoEdge).where(
            EvoEdge.cell_id == cell_id,
            EvoEdge.source_id == source_id,
            EvoEdge.target_id == target_id,
            EvoEdge.relationship == rel,
        ).limit(1)
    )
    if existing is not None:
        return existing
    edge = EvoEdge(
        edge_id=new_id(),
        cell_id=cell_id,
        source_id=source_id,
        target_id=target_id,
        relationship=rel,
        metadata_json=dict(metadata or {}),
    )
    db.add(edge)
    db.flush()
    return edge


def _job_anchor(db: Session, task: Any, *, cell_id: str = "default") -> EvoAssertion:
    tid = str(task.id)
    existing = db.scalar(
        select(EvoAssertion).where(
            EvoAssertion.cell_id == cell_id,
            EvoAssertion.task_id == tid,
            EvoAssertion.kind == "job",
            EvoAssertion.scope == "project",
        ).limit(1)
    )
    if existing is not None:
        return existing
    label = _title(f"Job: {str(getattr(task, 'prompt', '') or '')[:200]}")
    ent = _get_or_create_entity(db, name=label, entity_type="job", scope="project", cell_id=cell_id)
    ev = EvoEvidence(
        evidence_id=new_id(),
        cell_id=cell_id,
        source_id=f"work_graph:job:{tid}",
        source_kind="work_graph:job",
        verifier="api_receipt",
        reliability=1.0,
        taint="internal",
        summary=label[:240],
    )
    db.add(ev)
    db.flush()
    anchor = EvoAssertion(
        assertion_id=new_id(),
        cell_id=cell_id,
        scope="project",
        taint="internal",
        entity_id=ent.entity_id,
        predicate="work:job",
        value_json={"prompt": scrub_secrets(str(getattr(task, "prompt", "") or ""))},
        source_id=f"work_graph:job:{tid}",
        evidence_ids_json=[ev.evidence_id],
        confidence=1.0,
        version=1,
        status="validated",
        task_id=tid,
        namespace="general",
        kind="job",
        memory_tier="work",
        metadata_json={"source": "work_graph", "label": label},
    )
    db.add(anchor)
    db.flush()
    return anchor


@_named
def record_work(
    db: Session,
    agent: Any,
    task: Any | None,
    title: str,
    summary: str,
    kind: str = "finding",
    data: dict[str, Any] | None = None,
    related_to: list[str] | None = None,
    source: str = "agent_tool",
    *,
    cell_id: str = "default",
) -> EvoAssertion:
    """One finding, decision or result, whole as it was given, tied to its job and to what it builds on."""
    clean_kind = kind if kind in WORK_KINDS else "note"
    label = _title(title) or "Untitled work"
    aid = str(agent.id) if agent is not None and getattr(agent, "id", None) is not None else None
    aname = str(getattr(agent, "name", "") or "Agentoodle")
    tid = str(task.id) if task is not None and getattr(task, "id", None) is not None else None
    ent = _get_or_create_entity(db, name=label, entity_type=clean_kind, scope="project", cell_id=cell_id)
    ev = EvoEvidence(
        evidence_id=new_id(),
        cell_id=cell_id,
        source_id=f"work_graph:{source}",
        source_kind=f"work_graph:{clean_kind}",
        verifier="api_receipt",
        reliability=0.9,
        taint="internal",
        summary=label[:240],
    )
    db.add(ev)
    db.flush()
    row = EvoAssertion(
        assertion_id=new_id(),
        cell_id=cell_id,
        scope="project",
        taint="internal",
        entity_id=ent.entity_id,
        predicate=f"work:{clean_kind}",
        value_json=scrub_everything({"summary": str(summary or ""), "data": data or {}}),
        source_id=f"work_graph:{new_id()[:12]}",
        evidence_ids_json=[ev.evidence_id],
        confidence=0.9,
        version=1,
        status="validated",
        agent_id=aid,
        task_id=tid,
        namespace="general",
        kind=clean_kind,
        memory_tier="work",
        metadata_json={"source": source, "agent_id": aid, "agent_name": aname, "label": label},
        told_by=aname,
    )
    db.add(row)
    db.flush()
    if task is not None:
        anchor = _job_anchor(db, task, cell_id=cell_id)
        link_edge(db, row.assertion_id, anchor.assertion_id, "part_of", {"agent": aname}, cell_id=cell_id)
    for raw in related_to or []:
        tgt = db.get(EvoAssertion, str(raw))
        if tgt is not None and tgt.scope in access.SHARED:
            link_edge(db, row.assertion_id, tgt.assertion_id, "builds_on", {"agent": aname}, cell_id=cell_id)
    emit_event(
        db,
        EvoEvent(
            event_type="work.recorded",
            cell_id=cell_id,
            scope="project",
            agent_id=aid or "",
            task_id=tid or "",
            refs={"assertion_id": row.assertion_id, "entity_id": ent.entity_id},
            payload={"kind": clean_kind, "label": label},
        ),
    )
    return row


def done(used: list[dict[str, Any]]) -> list[str] | str:
    """What was really done, from the record of the tools and not from what was written about it: a plan to move files was told later as files moved (2026-12-25).
    Of a long text that was handed to a tool its beginning stands here; the job itself, opened by its id, has all of it."""
    def short(args: Any) -> str:
        return ", ".join(f"{k}={str(v)[:160]}{'…' if len(str(v)) > 160 else ''}" for k, v in args.items() if not str(k).startswith("_")) if isinstance(args, dict) else str(args or "")[:160]

    lines = []
    for u in used:
        got = u.get("result")
        failed = isinstance(got, dict) and got.get("ok") is False or u.get("ok") is False
        lines.append(f"{str(u.get('name') or u.get('tool')).split('__')[-1]}({short(u.get('arguments'))}){' FAILED' if failed else ''}")
    return list(dict.fromkeys(lines)) or "nothing: no tool was used, this is only what was written"


def titles(db: Session, tz: str | None = None, newest: int = 200, but: uuid.UUID | str | None = None) -> str:
    """What the memory holds, by title and day: that something is there, not what it says. Like the index of a book, always open; the rest is found by searching."""
    from agentoodle.llm.facts import local_now
    from agentoodle.models import ChatMessage, ChatSession

    apart = select(ChatMessage.session_id).where(ChatMessage.remembered().is_(False))
    zone = local_now(tz).tzinfo
    kind = Task.trigger_json["type"].as_string()
    rows = [(t.created_at, "job", str((t.plan_json or {}).get("summary") or t.prompt), t.status) for t in db.scalars(
        select(Task).where(Task.retain_memory.is_not(False), or_(kind.is_(None), kind.not_in(("overseer", "subjob")))).order_by(Task.created_at.desc()).limit(newest * 3))]
    rows += [(s.updated_at, "chat", s.title, "") for s in db.scalars(select(ChatSession).where(ChatSession.archived.is_(False), ChatSession.id.not_in(apart)).order_by(ChatSession.updated_at.desc()).limit(newest * 3)) if str(s.id) != str(but)]
    seen: dict[tuple[str, str], str] = {}
    for at, what, title, state in sorted(rows, key=lambda r: r[0].replace(tzinfo=r[0].tzinfo or timezone.utc), reverse=True):
        title = " ".join(title.split())[:160]
        seen.setdefault((what, title.lower()), f"- {(at.replace(tzinfo=at.tzinfo or timezone.utc)).astimezone(zone):%d %b %Y} {what}{f' ({state})' if state not in ('', 'completed') else ''}: {title}")
    lines = list(seen.values())
    return "\n".join(lines[:newest]) + (f"\n({len(lines) - newest} older ones: search)" if len(lines) > newest else "")


def jobs_of(db: Session, task_id: uuid.UUID | str | None) -> tuple[set[str], set[str]]:
    """(the tasks of this job, with those it started; the tasks that were earlier runs of the same request)."""
    from agentoodle.taint import _family

    top, family = _family(db, task_id)
    if top is None:
        return set(), set()
    mine = {str(t.id) for t in family}
    same = Task.prompt == top.prompt if top.schedule_id is None else or_(Task.prompt == top.prompt, Task.schedule_id == top.schedule_id)
    runs = [i for i in db.scalars(select(Task.id).where(same).order_by(Task.created_at.desc()).limit(200)) if str(i) not in mine]
    below = db.scalars(select(Task.id).where(Task.trigger_json["parent_task_id"].as_string().in_([str(r) for r in runs]))) if runs else []
    return mine, {str(r) for r in [*runs, *below]}


def where_from(node: EvoAssertion, mine: set[str], runs: set[str]) -> str:
    """Which job a remembered thing is from. A new run took the two jobs and resumes of yesterday's run for its own and reported them as today's (2026-12-23)."""
    if node.task_id and node.task_id in mine:
        return THIS_JOB
    day = f" of {node.created_at:%d %b %Y}" if node.created_at else ""
    return f"{'an earlier run of this same request' if node.task_id in runs else 'an earlier job'}{day}: what it found, chose or saved is NOT a result of this job, and what failed or was blocked there may work now"


def _told(node: EvoAssertion, room: int | None, task_id: Any) -> str:
    from agentoodle.orchestration import shelf

    c = node.content
    text = str(c["summary"]) if c.get("summary") and not any(v for k, v in c.items() if k != "summary") else json.dumps(c, ensure_ascii=False, default=str)
    return text if room is None or task_id is None else shelf.shown(text, room, str(task_id))


def _about(node: EvoAssertion, mine: set[str], runs: set[str]) -> dict[str, Any]:
    meta = node.metadata_json or {}
    return {"id": node.assertion_id, **({"from": where_from(node, mine, runs)} if mine else {}), "kind": node.kind, "title": node.label,
            "by_agent": meta.get("agent_name"), "job_id": node.task_id, "created_at": node.created_at.isoformat() if node.created_at else None}


def _links(db: Session, ids: list[str]) -> list[tuple[str, str, str]]:
    """(one, the other, how) for every tie of these memories, from either end."""
    edges = list(db.scalars(select(EvoEdge).where(or_(EvoEdge.source_id.in_(ids), EvoEdge.target_id.in_(ids)))))
    return ([(e.source_id, e.target_id, e.relationship) for e in edges if e.source_id in ids]
            + [(e.target_id, e.source_id, f"{e.relationship} (from the other)") for e in edges if e.target_id in ids])


def _by_words(db: Session, all_of_it: Any, words: list[str], have: set[str], enough: int, mine: set[str]) -> list[EvoAssertion]:
    """Those with the most of these words first, then the newest; as many as the page can need. The words are looked for in memory, and only what is shown is read whole:
    the database read the text of every memory again for each question, a fifth of a second (2026-12-26)."""
    rows = {(i, mark): task for i, mark, task in db.execute(all_of_it.with_only_columns(EvoAssertion.assertion_id, recall.version_of(db), EvoAssertion.task_id)) if i not in have}
    found = recall._SAID.points(list(rows), [(w, 1.0) for w in words], lambda missing: [(m, f"{label}\n{raw}") for m, (label, raw) in recall._read(db, missing).items()])
    best = sorted(found, key=lambda k: (bool(mine) and str(rows[k]) not in mine, -found[k]))[:enough]
    whole = {n.assertion_id: n for n in db.scalars(select(EvoAssertion).where(EvoAssertion.assertion_id.in_([i for i, _ in best])))} if best else {}
    return [whole[i] for i, _ in best if i in whole]


@_named
def search_work(db: Session, query: str = "", limit: int = 8, task_id: uuid.UUID | str | None = None, agent: Agent | None = None, start: int = 0,
                everything: bool = False) -> list[dict[str, Any]]:
    """Memories by meaning and by words, in what they say and not only in their title (2026-12-25: an agent that asked with other words than the title's found
    nothing, asked again, and was stopped for repeating itself). Without a query the newest."""
    all_of_it = select(EvoAssertion).where(access.alive(), access.readable(db, agent, task_id, everything=everything), EvoAssertion.kind != PLAYBOOK_KIND).order_by(EvoAssertion.created_at.desc())
    limit, start = max(1, min(int(limit or 8), 30)), max(0, int(start or 0))
    mine, runs = jobs_of(db, task_id)
    words = list(dict.fromkeys(w for w in query.lower().split() if len(w) > 2))
    if words:
        rows = recall.relevant(db, agent, query, limit=start + limit + 1, task_id=task_id, everything=everything)
        have = {n.assertion_id for n in rows}
        # When what is near in meaning fills the page already, the rest can only add what this job itself found, which comes first.
        full = len(rows) >= start + limit
        if mine or not full:
            rows += _by_words(db, all_of_it.where(EvoAssertion.task_id.in_(mine)) if full else all_of_it, words, have, start + limit, mine)
    else:
        rows = list(db.scalars(all_of_it.limit(start + limit)))
    if mine:                                            # what this job itself found comes first
        rows.sort(key=lambda n: n.task_id not in mine)
    page = rows[start:start + limit]
    ties: dict[str, int] = {}
    for one, _, _ in _links(db, [n.assertion_id for n in page]) if page else []:
        ties[one] = ties.get(one, 0) + 1
    return [{**_about(n, mine, runs), "summary": _told(n, 1500, task_id), "linked": ties.get(n.assertion_id, 0)} for n in page]


@_named
def open_memory(db: Session, memory_id: str, agent: Agent | None = None, task_id: uuid.UUID | str | None = None, everything: bool = False) -> dict[str, Any]:
    """One memory whole, and what it is tied to: from there the agent goes on. The number of a job opens the job as it went."""
    may = (access.alive(), access.readable(db, agent, task_id, everything=everything))
    node = db.scalar(select(EvoAssertion).where(EvoAssertion.assertion_id == str(memory_id), *may))
    mine, runs = jobs_of(db, task_id)
    if node is None:
        try:
            job = db.get(Task, uuid.UUID(str(memory_id)))
        except ValueError:
            job = None
        if job is not None and (everything or access.sees_job(db, agent, job, task_id) or access.HELPER.get() is None and str(job.id) in mine | runs):
            from agentoodle.overseer.playbook import run_of

            return {"ok": True, "id": str(job.id), "kind": "job", "title": job.prompt, "status": job.status, "content": run_of(db, job)[0],
                    "result": (job.result or {}).get("final_output") or job.error if isinstance(job.result, dict) else job.error}
        return {"ok": False, "error": "There is no memory with this id that you may read. Ids stand in what a search returned."}
    ties = _links(db, [node.assertion_id])
    seen = {n.assertion_id: n for n in db.scalars(select(EvoAssertion).where(EvoAssertion.assertion_id.in_([other for _, other, _ in ties]), *may))}
    linked = [{"id": other, "how": how, "kind": seen[other].kind, "title": seen[other].label} for _, other, how in ties if other in seen]
    return {"ok": True, **_about(node, mine, runs), "content": _told(node, None, None), "linked": linked}


@_named
def change_memory(db: Session, memory_id: str, agent: Agent, task_id: uuid.UUID | str | None = None, title: str = "", text: str = "", forget: bool = False, why: str = "") -> dict[str, Any]:
    """An agent puts right what is wrong in memory, or lets go of it."""
    from agentoodle.services.audit import record_audit

    mine, runs = jobs_of(db, task_id)
    node = db.get(EvoAssertion, str(memory_id))
    allowed = node is not None and access.may_change(agent, node, mine | runs)              # also one that was forgotten: it can be brought back
    if node is None or not allowed and db.scalar(select(EvoAssertion.assertion_id).where(EvoAssertion.assertion_id == str(memory_id), access.alive(), access.readable(db, agent, task_id))) is None:
        return {"ok": False, "error": "There is no memory with this id that you may read. Ids stand in what a search returned."}
    if node.kind == PLAYBOOK_KIND:
        return {"ok": False, "error": "This is a guide the agents write from what their runs taught them; it changes with the next run."}
    if not allowed:
        return {"ok": False, "error": "Another job wrote this. Record what you found instead and name this id in related_to."}
    if not forget and not title.strip() and not text.strip():
        return {"ok": False, "error": "Give the new title or summary, or forget=true."}
    access.forget(node, agent, why) if forget else access.change(node, agent, title, text, why)
    record_audit(db, "memory.forgotten" if forget else "memory.changed", "memory_node", node.assertion_id, {"title": node.label, "why": why, "task_id": str(task_id or "")}, actor_type="agent", actor_id=str(agent.id))
    db.flush()
    return {"ok": True, "id": node.assertion_id, "title": node.label, "done": "forgotten; it can be brought back for 30 days" if forget else "changed; what stood there before is kept with it"}


@_named
def remember_shared(
    db: Session,
    label: str,
    content: dict[str, Any],
    node_type: str = "fact",
    memory_type: str = "wem",
    days: int | None = None,
    provenance: dict[str, Any] | None = None,
    *,
    cell_id: str = "default",
) -> EvoAssertion:
    """One memory every agent and the chat can read (playbooks, the profile of the person). The same label and kind is updated in place, whole."""
    clean_label = _title(label) or "note"
    ent = _get_or_create_entity(db, name=clean_label, entity_type=node_type, scope="project", cell_id=cell_id)
    now_dt = utcnow()
    expires = now_dt + timedelta(days=days) if days else None
    existing = db.scalar(
        select(EvoAssertion).where(
            EvoAssertion.cell_id == cell_id,
            EvoAssertion.entity_id == ent.entity_id,
            EvoAssertion.kind == node_type[:64],
            EvoAssertion.status == "validated",
        ).limit(1)
    )
    clean_val = scrub_everything(content)
    if existing is not None:
        existing.value_json = clean_val
        existing.valid_to = expires
        existing.recorded_at = now_dt
        existing.version = int(existing.version or 1) + 1
        existing.metadata_json = {**(existing.metadata_json or {}), "label": clean_label, **(provenance or {})}
        db.flush()
        return existing
    ev = EvoEvidence(
        evidence_id=new_id(),
        cell_id=cell_id,
        source_id=str((provenance or {}).get("source") or f"shared:{node_type}"),
        source_kind=f"shared:{node_type}",
        verifier="api_receipt",
        reliability=0.95,
        taint="internal",
        summary=clean_label[:240],
    )
    db.add(ev)
    db.flush()
    row = EvoAssertion(
        assertion_id=new_id(),
        cell_id=cell_id,
        scope="project",
        taint="internal",
        entity_id=ent.entity_id,
        predicate=f"{memory_type}:{node_type}"[:120],
        value_json=clean_val,
        source_id=str((provenance or {}).get("source") or f"shared:{node_type}")[:160],
        evidence_ids_json=[ev.evidence_id],
        confidence=1.0,
        version=1,
        status="validated",
        namespace="general",
        kind=node_type[:64],
        memory_tier=memory_type[:24],
        valid_from=now_dt,
        valid_to=expires,
        metadata_json={"label": clean_label, **(provenance or {})},
    )
    db.add(row)
    db.flush()
    return row


def create_failure(db: Session, task: Any, said: dict[str, Any], *, cell_id: str = "default") -> EvoAssertion:
    """One thing that went wrong, tied to the job it went wrong in (evomind/failures.py)."""
    label = _title(said["attempted"]) or "Something that failed"
    ent = _get_or_create_entity(db, name=label, entity_type="failure", scope="project", cell_id=cell_id)
    agents = [str(a) for a in getattr(task, "agent_ids", None) or []]
    row = EvoAssertion(assertion_id=new_id(), cell_id=cell_id, scope="project", taint="internal", entity_id=ent.entity_id, predicate="work:failure", value_json=scrub_everything(said),
                       source_id=f"work_graph:{new_id()[:12]}", evidence_ids_json=[], confidence=0.5, version=1, status="validated", agent_id=None, task_id=str(task.id), namespace="general",
                       kind="failure", memory_tier="work", metadata_json={"source": "learning", "label": label, "by_agents": agents}, domain="work", memory=["work.failures"], cognitive_type="reflective",
                       origin="experienced", told_by="learning")
    db.add(row)
    db.flush()
    link_edge(db, row.assertion_id, _job_anchor(db, task, cell_id=cell_id).assertion_id, "part_of", {}, cell_id=cell_id)
    return row


@_named
def complete_episode(db: Session, task: Any, about: dict[str, Any]) -> None:
    """How the job went as a whole, with its node: who asked, what came of it and who checked it. The single steps stay in the event log and are found there by the number of the job."""
    node = _job_anchor(db, task)
    node.value_json = {**node.content, "episode": scrub_everything(about)}
    node.recorded_at = utcnow()


@_named
def create_assertion_node(
    db: Session,
    agent_id: UUID | None,
    payload: Any,
    scope: str = "private",
    provenance: dict[str, Any] | None = None,
    *,
    cell_id: str = "default",
) -> dict[str, Any]:
    """Create an EvoMind assertion backing the `/agents/{id}/memory` and `/memory/shared` APIs."""
    evo_scope: Scope = "project" if scope == "shared" else "agent_private"
    label = _title(getattr(payload, "label", "")) or "memory"
    kind = str(getattr(payload, "node_type", "") or "note")[:64]
    mt = "work" if scope == "shared" else str(getattr(payload, "memory_type", "") or "wem")[:24]
    ent = _get_or_create_entity(db, name=label, entity_type=kind, scope=evo_scope, cell_id=cell_id)
    ev = EvoEvidence(
        evidence_id=new_id(),
        cell_id=cell_id,
        source_id=str((provenance or {}).get("source") or "api"),
        source_kind="api",
        verifier="api_receipt",
        reliability=float(getattr(payload, "confidence", 0.8) or 0.8),
        taint="internal",
        summary=label[:240],
    )
    db.add(ev)
    db.flush()
    row = EvoAssertion(
        assertion_id=new_id(),
        cell_id=cell_id,
        scope=evo_scope,
        taint="internal",
        entity_id=ent.entity_id,
        predicate=f"{mt}:{kind}"[:120],
        value_json=scrub_everything(getattr(payload, "content", {}) or {}),
        source_id=str((provenance or {}).get("source") or "api")[:160],
        evidence_ids_json=[ev.evidence_id],
        confidence=max(0.0, min(1.0, float(getattr(payload, "confidence", 0.8) or 0.8))),
        version=1,
        status="validated",
        agent_id=str(agent_id) if agent_id else None,
        task_id=str(payload.task_id) if getattr(payload, "task_id", None) else None,
        namespace="general",
        kind=kind,
        memory_tier=mt,
        valid_to=getattr(payload, "expires_at", None),
        metadata_json={"label": label, **(provenance or {})},
    )
    db.add(row)
    db.commit()
    return {
        "id": row.assertion_id,
        "agent_id": row.agent_id,
        "task_id": row.task_id,
        "scope": scope,
        "memory_type": mt,
        "node_type": kind,
        "label": label,
        "content": row.value_json or {},
        "provenance": row.metadata_json or {},
        "confidence": row.confidence,
        "created_at": row.created_at,
        "expires_at": row.valid_to,
    }


@_named
def traverse_graph(db: Session, start_id: str, depth: int = 2, agent: Agent | None = None) -> dict[str, Any]:
    """What a memory is tied to, step by step. For an agent only over memories it may read; {} when it may not read the first."""
    may = [access.alive(), *([access.readable(db, agent)] if agent is not None else [])]

    def read(ids: set[str]) -> dict[str, EvoAssertion]:
        return {n.assertion_id: n for n in db.scalars(select(EvoAssertion).where(EvoAssertion.assertion_id.in_(ids), *may))} if ids else {}

    nodes = read({str(start_id)})
    edges: dict[str, EvoEdge] = {}
    level = set(nodes)
    for _ in range(max(1, min(depth, 5))):
        ties = list(db.scalars(select(EvoEdge).where(or_(EvoEdge.source_id.in_(level), EvoEdge.target_id.in_(level))))) if level else []
        new = read({i for e in ties for i in (e.source_id, e.target_id)} - set(nodes))
        nodes.update(new)
        edges.update({e.edge_id: e for e in ties if e.source_id in nodes and e.target_id in nodes})
        level = set(new)
    return {"nodes": [{**_about(n, set(), set()), "scope": n.scope, "content": n.content, "confidence": n.confidence} for n in nodes.values()],
            "edges": [{"id": e.edge_id, "from": e.source_id, "to": e.target_id, "relationship": e.relationship} for e in edges.values()]}


def ensure_namespace(
    db: Session,
    name: str,
    *,
    kind: str = "integration",
    connection_id: Any = None,
    description: str = "",
    cell_id: str = "default",
) -> EvoNamespace:
    existing = db.get(EvoNamespace, name)
    if existing is not None:
        return existing
    ns = EvoNamespace(
        name=name,
        cell_id=cell_id,
        kind=kind,
        connection_id=str(connection_id) if connection_id else None,
        description=description,
    )
    db.add(ns)
    db.flush()
    return ns


@_named
def remove(db: Session, ids: list[str]) -> None:
    """These memories are gone, with their ties, their vectors, the note of them in the event log and what nothing else refers to."""
    from agentoodle.cognition.memory import content_hash
    from agentoodle.cognition.models import Episode

    db.execute(delete(Episode).where(Episode.kind == "memory.recorded", Episode.content_hash.in_([content_hash("mem", i) for i in ids])))
    rows = list(db.execute(select(EvoAssertion.entity_id, EvoAssertion.evidence_ids_json).where(EvoAssertion.assertion_id.in_(ids))))
    db.execute(delete(EvoEdge).where(or_(EvoEdge.source_id.in_(ids), EvoEdge.target_id.in_(ids))))
    db.execute(delete(EvoVector).where(EvoVector.assertion_id.in_(ids)))
    db.execute(delete(EvoAssertion).where(EvoAssertion.assertion_id.in_(ids)))
    db.execute(delete(EvoEvidence).where(EvoEvidence.evidence_id.in_([e for _, proofs in rows for e in proofs or []])))
    db.execute(delete(EvoEntity).where(EvoEntity.entity_id.in_({e for e, _ in rows}), ~exists().where(EvoAssertion.entity_id == EvoEntity.entity_id)))


@_named
def purge_expired(db: Session, *, cell_id: str = "default") -> int:
    """Memories whose time is over and those an agent let go of 30 days ago are deleted, so that the tables and every search stay fast; then EvoMind's own consolidation.
    The history of a fact about the world (kind "assertion") stays: that it was true once is what it is kept for."""
    from agentoodle.evomind import consolidate

    ensure_schema(db.get_bind())
    ids = list(db.scalars(select(EvoAssertion.assertion_id).where(EvoAssertion.cell_id == cell_id, EvoAssertion.kind != "assertion", EvoAssertion.valid_to < utcnow(),
                                                                  EvoAssertion.status.in_(("validated", access.FORGOTTEN))).limit(5000)))
    if ids:
        remove(db, ids)
    return len(ids) + int(consolidate.run_consolidation(db, cell_id=cell_id).get("expired_patches") or 0)


# ------------------------------------------------------------------ read ahead
# The first search after a start read every stored vector from the database while somebody waited (5 to 20 seconds, 2026-12-26). The worker reads them once by itself, beside its
# work, and makes the vectors of what a job wrote down as soon as the job is over. Everything is read here; what an agent may see is decided at its own search.
_one_at_a_time = threading.Lock()


def read_ahead(after_a_job: bool = False) -> None:
    if not _one_at_a_time.acquire(blocking=not after_a_job):
        return
    try:
        from agentoodle.cognition import histories, memory
        from agentoodle.db import PlatformSession

        began, made = time.monotonic(), 0
        try:
            while True:
                with PlatformSession() as db:
                    if not (n := recall.fill(db)):
                        break
                    made += n
        except Exception as exc:  # noqa: BLE001 - then the searches make them, some at a time
            logger.warning("vectors of memories were not made: %s: %s", type(exc).__name__, str(exc)[:200])
        searches = [lambda db: search_work(db, "earlier work", 1, everything=True)]
        if not after_a_job:
            searches += [lambda db: memory.recall(db, "earlier work"), lambda db: histories.search(db, "earlier work")]
        for search in searches:
            try:
                with PlatformSession() as db:
                    search(db)
            except Exception as exc:  # noqa: BLE001 - then the first search reads them
                logger.warning("memory was not read ahead: %s: %s", type(exc).__name__, str(exc)[:200])
        logger.info("memory read ahead in %.1f s, %d new vectors", time.monotonic() - began, made)
    finally:
        _one_at_a_time.release()


def warm_begin(*, after_a_job: bool = False) -> None:
    from agentoodle.db import engine

    if not after_a_job:
        try:
            ensure_schema()
        except Exception as exc:  # noqa: BLE001 - said, and the first write tries again
            logger.warning("the tables of the memory could not be looked at: %s", str(exc)[:200])
    if engine.dialect.name == "postgresql":
        threading.Thread(target=read_ahead, args=(after_a_job,), daemon=True, name="memory-ahead").start()
