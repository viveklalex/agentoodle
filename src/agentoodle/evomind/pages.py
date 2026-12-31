"""What the memory pages show the person (docs/evomind-unified-memory-plan.md, section 8 and 10.9): the drawers with what lies in them, the ten memories of every agent, and who read what.

Nothing is kept here. Whatever store something lies in, it is shown in the one form: id, title, text, when, where from. What is private is shown only to the person after they signed in as the owner."""
from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import String, and_, cast, func, or_, select
from sqlalchemy.orm import Session

from agentoodle.evomind import access, catalogue, shared
from agentoodle.evomind.seal import STRICT_CLASSES
from agentoodle.evomind.storage import EvoAssertion, EvoContradiction, EvoEdge, EvoRule
from agentoodle.models import Agent, AgentSchedule, ExecutionEvent, Task
from agentoodle.timeutil import aware

UNSORTED = "unsorted"
PAGE = 40
LOCKED = {"locked": True, "title": "Private: sign in as the owner to read it", "text": "", "told_by": ""}
TEN = [("episodic", "Episodes", "its runs: steps, decisions, errors, outcome"), ("temporal", "What was", "what held once and was replaced"), ("provenance", "Origins", "memories whose origin is known: who said it, which job"),
       ("entity", "Things", "tools and files its jobs worked with"), ("relationship", "Links", "how its memories are connected"), ("prospective", "Ahead", "jobs it has open and work it is to do at a time"),
       ("failure", "Failures", "what it tried, what went wrong, what worked"), ("collective", "Shared", "what it gave to others and what of others it used"),
       ("reflective", "Its own record", "how its answers held when somebody else checked them"), ("context", "At hand", "what its running jobs hold now")]


def _iso(t: datetime | None) -> str | None:
    return aware(t).isoformat() if t else None


# ------------------------------------------------------------------------------------------------ the drawers
def _elsewhere() -> dict[str, tuple[Any, Any, Any, Callable[[Any], dict[str, Any]]]]:
    """Memories that are kept in a store of their own: {drawer: (table, which rows, its time, how one is shown)}."""
    from agentoodle.cognition.models import Entity, Episode, Hypothesis, Suggestion
    from agentoodle.cognition.models import Skill as Learned
    from agentoodle.together import DiaryEntry

    thing = lambda e: {"title": e.name, "text": str((e.attrs or {}).get("summary") or (e.attrs or {}).get("path") or ""), "kind": e.kind, "origin": "experienced"}                             # noqa: E731
    named = lambda *kinds: and_(Entity.kind.in_(kinds), Entity.merged_into.is_(None))                                                                                                       # noqa: E731
    return {
        "personal.diary": (DiaryEntry, DiaryEntry.about.is_(None), DiaryEntry.at, lambda e: {"title": f"{e.day:%d %B %Y}", "text": e.text, "kind": "diary", "privacy": "personal", **({"origin": "told", "told_by": "owner"} if e.by == "you" else {"origin": "experienced"})}),
        "world.news": (Episode, Episode.kind == "news.relevant", Episode.ts, lambda e: {"title": e.summary, "text": str((e.data or {}).get("topic") or ""), "kind": "news", "origin": "told", "told_by": e.source, "url": (e.data or {}).get("url")}),
        "world.hypotheses": (Hypothesis, Hypothesis.status == "open", Hypothesis.created_at, lambda h: {"title": h.statement, "text": f"Question: {h.question}" + (f"\nWhat would settle it: {h.test}" if h.test else ""), "kind": "hypothesis", "origin": "inferred",
                                                                                                        "confidence": round(h.confidence, 2)}),
        "world.suggestions": (Suggestion, Suggestion.status == "open", Suggestion.created_at, lambda s: {"title": s.title, "text": s.body, "kind": "suggestion", "origin": "inferred"}),
        "world.people": (Entity, named("person", "org", "organization", "company"), Entity.last_seen, thing),
        "work.projects": (Entity, named("project"), Entity.last_seen, thing),
        "work.rules": (EvoRule, EvoRule.status == "active", EvoRule.recorded_at, lambda r: {"title": r.name, "text": f"If {json.dumps(r.conditions_json, ensure_ascii=False)}, then {json.dumps(r.then_action_json, ensure_ascii=False)}", "kind": "rule", "origin": "inferred"}),
        "work.contradictions": (EvoContradiction, EvoContradiction.status == "unresolved", EvoContradiction.recorded_at, lambda c: {"title": c.summary, "text": "", "kind": "contradiction", "origin": "inferred"}),
        "work.skills": (Learned, Learned.status == "active", Learned.created_at, lambda s: {"title": s.name, "text": f"{len(s.steps or [])} steps; it worked in {s.successes} of {s.runs} runs", "kind": "skill", "origin": "experienced"}),
    }


