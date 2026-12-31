"""What went wrong once and need not go wrong again (docs/evomind-unified-memory-plan.md, part 3 B and 10.3).

One record has six parts: what was attempted, the error in its own words, why it failed, what worked in the end ("" = nothing yet), under which conditions that holds, and how often it held
since. The model writes it when it reads a run that is over (overseer/playbook.py); nothing here knows any error by itself. It is given to an agent before it does such work, and at the moment
the same thing goes wrong for it, whichever agent met it first. What came of using it counts for or against it: by jobs, not by how often one job tried."""
from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.door import by_platform
from agentoodle.evomind import recall, shared
from agentoodle.evomind.contracts import utcnow
from agentoodle.evomind.storage import EvoAssertion

logger = logging.getLogger("agentoodle.memory")
KIND, MARK = "failure", "f-"
ALIKE = 0.6                    # as near in meaning as a kind of work is to its book (overseer/playbook.py)
FEW = 4                        # so many are laid before an agent by themselves; it finds all of them with a search
PARTS = ("attempted", "error", "cause", "worked", "conditions", "tool")
SHAPE = {"type": "array", "items": {"type": "object", "required": [*PARTS, "same_as"], "properties": {k: {"type": "string"} for k in (*PARTS, "same_as")}}}
ASKED = """- failed: every attempt in this run that did not work, whether the job got there in the end or not. One entry each: "attempted" (what was to be reached and how), "error" (what came back, in
its own words), "cause" (why, as far as the run shows it; else ""), "worked" (what worked in the end, so that somebody else can do it at once; "" when nothing did), "conditions" (when that holds:
program, version, site, system, only what the run shows), "tool" (the exact name of the tool, else ""), "same_as" (the id of the entry of KNOWN FAILURES that is the same thing, else ""). What the platform or the person refused (blocked, not allowed, no
approval) is no failure: leave it out, and never write down a way round it. Give one
that is known again only when this run adds something: then with all that is now known. The other parts as in a note: nothing private, no names, nothing that belongs to this one request alone"""


def _of() -> Any:
    return select(EvoAssertion).where(EvoAssertion.kind == KIND, EvoAssertion.scope.in_(("project", "collective")), EvoAssertion.status == "validated")


def ident(row: EvoAssertion) -> str:
    return MARK + row.assertion_id.replace("-", "")[:8]


@by_platform
def near(db: Session, text: str, most: int = FEW, least: float = ALIKE) -> list[EvoAssertion]:
    """Those that are about this, the closest first. Without an embedding model: those with most of its words."""
    if not (text or "").strip() or db.scalar(_of().with_only_columns(EvoAssertion.assertion_id).limit(1)) is None:
        return []
    found = recall.by_meaning(db, _of(), text, "failures", most)
    worth = {i: v for i, v in found[0].items() if v >= least} if found is not None else {i: v for i, v in recall.by_words(db, _of(), text, "failures", most).items() if v >= 0.5}
    ids = sorted(worth, key=lambda i: -worth[i])[:most]
    rows = {r.assertion_id: r for r in db.scalars(select(EvoAssertion).where(EvoAssertion.assertion_id.in_(ids)))}
    return [rows[i] for i in ids if i in rows]


def line(row: EvoAssertion) -> str:
    c = row.content
    parts = [f"- [{ident(row)}] {c.get('attempted')}", f"Error: {c.get('error')}" if c.get("error") else "", f"Why: {c.get('cause')}" if c.get("cause") else "",
             f"What worked: {c['worked']}" if c.get("worked") else "Nothing that works is known yet.", f"This holds for: {c['conditions']}" if c.get("conditions") else "",
             shared.proof(row) or "Not used by anybody since."]
    return " | ".join(p for p in parts if p)


def _since(db: Session, row: EvoAssertion) -> str:
    """What the log says about its tool since it was written down: "this tool fails here" was still told after the tool had done just that (2026-12-31)."""
    from agentoodle.models import ExecutionEvent

    tool = str(row.content.get("tool") or "")
    if not tool or row.recorded_at is None:
        return ""
    of = select(func.count(func.distinct(ExecutionEvent.task_id)), func.max(ExecutionEvent.created_at)).where(
        ExecutionEvent.event_type == "tool.completed", ExecutionEvent.created_at > row.recorded_at, ExecutionEvent.details["tool"].as_string() == tool)
    jobs, last = db.execute(of).one()
    return f" | Since this was written ({row.recorded_at:%Y-%m-%d %H:%M}) the tool {tool} did its work in {jobs} job(s), the last time {last:%Y-%m-%d %H:%M}: it may hold no more" if jobs else ""


def _offered(db: Session, task_id: Any, rows: list[EvoAssertion], when: str) -> None:
    from agentoodle.services.execution_events import add_execution_event

    add_execution_event(db, "experience.offered", f"What went wrong before in such work was given along ({when})", task_id=uuid.UUID(str(task_id)), details={"failures": [r.assertion_id for r in rows], "when": when})
    for r in rows:
        r.last_used = utcnow()
    db.commit()


@by_platform
def before(db: Session, task_id: Any, goal: str) -> str:
    """For an agent that begins."""
    if not (rows := near(db, goal)):
        return ""
    text = "WHAT WENT WRONG IN SUCH WORK BEFORE, and what worked. Your team's own experience; you look for yourself whether it fits here:\n" + "\n".join(line(r) + _since(db, r) for r in rows)
    _offered(db, task_id, rows, "at the start")
    return text


