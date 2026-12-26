"""Shared work-memory graph.

Every job gets an anchor node; every agent's findings, decisions, artifacts and
results become shared nodes linked to that anchor (``part_of``) and to each
other (``related_to`` / ``builds_on``). Any agent can search it, so later jobs
and other agents build on earlier work instead of starting from scratch.
Stored in PostgreSQL as relational nodes and edges (memory_nodes / memory_edges).
"""
from __future__ import annotations

import json
import uuid
from datetime import timezone
from typing import Any

from sqlalchemy import String, cast, or_, select
from sqlalchemy.orm import Session

from agentoodle.memory import access
from agentoodle.memory.texts import Texts
from agentoodle.models import Agent, MemoryEdge, MemoryNode, Task

WORK_KINDS = ("finding", "decision", "artifact", "result", "dataset", "note", "file")


def _job_anchor(db: Session, task: Task) -> MemoryNode:
    anchor = db.scalar(select(MemoryNode).where(MemoryNode.task_id == task.id, MemoryNode.node_type == "job",
                                                MemoryNode.scope == "shared").limit(1))
    if anchor:
        return anchor
    anchor = MemoryNode(agent_id=None, task_id=task.id, scope="shared", memory_type="shared", node_type="job",
                        label=f"Job: {task.prompt[:200]}", content={"prompt": task.prompt},
                        provenance={"task_id": str(task.id), "source": "work_graph"}, confidence=1.0)
    db.add(anchor)
    db.flush()
    return anchor


def record_work(db: Session, agent: Agent, task: Task | None, title: str, summary: str, kind: str = "finding",
                data: dict[str, Any] | None = None, related_to: list[str] | None = None,
                source: str = "agent_tool") -> MemoryNode:
    kind = kind if kind in WORK_KINDS else "note"
    node = MemoryNode(agent_id=None, task_id=task.id if task else None, scope="shared", memory_type="shared",
                      node_type=kind, label=title.strip()[:240] or "Untitled work",
                      content={"summary": summary, "data": data or {}},
                      provenance={"agent_id": str(agent.id), "agent_name": agent.name,
                                  "task_id": str(task.id) if task else None, "source": source},
                      confidence=0.9)
    db.add(node)
    db.flush()
    if task:
        db.add(MemoryEdge(source_node_id=node.id, target_node_id=_job_anchor(db, task).id, relationship="part_of",
                          metadata_json={"agent": agent.name}))
    for raw in related_to or []:
        try:
            target = db.get(MemoryNode, uuid.UUID(str(raw)))
        except ValueError:
            target = None
        if target and target.scope == "shared":
            db.add(MemoryEdge(source_node_id=node.id, target_node_id=target.id, relationship="builds_on",
                              metadata_json={"agent": agent.name}))
    db.flush()
    return node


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


THIS_JOB = "this job"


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


def where_from(node: MemoryNode, mine: set[str], runs: set[str]) -> str:
    """Which job a remembered thing is from. A new run took the two jobs and resumes of yesterday's run for its own and reported them as today's (2026-12-23)."""
    if node.task_id is not None and str(node.task_id) in mine:
        return THIS_JOB
    day = f" of {node.created_at:%d %b %Y}" if node.created_at else ""
    return f"{'an earlier run of this same request' if str(node.task_id) in runs else 'an earlier job'}{day}: what it found, chose or saved is NOT a result of this job, and what failed or was blocked there may work now"


def _told(node: MemoryNode, room: int | None, task_id: Any) -> str:
    from agentoodle.orchestration import shelf

    c = node.content or {}
    text = str(c["summary"]) if c.get("summary") and not any(v for k, v in c.items() if k != "summary") else json.dumps(c, ensure_ascii=False, default=str)
    return text if room is None or task_id is None else shelf.shown(text, room, str(task_id))