def shelves(db: Session, domain: str) -> dict[str, Any]:
    """The drawers of one part of the memory, with how many lie in each and when the last one came."""
    out = [r for r in catalogue.counted(db) if r["domain"] == domain and r["status"] == "on"]
    others = _elsewhere()
    for r in out:
        if r["key"] in others:
            _, which, at, _ = others[r["key"]]
            n, last = db.execute(select(func.count(), func.max(at)).where(which)).one()
            r["count"], r["last"] = r["count"] + n, max(filter(None, (r["last"], _iso(last))), default=None)
    n, last = db.execute(select(func.count(), func.max(EvoAssertion.created_at)).where(access.alive(), EvoAssertion.domain.is_(None))).one()
    return {"domain": domain, "drawers": out, "unsorted": {"count": n, "last": _iso(last)}}


def shown(row: EvoAssertion, signed_in: bool) -> dict[str, Any]:
    """One memory as the page shows it. Of what is private only that it is there, until the owner has signed in."""
    out = {"id": row.assertion_id, "kind": row.kind, "memory": row.memory or [], "at": _iso(row.created_at), "origin": row.origin, "told_by": row.told_by, "privacy": row.privacy, "confidence": round(row.confidence, 2),
           "agent_id": row.agent_id, "agent": (row.metadata_json or {}).get("agent_name"), "job": row.task_id, "shared": row.scope in access.SHARED}
    if row.privacy in STRICT_CLASSES and not signed_in:
        return {**out, **LOCKED}
    text, fields = said(row)
    return {**out, "title": row.label, "text": text, "fields": fields, "proof": shared.proof(row)}


def said(row: EvoAssertion) -> tuple[str, dict[str, Any]]:
    """What it says, and everything else that is kept with it."""
    content = {k: v for k, v in row.content.items() if v not in (None, "", [], {})}
    first = next((k for k in ("summary", "fact", "output", "result", "text", "attempted", "description", "prompt") if isinstance(content.get(k), str)), None)
    return (content.pop(first) if first else ""), content


def _in_drawer(db: Session, drawer: str) -> Any:
    if drawer == UNSORTED:
        return EvoAssertion.domain.is_(None)
    return cast(EvoAssertion.memory, String).like(f'%"{drawer}"%')


def entries(db: Session, *, drawer: str = "", domain: str = "", agent_id: str = "", of_the_ten: str = "", query: str = "", before: datetime | None = None, signed_in: bool = False, most: int = PAGE) -> dict[str, Any]:
    """The newest first; `next` is where the following ones begin. A word is also looked for in what is locked in the database, when the owner has signed in."""
    mine = select(EvoAssertion)
    if of_the_ten == "temporal":
        mine = mine.where(or_(EvoAssertion.status == "superseded", EvoAssertion.valid_to.is_not(None)), EvoAssertion.status != access.FORGOTTEN)
    else:
        mine = mine.where(access.alive())
    if drawer:
        mine = mine.where(_in_drawer(db, drawer))
    if domain:
        mine = mine.where(EvoAssertion.domain == domain)
    if agent_id:                                             # what the platform wrote down about a job belongs to the agent that did the job
        its_jobs = select(cast(Task.id, String)).where(func.replace(cast(Task.agent_ids, String), " ", "").like(f'["{agent_id}"%'))
        mine = mine.where(or_(EvoAssertion.agent_id == agent_id, and_(EvoAssertion.agent_id.is_(None), func.replace(EvoAssertion.task_id, "-", "").in_(select(func.replace(its_jobs.subquery().c[0], "-", ""))))))
    if of_the_ten:
        mine = mine.where(_ten(of_the_ten))
    if before is not None:
        mine = mine.where(EvoAssertion.created_at < before)
    word = query.strip().lower()
    newest = mine.order_by(EvoAssertion.created_at.desc())
    if word:
        plain = EvoAssertion.privacy.not_in(STRICT_CLASSES)
        in_text = or_(*[func.lower(cast(c, String)).contains(word, autoescape=True) for c in (EvoAssertion.value_json, EvoAssertion.metadata_json)])
        rows = list(db.scalars(newest.where(plain, in_text).limit(most + 1)))
        if signed_in:
            rows += [r for r in db.scalars(newest.where(~plain)) if word in f"{r.label} {r.content}".lower()]
    else:
        rows = list(db.scalars(newest.limit(most + 1)))
    out = [shown(r, signed_in) for r in rows]
    if drawer in (others := _elsewhere()) and not agent_id:
        table, which, at, how = others[drawer]
        of = select(table).where(which).order_by(at.desc())
        if before is not None:
            of = of.where(at < before)
        for r in (db.scalars(of) if word else db.scalars(of.limit(most + 1))):
            one = {"id": None, "at": _iso(getattr(r, at.key)), "memory": [drawer], "privacy": "internal", **how(r)}
            if one["privacy"] in STRICT_CLASSES and not signed_in:
                one.update(LOCKED)
            if not word or word in f"{one['title']} {one['text']}".lower():
                out.append(one)
    out.sort(key=lambda e: e["at"] or "", reverse=True)
    return {"entries": out[:most], "next": out[most - 1]["at"] if len(out) > most else None}