@by_platform
def at_error(db: Session, task_id: Any, tool: str, error: str, told: set[str]) -> str:
    """For an agent whose step has just failed: who met the same. `told`: what this agent has read already."""
    rows = [r for r in near(db, f"{tool}\n{error}") if r.assertion_id not in told and r.content.get("worked")]
    if not rows:
        return ""
    told.update(r.assertion_id for r in rows)
    text = "\n\n[From the platform, not from the result: this went wrong before, and this is what is known of it]\n" + "\n".join(line(r) + _since(db, r) for r in rows)
    _offered(db, task_id, rows, "at an error")
    return text


@by_platform
def known(db: Session, goal: str, errors: list[str], offered: list[str]) -> list[EvoAssertion]:
    """For whoever reads a run that is over: what was offered to it, and what is known that may be the same."""
    rows = {r.assertion_id: r for r in db.scalars(select(EvoAssertion).where(EvoAssertion.assertion_id.in_(offered)))} if offered else {}
    for text in [goal, *errors]:
        rows.update({r.assertion_id: r for r in near(db, text)})
    return list(rows.values())


def weigh(row: EvoAssertion, did: str | None, job: str, agent: str = "", unless: str = "") -> bool:
    """What came of using a memory counts for or against it, whatever kind it is: once for each job. One that did harm more often than good is not given any more; what the person said stays."""
    jobs = dict((row.metadata_json or {}).get("jobs") or {})
    if did not in {"helped", "harmed"} or job in jobs:
        return False
    row.helped, row.hurt = int(row.helped or 0) + (did == "helped"), int(row.hurt or 0) + (did == "harmed")
    meta = {**(row.metadata_json or {}), "jobs": {**jobs, job: did}}
    if agent:
        meta["used_by"] = {**(meta.get("used_by") or {}), job: agent}
    if did == "harmed" and (unless := " ".join(unless.split())) and unless not in (meta.get("not_for") or []):
        meta["not_for"] = [*(meta.get("not_for") or []), unless]             # first it is said when it does not hold; only one that goes on doing harm is given up
    row.metadata_json = meta
    if row.told_by == "owner" or row.domain == "personal":
        return True
    row.confidence = round((row.helped + 1) / (row.helped + row.hurt + 2), 2) if row.kind == KIND else row.confidence
    if row.kind == KIND and row.helped >= 3 and row.helped >= 3 * row.hurt and "work.rules" not in (row.memory or []):
        row.memory = [*(row.memory or []), "work.rules"]              # it held in three different jobs
    if row.hurt >= 2 and row.hurt > row.helped:
        row.status, row.by, row.why = "disputed", "learning", f"it held in {row.helped} job(s), in {row.hurt} it did not"
    return True


def was_refused(error: str, refused: list[str]) -> bool:
    """A refusal is meant: whoever learned a way round it would do what was not allowed (2026-12-31). `refused`: what came back in this run when a call was not let through."""
    said = " ".join(error.lower().split())
    return "blocked_by" in said or bool(said) and any(said[:60] in " ".join(r.lower().split()) for r in refused)


def _say_anew(row: EvoAssertion, said: dict[str, str], job: str) -> None:
    """More is known now; what was known before is kept with it."""
    was = row.content
    if any(v and v != was.get(k) for k, v in said.items()):
        row.metadata_json = {**(row.metadata_json or {}), "earlier": [*((row.metadata_json or {}).get("earlier") or []), {"content": was, "until": utcnow().isoformat(), "job": job}]}
        row.value_json = {**was, **{k: v for k, v in said.items() if v}}
        row.version, row.recorded_at = int(row.version or 1) + 1, utcnow()


@by_platform
def learned(db: Session, task: Any, told: list[Any], rows: list[EvoAssertion], used: dict[str, str], agent: str = "", unless: dict[str, str] | None = None, refused: list[str] | None = None,
            outdated: list[Any] | None = None) -> list[EvoAssertion]:
    """Writes down what the run showed: new ones, more about known ones, and whether those that were offered held."""
    from agentoodle.evomind.work import create_failure

    by_id, job = {ident(r): r for r in rows}, str(task.id)
    touched = [row for i, row in by_id.items() if weigh(row, used.get(i), job, agent, (unless or {}).get(i, ""))]
    anew: set[str] = set()
    for f in told or []:
        if not isinstance(f, dict):
            continue
        said = {k: " ".join(str(f.get(k) or "").split()) for k in PARTS}
        if not said["attempted"] or not (said["error"] or said["cause"]) or was_refused(said["error"], refused or []):
            continue
        same = by_id.get(str(f.get("same_as") or "").strip("[] "))
        if same is None:
            touched.append(create_failure(db, task, said))
            continue
        _say_anew(same, said, job)
        anew.add(same.assertion_id)
        touched.append(same)
    for o in outdated or []:                                # what was said not to work did work in this run
        row, now = (by_id.get(str(o.get("id") or "").strip("[] ")), " ".join(str(o.get("now") or "").split())) if isinstance(o, dict) else (None, "")
        if row is not None and now and row.assertion_id not in anew:
            _say_anew(row, {"worked": now}, job)
            touched.append(row)
    db.flush()
    return touched
