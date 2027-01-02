"""How the same was done before, as context: the steps of the earlier job that went best, with what it was judged to be worth.

An agent was told what came of earlier jobs, not how they got there; and of a request that was made several times only the newest job was named, whatever had come of it. So a run that failed
stood in front of one that had worked, and the next one took the slow way again although the fast one was known (2026-12-31). Everything here is read from the log of the jobs and from what they
were graded (overseer/playbook.py); nothing is a rule somebody wrote, and the agent decides whether it takes that way."""
from __future__ import annotations

import difflib
import json
import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.evomind.utils import scrub_everything
from agentoodle.models import Agent, ExecutionEvent, Task

HALF = 50                      # of 100: what is graded lower has half of it missing or wrong (overseer/playbook.py), and is no way to show to anybody
SHORT = 600                    # characters of one step that stand there whole; of a longer one the beginning, and the way to all of it
WHOLE = 40_000                 # characters of longer steps that worked and stand there whole, the last ones first: with them the work was brought to its end
ALIKE = 0.6                    # from here on two programs are the same one, written anew


def _ids(jobs: Iterable[Any]) -> list[uuid.UUID]:
    out = []
    for j in jobs:
        try:
            out.append(uuid.UUID(str(j)))
        except ValueError:                                  # a memory that belongs to no job
            continue
    return out


def verdicts(db: Session, jobs: Iterable[Any]) -> dict[str, dict[str, Any]]:
    """What each job was judged to be worth, the newest word about it: a person may have put the first one right."""
    of = select(ExecutionEvent).where(ExecutionEvent.task_id.in_(_ids(jobs)), ExecutionEvent.event_type == "experience.learned").order_by(ExecutionEvent.created_at)
    out: dict[str, dict[str, Any]] = {}
    for e in db.scalars(of):
        out.pop(str(e.task_id), None)                       # the last word stands last
        out[str(e.task_id)] = e.details or {}
    return out


def rank(verdict: dict[str, Any] | None) -> tuple[bool, int]:
    return bool((verdict or {}).get("right")), int((verdict or {}).get("grade") or 0)


def did_well(verdict: dict[str, Any] | None) -> bool:
    return bool(verdict) and (rank(verdict)[0] or rank(verdict)[1] >= HALF)


def top(jobs: Iterable[str], known: dict[str, dict[str, Any]]) -> str:
    """Of these jobs the one that went best. The word of whoever held two answers to the same request against each other comes first: graded each by itself, 13 orders of 18 got 95 of 100
    and stood above all 18 (2026-12-31). Then the grade."""
    judged = [j for j in jobs if j in known]
    if not judged:
        return ""
    held = [v for v in known.values() if v.get("best") in judged]               # the order they were judged in
    if held and not (known[held[-1]["best"]].get("right") is False and int(known[held[-1]["best"]].get("grade") or 0) < HALF):
        return str(held[-1]["best"])
    return max(judged, key=lambda j: rank(known[j]))


def same(db: Session, goal: str, agent: Agent | None = None) -> list[Task]:
    """Jobs that are over and were asked for in the same words, the newest first; with `agent` only its own."""
    words = " ".join(goal.split())
    if not words:
        return []
    of = select(Task).where(func.md5(func.regexp_replace(func.btrim(Task.prompt), r"\s+", " ", "g")) == func.md5(words)) if db.get_bind().dialect.name == "postgresql" else select(Task).where(Task.prompt == goal)
    return [t for t in db.scalars(of.where(Task.status == "completed").order_by(Task.finished_at.desc().nullslast(), Task.created_at.desc()))
            if agent is None or str(agent.id) in [str(a) for a in t.agent_ids or []]]


def kind(db: Session, goal: str) -> str:
    """What kind of work this request turned out to be, by the job of the same words that went best."""
    known = {j: v for j, v in verdicts(db, (t.id for t in same(db, goal))).items() if v.get("kind")}
    return str(known[top(known, known)]["kind"]) if known else ""


def _best(tasks: list[Task], known: dict[str, dict[str, Any]]) -> Task | None:
    """The one that was judged best; when none has done well, the newest that nobody has judged yet."""
    good = {str(t.id): t for t in tasks if did_well(known.get(str(t.id)))}
    return good[top(good, known)] if good else next((t for t in tasks if str(t.id) not in known), None)


def _found(db: Session, of: Task) -> str:
    """What the second reader found wrong in its answer, for a job that has not been graded."""
    e = db.scalar(select(ExecutionEvent).where(ExecutionEvent.task_id == of.id, ExecutionEvent.event_type == "answer.read_over").order_by(ExecutionEvent.created_at.desc()).limit(1))
    return str((e.details or {}).get("found") or "") if e is not None else ""


def _short(text: str, job: Any) -> str:
    from agentoodle.orchestration import shelf

    if len(text) <= SHORT:
        return text
    ref = shelf.keep(text, job)
    return f"{text[:SHORT]} … [{len(text)} characters. {shelf.how(ref)}]" if ref else text


def _asked(d: dict[str, Any], of: Task) -> dict[str, Any]:
    """The arguments of a call, whole: of a long one the log itself holds only the beginning."""
    from agentoodle.orchestration import shelf

    args = d.get("arguments") if isinstance(d.get("arguments"), dict) else {}
    try:
        all_ = json.loads(shelf.whole(str(of.id), d.get("arguments_ref")) or "null")
    except ValueError:
        all_ = None
    return all_ if isinstance(all_, dict) else args