def _links(db: Session, ids: list[uuid.UUID]) -> list[tuple[uuid.UUID, uuid.UUID, str]]:
    """(one, the other, how) for every tie of these memories, from either end."""
    edges = list(db.scalars(select(MemoryEdge).where(or_(MemoryEdge.source_node_id.in_(ids), MemoryEdge.target_node_id.in_(ids)))))
    return ([(e.source_node_id, e.target_node_id, e.relationship) for e in edges if e.source_node_id in ids]
            + [(e.target_node_id, e.source_node_id, f"{e.relationship} (from the other)") for e in edges if e.target_node_id in ids])


_SAID = Texts()


def _by_words(db: Session, all_of_it, words: list[str], have: set[uuid.UUID], enough: int, mine) -> list[MemoryNode]:
    """Those with the most of these words first, then the newest; as many as the page can need. The words are looked for in memory, and only what is shown is read whole:
    the database read the text of every memory again for each question, a fifth of a second (2026-12-26)."""
    from agentoodle.memory.manager import version_of

    rows = {(i, mark): task for i, mark, task in db.execute(all_of_it.with_only_columns(MemoryNode.id, version_of(db), MemoryNode.task_id)) if i not in have}
    marks = {i: (i, mark) for i, mark in rows}

    def load(missing: list) -> list:
        return [(marks[i], f"{label}\n{said}") for i, label, said in db.execute(
            select(MemoryNode.id, MemoryNode.label, cast(MemoryNode.content, String)).where(MemoryNode.id.in_([i for i, _ in missing])))]
    found = _SAID.points(list(rows), [(w, 1.0) for w in words], load)
    best = sorted(found, key=lambda k: (bool(mine) and str(rows[k]) not in mine, -found[k]))[:enough]
    whole = {n.id: n for n in db.scalars(select(MemoryNode).where(MemoryNode.id.in_([i for i, _ in best])))} if best else {}
    return [whole[i] for i, _ in best if i in whole]


def search_work(db: Session, query: str = "", limit: int = 8, task_id: uuid.UUID | str | None = None, agent: Agent | None = None, start: int = 0,
                everything: bool = False) -> list[dict[str, Any]]:
    """Memories by meaning and by words, in what they say and not only in their title (2026-12-25: an agent that asked with other words than the title's found
    nothing, asked again, and was stopped for repeating itself). Without a query the newest."""
    from agentoodle.memory.manager import PLAYBOOK, memory_manager

    all_of_it = select(MemoryNode).where(access.alive(), access.readable(db, agent, task_id, everything=everything), MemoryNode.node_type != PLAYBOOK).order_by(MemoryNode.created_at.desc())
    limit, start = max(1, min(int(limit or 8), 30)), max(0, int(start or 0))
    mine, runs = jobs_of(db, task_id)
    words = list(dict.fromkeys(w for w in query.lower().split() if len(w) > 2))
    if words:
        rows = memory_manager.relevant(db, agent, query, limit=1000, only_matches=True, task_id=task_id, everything=everything)
        have = {n.id for n in rows}
        # When what is near in meaning fills the page already, the rest can only add what this job itself found, which comes first.
        full = len(rows) >= start + limit
        if mine or not full:
            rows += _by_words(db, all_of_it.where(MemoryNode.task_id.in_([uuid.UUID(m) for m in mine])) if full else all_of_it, words, have, start + limit, mine)
    else:
        rows = list(db.scalars(all_of_it.limit(start + limit)))
    if mine:                                            # what this job itself found comes first
        rows.sort(key=lambda n: str(n.task_id) not in mine)
    page = rows[start:start + limit]
    ties: dict[uuid.UUID, int] = {}
    for one, _, _ in _links(db, [n.id for n in page]) if page else []:
        ties[one] = ties.get(one, 0) + 1
    return [{"id": str(n.id), **({"from": where_from(n, mine, runs)} if mine else {}), "kind": n.node_type, "title": n.label, "summary": _told(n, 1500, task_id),
             "by_agent": (n.provenance or {}).get("agent_name"), "job_id": str(n.task_id) if n.task_id else None,
             "created_at": n.created_at.isoformat() if n.created_at else None, "linked": ties.get(n.id, 0)} for n in page]