# ------------------------------------------------------------------------------------------------ the ten memories of an agent
def _ten(which: str) -> Any:
    """Which of an agent's entries belong to one of the ten."""
    return {"episodic": EvoAssertion.cognitive_type == "episodic", "temporal": True, "failure": EvoAssertion.kind == "failure",
            "provenance": or_(EvoAssertion.origin.is_not(None), EvoAssertion.task_id.is_not(None)), "collective": EvoAssertion.scope.in_(access.SHARED),
            "relationship": or_(EvoAssertion.assertion_id.in_(select(EvoEdge.source_id)), EvoAssertion.assertion_id.in_(select(EvoEdge.target_id))),
            "reflective": and_(EvoAssertion.cognitive_type == "reflective", EvoAssertion.kind != "failure")}.get(which, EvoAssertion.cognitive_type == which)


def _running(db: Session) -> list[Task]:
    return list(db.scalars(select(Task).where(Task.status.in_(("queued", "running", "waiting", "scheduled", "awaiting_approval", "paused")))))


def agents(db: Session, only: str = "") -> list[dict[str, Any]]:
    """Every agent that remembers something or is at work, with its ten memories: how many, and when the last one came."""
    from agentoodle.cognition.models import Entity, Fact
    from agentoodle.overseer import trust

    ten: dict[str, dict[str, list[Any]]] = {}

    def add(agent: Any, which: str, n: int, at: Any = None) -> None:
        if not agent or not n or only and str(agent) != only:
            return
        had = ten.setdefault(str(agent), {}).setdefault(which, [0, None])
        had[0], had[1] = had[0] + int(n), max(filter(None, (had[1], at if isinstance(at, str) else _iso(at))), default=None)

    of_job: dict[str, str] = {str(i): str(ids[0]) for i, ids in db.execute(select(Task.id, Task.agent_ids)) if ids}
    whose = (EvoAssertion.agent_id, EvoAssertion.task_id)
    over = and_(or_(EvoAssertion.status == "superseded", EvoAssertion.valid_to.is_not(None)), EvoAssertion.status != access.FORGOTTEN)
    for which in ("episodic", "provenance", "failure", "prospective", "reflective", "collective", "temporal"):
        for agent, job, n, at in db.execute(select(*whose, func.count(), func.max(EvoAssertion.created_at)).where(*((over,) if which == "temporal" else (access.alive(), _ten(which)))).group_by(*whose)):
            add(agent or of_job.get(str(job)), which, n, at)
    ends = select(EvoEdge.source_id.label("i"), EvoEdge.created_at.label("at")).union_all(select(EvoEdge.target_id, EvoEdge.created_at)).subquery()
    for agent, job, n, at in db.execute(select(*whose, func.count(), func.max(ends.c.at)).join(ends, ends.c.i == EvoAssertion.assertion_id).group_by(*whose)):
        add(agent or of_job.get(str(job)), "relationship", n, at)
    met: dict[str, dict[Any, datetime]] = {}
    for job, thing, at in db.execute(select(Entity.key, Fact.object_id, Fact.valid_from).join(Fact, Fact.subject_id == Entity.id).where(Entity.kind == "job", Fact.object_id.is_not(None), Fact.predicate != "requested_by")):
        if agent := of_job.get(job):
            things = met.setdefault(agent, {})
            things[thing] = max(things.get(thing, at), at)
    for agent, things in met.items():
        add(agent, "entity", len(things), max(things.values()))
    for t in _running(db):
        for a in (t.agent_ids or [])[:1]:
            add(a, "prospective", 1, t.created_at)
            if t.status == "running":
                add(a, "context", 1, t.updated_at)
    for s in db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True))):
        for a in (s.agent_ids or [])[:1]:
            add(a, "prospective", 1, s.last_run_at or s.created_at)
    records = trust.records(db)
    for agent, kinds in records.items():
        add(agent, "reflective", sum(r["runs"] for r in kinds.values()), max(r["last"] for r in kinds.values()))
    # What was used of others: the memories say by whom they were.
    for r in db.scalars(select(EvoAssertion).where(access.alive(), or_(EvoAssertion.helped > 0, EvoAssertion.hurt > 0))):
        used: Counter = sum(shared.users(r).values(), Counter())
        for agent, n in used.items():
            if agent != r.agent_id:
                add(agent, "collective", n, r.last_used)

    known = {str(a.id): a for a in db.scalars(select(Agent))}
    at_work = [i for i, a in known.items() if a.status not in ("retired",) and (not only or i == only)]
    out = [{"id": i, "name": known[i].name, "role": known[i].role, "status": known[i].status, "main": bool(known[i].is_system),
            "ten": [{"key": k, "name": name, "holds": holds, "count": ten.get(i, {}).get(k, [0, None])[0], "last": ten.get(i, {}).get(k, [0, None])[1]} for k, name, holds in TEN],
            "record": [{"work": work, "runs": r["runs"], "right": r["right"], "likely": r["likely"], "last": r["last"]} for work, r in sorted(records.get(i, {}).items(), key=lambda x: -x[1]["runs"])]}
           for i in {*at_work, *(i for i in ten if i in known)}]
    return sorted(out, key=lambda a: (not a["main"], a["status"] == "retired", -sum(t["count"] for t in a["ten"]), a["name"]))