def _anew(calls: list[tuple[str, bool]]) -> dict[int, int]:
    """Which long calls were written anew later on, and in which one that worked. The beginnings of drafts with a mistake in them were copied by the next agent, twice, with the mistake, while the
    version that had put it right stood further down (2027-01-01)."""
    out: dict[int, int] = {}
    long_ = [i for i, (c, _) in enumerate(calls) if len(c) > SHORT]
    for n, i in enumerate(long_):
        for j in reversed(long_[n + 1:]):
            m = difflib.SequenceMatcher(None, calls[i][0], calls[j][0], autojunk=False)
            if calls[j][1] and calls[i][0].split(" ", 1)[0] == calls[j][0].split(" ", 1)[0] and m.real_quick_ratio() >= ALIKE and m.quick_ratio() >= ALIKE and m.ratio() >= ALIKE:
                out[i] = j
                break
    return out


def steps(db: Session, of: Task, job: Any) -> list[str]:
    """What it called, in order; the same call one after the other stands once, and of a program that was written anew the last version that worked. `job`: who reads it, and keeps the long ones."""
    did: list[tuple[str, bool, str]] = []
    last = ""
    for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == of.id, ExecutionEvent.event_type.in_(("tool.completed", "tool.failed"))).order_by(ExecutionEvent.created_at)):
        d = e.details or {}
        if "blocked_by" in d or '"blocked_by"' in str(d.get("result_preview") or ""):
            continue                                        # a refusal is meant: nobody is shown what was not allowed
        args = _asked(d, of)
        args = scrub_everything({k: v for k, v in args.items() if not (isinstance(v, str) and v.startswith(str(of.id)))})          # what the platform put in itself
        call = f"{d.get('tool')} {json.dumps(args, ensure_ascii=False, default=str)}"
        failed = e.event_type == "tool.failed" or d.get("ok", True) is False
        if call + str(failed) == last:
            continue
        last = call + str(failed)
        wrong = " ".join(str(scrub_everything(d.get("error") or d.get("result_preview") or e.message or "")).split()) if failed else ""
        did.append((call, not failed, wrong))
    drafts, whole, room = _anew([(c, ok) for c, ok, _ in did]), set(), WHOLE
    for i in reversed([i for i, (c, ok, _) in enumerate(did) if ok and len(c) > SHORT and i not in drafts]):
        if (room := room - len(did[i][0])) < 0:
            break
        whole.add(i)
    return [f"{i + 1}. " + (f"{call.split(' ', 1)[0]}: a draft, written anew in step {drafts[i] + 1}, which is the version that counts" if i in drafts else call if i in whole else _short(call, job))
            + ("" if ok else f"\n   DID NOT WORK: {_short(wrong, job)}") for i, (call, ok, wrong) in enumerate(did)]


def best(db: Session, of: Task) -> Task | None:
    """The best graded one of the other jobs with this request, to hold `of` against."""
    others = [t for t in same(db, of.prompt or "") if t.id != of.id]
    known = verdicts(db, (t.id for t in others))
    return _best([t for t in others if str(t.id) in known], known)


def told(db: Session, task_id: Any, goal: str, agent: Agent | None, near: Iterable[Any] = ()) -> tuple[str, str]:
    """For an agent that begins: (the text, the job it is about). `near`: the jobs of the memories it was given, the closest first."""
    mine = [t for t in same(db, goal, agent) if str(t.id) != str(task_id)]
    if not mine:                                            # nobody asked for just this: the closest request, and all that were given of the same words
        close = _ids(dict.fromkeys(str(j) for j in near if j))
        there = {t.id: t for t in db.scalars(select(Task).where(Task.id.in_(close), Task.status == "completed"))}
        found = [there[i] for i in close if i in there and str(i) != str(task_id)]
        mine = [t for t in found if " ".join(t.prompt.split()) == " ".join(found[0].prompt.split())]
    known = verdicts(db, (t.id for t in mine))
    best = _best(mine, known)
    did = steps(db, best, task_id) if best is not None else []
    if best is None or not did:
        return "", ""
    v = known.get(str(best.id))
    worth = (f"graded {v.get('grade')} of 100, {'everything in it was right' if v.get('right') else 'not all of it was right'}: {v.get('why') or ''}" if v else
             "not graded yet" + (f"; whoever read its answer over found: {wrong}" if (wrong := _found(db, best)) else ""))
    took = f", took {round((best.finished_at - best.started_at).total_seconds() / 60, 1)} minutes" if best.started_at and best.finished_at else ""
    others = f" It went best of the {len(known)} graded jobs with this request." if len(known) > 1 and v else ""
    return (f"BACKGROUND: AN EARLIER JOB LIKE THIS. Job {best.id} was asked: \"{best.prompt}\".{others} It was {worth}{took}. The calls it made are below, in order, with their arguments. This is context and no "
            "plan: you decide yourself how you go about it, the same way, a part of it or a better one. What came of it then, also where its grade names it, is of that time, as are numbers of tabs, refs, dates and files: what you report comes from your own calls in this job and never from here. What is wanted now is what the person says now:\n"
            + "\n".join(did)), str(best.id)