def _one(db: Session, memory_id: Any, *where: Any) -> MemoryNode | None:
    try:
        return db.scalar(select(MemoryNode).where(MemoryNode.id == uuid.UUID(str(memory_id)), *where))
    except ValueError:
        return None


def open_memory(db: Session, memory_id: str, agent: Agent | None = None, task_id: uuid.UUID | str | None = None, everything: bool = False) -> dict[str, Any]:
    """One memory whole, and what it is tied to: from there the agent goes on. The number of a job opens the job as it went."""
    may = (access.alive(), access.readable(db, agent, task_id, everything=everything))
    node = _one(db, memory_id, *may)
    mine, runs = jobs_of(db, task_id)
    if node is None:
        try:
            job = db.get(Task, uuid.UUID(str(memory_id)))
        except ValueError:
            job = None
        if job is not None and (everything or access.knows_all(agent) or str(job.id) in mine | runs):
            from agentoodle.overseer.playbook import run_of

            return {"ok": True, "id": str(job.id), "kind": "job", "title": job.prompt, "status": job.status, "content": run_of(db, job)[0],
                    "result": (job.result or {}).get("final_output") or job.error if isinstance(job.result, dict) else job.error}
        return {"ok": False, "error": "There is no memory with this id that you may read. Ids stand in what a search returned."}
    ties = _links(db, [node.id])
    seen = {n.id: n for n in db.scalars(select(MemoryNode).where(MemoryNode.id.in_([other for _, other, _ in ties]), *may))}
    linked = [{"id": str(other), "how": how, "kind": seen[other].node_type, "title": seen[other].label} for _, other, how in ties if other in seen]
    return {"ok": True, "id": str(node.id), **({"from": where_from(node, mine, runs)} if mine else {}), "kind": node.node_type, "title": node.label, "content": _told(node, None, None),
            "by_agent": (node.provenance or {}).get("agent_name"), "job_id": str(node.task_id) if node.task_id else None,
            "created_at": node.created_at.isoformat() if node.created_at else None, "linked": linked}


def change_memory(db: Session, memory_id: str, agent: Agent, task_id: uuid.UUID | str | None = None, title: str = "", text: str = "", forget: bool = False, why: str = "") -> dict[str, Any]:
    """An agent puts right what is wrong in memory, or lets go of it."""
    from agentoodle.memory.manager import PLAYBOOK
    from agentoodle.services.audit import record_audit

    mine, runs = jobs_of(db, task_id)
    node = _one(db, memory_id)
    allowed = node is not None and access.may_change(agent, node, mine | runs)              # also one that was forgotten: it can be brought back
    if node is None or not allowed and _one(db, memory_id, access.alive(), access.readable(db, agent, task_id)) is None:
        return {"ok": False, "error": "There is no memory with this id that you may read. Ids stand in what a search returned."}
    if node.node_type == PLAYBOOK:
        return {"ok": False, "error": "This is a guide the agents write from what their runs taught them; it changes with the next run."}
    if not allowed:
        return {"ok": False, "error": "Another job wrote this. Record what you found instead and name this id in related_to."}
    if not forget and not title.strip() and not text.strip():
        return {"ok": False, "error": "Give the new title or summary, or forget=true."}
    access.forget(node, agent, why) if forget else access.change(node, agent, title, text, why)
    record_audit(db, "memory.forgotten" if forget else "memory.changed", "memory_node", str(node.id), {"title": node.label, "why": why, "task_id": str(task_id or "")}, actor_type="agent", actor_id=str(agent.id))
    db.flush()
    return {"ok": True, "id": str(node.id), "title": node.label, "done": "forgotten; it can be brought back for 30 days" if forget else "changed; what stood there before is kept with it"}