# ------------------------------------------------------------------------------------------------ who read what
READS = {"work_memory_search": "earlier work", "world_recall": "the graph", "history_search": "old chats", "memory": "memory", "memory_search": "memory", "job_status": "earlier jobs"}


def reads(db: Session, before: datetime | None = None, most: int = 100) -> dict[str, Any]:
    """What agents looked up in the memory and what was given to them along with a job, the newest first. What was read of the vault stands in the vault's own log."""
    tool = ExecutionEvent.details["tool"].as_string()
    of = select(ExecutionEvent).where(or_(and_(ExecutionEvent.event_type.in_(("tool.completed", "tool.failed")), tool.in_(READS)), ExecutionEvent.event_type == "experience.offered")).order_by(ExecutionEvent.created_at.desc())
    if before is not None:
        of = of.where(ExecutionEvent.created_at < before)
    rows = list(db.scalars(of.limit(most + 1)))
    names = {str(a.id): a.name for a in db.scalars(select(Agent).where(Agent.id.in_({r.agent_id for r in rows if r.agent_id})))}
    jobs = {t.id: t for t in db.scalars(select(Task).where(Task.id.in_({r.task_id for r in rows if r.task_id})))}
    first = {str(a.id): a.name for a in db.scalars(select(Agent).where(Agent.id.in_({uuid.UUID(str(t.agent_ids[0])) for t in jobs.values() if t.agent_ids})))}
    out = []
    for r in rows[:most]:
        d, job = r.details or {}, jobs.get(r.task_id)
        given = r.event_type == "experience.offered"
        ids = [str(i) for key in ("memories", "failures", "playbooks", "shared") for i in (d.get(key) or []) if isinstance(d.get(key), list)]
        args = d.get("arguments") if isinstance(d.get("arguments"), dict) else {}
        out.append({"at": _iso(r.created_at), "who": names.get(str(r.agent_id)) or d.get("by") or (first.get(str(job.agent_ids[0])) if job and job.agent_ids else "") or "an agent", "how": "given along with the job" if given else "looked it up",
                    "what": r.message if given else READS[d["tool"]], "asked": " ".join(str(v) for k, v in args.items() if k in ("query", "to", "name", "id", "text", "job_id") and v), "memories": ids,
                    "found": None if given else r.event_type == "tool.completed", "job": {"id": str(job.id), "request": job.prompt} if job else None})
    return {"reads": out, "next": _iso(rows[most - 1].created_at) if len(rows) > most else None}
