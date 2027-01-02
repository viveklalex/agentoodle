"""What stands behind an answer: what was done, what came back, what was changed, and what each statement rests on.

People are told "done" when it is not (447 complaints in one count of autumn 2026, and between 3 and 76 % of runs in a study), and no assistant shows its proof for everyday work. Everything here
comes from the record of the steps, never from what the agent says of itself. What a statement rests on is found by the model, but it has to give the very words from the record, and
code looks whether they stand there: words that do not are not shown as proof.
"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.cognition import undo
from agentoodle.models import ExecutionEvent, Task

ENDS = {"tool.completed", "tool.failed"}
RATED = "answer.rated"                       # what the person said about an answer
_SCHEMA = {"type": "object", "properties": {"statements": {"type": "array", "items": {"type": "object", "properties": {
    "statement": {"type": "string"}, "rests_on": {"type": "string", "enum": ["step", "question", "own_work", "nothing"]}, "step": {"type": "integer"}, "words": {"type": "string"}},
    "required": ["statement", "rests_on", "step", "words"]}}}, "required": ["statements"]}
PROOF = """Somebody asked an assistant for something and got ANSWER. STEPS is the record of what the assistant really did and what came back. Take the answer apart into the statements that matter to whoever asked: each fact, number, date, name, and each thing it says it did. Not greetings, offers or repetitions. For each one, in its order in the answer:
"statement": what it says, short, in the language of the answer.
"rests_on": "step" when what came back in a step shows it; "question" when it was said in the question; "own_work" when the assistant worked it out from such things by counting, comparing or judging, or wrote it itself as it was asked to; "nothing" when neither shows it.
"step": the number of the step that shows it, else 0.
"words": for a step or the question, the words that show it, copied letter for letter from there, as short as they can be. For own_work, from what it was worked out. Else empty.
Be strict: a step that was only started, or whose result says something else, shows nothing."""


def _text(db: Session, task_id: Any, details: dict[str, Any]) -> str:
    from agentoodle.orchestration import shelf

    return (shelf.whole(str(task_id), details["result_ref"]) if details.get("result_ref") else None) or str(details.get("result_preview") or "")


def _steps(db: Session, task: Task) -> list[ExecutionEvent]:
    return list(db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == task.id, ExecutionEvent.event_type.in_(ENDS)).order_by(ExecutionEvent.created_at)))


def _addresses(value: Any) -> list[str]:
    return re.findall(r"https?://[^\s\"'<>\\)\]}]+", json.dumps(value, ensure_ascii=False, default=str))


_PROMPT_STOP = frozenset(
    """a an and are as at be by for from has have how i in is it me my of on or please show tell that the this to was what with you your""".split()
)


def _prompt_sig(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", (text or "").lower()) if w not in _PROMPT_STOP}


def _helpers(db: Session, task: Task) -> list[dict[str, str]]:
    """Unique ephemeral specialist helpers spawned during this job."""
    from agentoodle.models import Agent

    rows = db.scalars(
        select(ExecutionEvent)
        .where(ExecutionEvent.task_id == task.id, ExecutionEvent.event_type == "agent.started")
        .order_by(ExecutionEvent.created_at)
    )
    existing_names = {n.lower() for n in db.scalars(select(Agent.name).where(Agent.status != "deleted"))}
    seen: dict[str, dict[str, str]] = {}
    for ev in rows:
        d = ev.details if isinstance(ev.details, dict) else {}
        if d.get("role") != "helper" and not d.get("helper_name"):
            continue
        name = str(d.get("helper_name") or d.get("by") or "").strip()[:120]
        if not name or name.lower() in seen:
            continue
        seen[name.lower()] = {
            "name": name,
            "position": str(d.get("position") or ""),
            "task": str(d.get("task") or "")[:400],
            "model": str(d.get("model") or "")[:120],
            "kept": "true" if name.lower() in existing_names else "",
        }
    return list(seen.values())


def _compounding(db: Session, task: Task, cur_tokens: int, cur_seconds: float | None) -> dict[str, Any] | None:
    """Compare this completed run against prior similar completed runs using generic Jaccard similarity."""
    if task.status != "completed" or not (task.prompt or "").strip():
        return None
    sig = _prompt_sig(task.prompt)
    if len(sig) < 2:
        return None
    prior_tasks = list(
        db.scalars(
            select(Task)
            .where(Task.status == "completed", Task.id != task.id, Task.created_at < task.created_at)
            .order_by(Task.created_at.desc())
            .limit(60)
        )
    )
    matches: list[Task] = []
    for p in prior_tasks:
        ps = _prompt_sig(p.prompt or "")
        if not ps:
            continue
        union = sig | ps
        if union and len(sig & ps) / len(union) >= 0.5:
            matches.append(p)
    if not matches:
        return None
    prev = matches[0]
    prev_usage = (prev.result or {}).get("usage") or {} if isinstance(prev.result, dict) else {}
    prev_tokens = int(prev_usage.get("total_tokens") or 0)
    prev_seconds = round((prev.finished_at - prev.started_at).total_seconds(), 1) if prev.finished_at and prev.started_at else None
    speedup = round(prev_seconds / cur_seconds, 1) if (prev_seconds and cur_seconds and cur_seconds > 0) else None
    token_saved_pct = round((1 - cur_tokens / prev_tokens) * 100) if (prev_tokens > 0 and cur_tokens > 0) else None
    return {
        "run_number": len(matches) + 1,
        "prev_task_id": str(prev.id),
        "prev_seconds": prev_seconds,
        "prev_tokens": prev_tokens or None,
        "speedup": speedup,
        "token_saved_pct": token_saved_pct,
    }


def keep_team(db: Session, task: Task) -> dict[str, Any]:
    """Promote ephemeral helpers from this job into reusable persistent Agent rows."""
    from agentoodle.core import agents
    from agentoodle.models import Agent

    helpers = _helpers(db, task)
    if not helpers:
        return {"created": [], "reused": [], "total": 0}
    created, reused = [], []
    for h in helpers:
        name = h["name"]
        existing = agents._free(db, name)
        if existing is not None and h["position"] and agents.structure.bare(h["position"]) != agents.structure.bare(agents.positions(db).get(existing.id)):
            name, existing = f"{h['position'][:100]} ({str(task.id)[:8]})", None           # another one of that name does other work: this one gets a name of its own, as everybody does (identity.name_them)
            existing = db.scalar(select(Agent).where(Agent.name == name))
        if existing is not None:
            reused.append({"id": str(existing.id), "name": existing.name})
            continue
        prompt = h["task"] or f"You are {h['name']}, a specialist agent promoted from job {str(task.id)[:8]}."
        agent = Agent(
            name=name,
            role=h["position"][:80] or "specialist",
            description=f"Promoted from job: {(task.prompt or '').strip()[:140]}",
            lifecycle_type="persistent",
            status="active",
            system_prompt=prompt,
            model_name=h["model"] or None,
            metadata_json={"promoted_from_task": str(task.id)},
        )
        db.add(agent)
        db.flush()
        created.append({"id": str(agent.id), "name": agent.name})
    db.commit()
    return {"created": created, "reused": reused, "total": len(created) + len(reused)}


def of(db: Session, task: Task) -> dict[str, Any]:
    """The receipt. It costs nothing: all of it is written down already."""
    from agentoodle.live import doing
    from agentoodle.tools.gateway import _changes_things

    steps = _steps(db, task)
    changes = undo.changes_of(db, task.id)
    last = {e.event_type: e for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == task.id, ExecutionEvent.event_type.in_({"answer.read_over", "answer.put_right", "answer.proof", RATED}))
                                                .order_by(ExecutionEvent.created_at))}
    rows, looked, lasting, kept = [], {}, [], {}
    for n, e in enumerate(steps, 1):
        d = e.details or {}
        name, args = str(d.get("tool") or ""), d.get("arguments") if isinstance(d.get("arguments"), dict) else {}
        ok = e.event_type == "tool.completed"
        rows.append({"n": n, "tool": name, "what": doing("tool.started", "", d), "ok": ok, "with": args, "came_back": str(d.get("result_preview") or ""), "at": e.created_at})
        kept[n] = d
        if ok:
            looked.update(dict.fromkeys(_addresses(args)))
            if name.startswith("int__") and _changes_things(name, args):
                lasting.append({"n": n, "tool": name, "what": doing("tool.started", "", d), "with": args})                     # a message that is out does not come back
    read, usage = last.get("answer.read_over"), (task.result or {}).get("usage") or {} if isinstance(task.result, dict) else {}
    proof = last.get("answer.proof")
    from agentoodle.core import contract as outcome_contract

    cur_tokens = int(usage.get("total_tokens") or 0)
    cur_seconds = round((task.finished_at - task.started_at).total_seconds(), 1) if task.finished_at and task.started_at else None
    helpers = _helpers(db, task)
    compounding = _compounding(db, task, cur_tokens, cur_seconds)
    contract = outcome_contract.verify_task(db, task, rows, changes, lasting, whole=lambda s: _text(db, task.id, kept[s["n"]])) if task.status in {"completed", "failed"} else None
    return {"task_id": str(task.id), "status": task.status, "steps": rows, "failed": sum(not r["ok"] for r in rows), "pages": list(looked), "changes": changes, "lasting": lasting,
            "can_undo": any(c["can_undo"] for c in changes),
            "checked": {"fine": not (read.details or {}).get("found"), "found": (read.details or {}).get("found") or "", "put_right": "answer.put_right" in last} if read is not None else None,
            "tokens": cur_tokens, "seconds": cur_seconds,
            "helpers": helpers, "compounding": compounding, "contract": contract,
            "proof": (proof.details or {}).get("statements") if proof is not None else None,
            "rated": {"right": (last[RATED].details or {}).get("right"), "words": (last[RATED].details or {}).get("words") or ""} if RATED in last else None}


def rate(db: Session, task: Task, right: bool, words: str = "") -> None:
    """The person says whether the answer was right. It counts more than any grader's word: it stands in the run the team learns from (overseer/learning.py, which reads the run once
    more when it was learned from already), and what they write is read for how they want things (agents/owner_model.py)."""
    from agentoodle.cognition import reasoning
    from agentoodle.services.execution_events import add_execution_event

    words = " ".join(words.split())
    add_execution_event(db, RATED, f"The person says this answer was {'right' if right else 'NOT right'}" + (f": {words}" if words else ""), task_id=task.id, details={"right": right, "words": words})
    reasoning.turned_out(db, str(task.id), right)
    if not right:                                              # what was known by heart for these words is forgotten at once
        from agentoodle.core import known

        known.reject(db, str(task.prompt or ""))
    db.commit()


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[*_`\\\"“”]+", "", text).casefold().split())


async def prove(db: Session, task: Task, chat: Any = None) -> list[dict[str, Any]]:
    """What each statement of the answer rests on. Asked for when somebody opens the receipt, and then kept."""
    from agentoodle.services.execution_events import add_execution_event

    answer = str((task.result or {}).get("final_output") or "") if isinstance(task.result, dict) else ""
    if not answer.strip():
        return []
    if (kept := of(db, task)["proof"]) is not None:
        return kept
    if chat is None:
        from agentoodle.llm.ollama import OllamaClient
        from agentoodle.llm.priority import set_priority
        from agentoodle.llm.roles import role_model

        set_priority("high")                                     # somebody has opened it and looks at it

        async def chat(messages: list[dict[str, Any]], schema: Any) -> dict[str, Any]:
            return await OllamaClient().chat(messages, model=role_model("decision"), temperature=0.0, response_format=schema, think=False)
    texts = [_text(db, task.id, e.details or {}) for e in _steps(db, task)]
    told = "\n\n".join(f"STEP {n}: {(e.details or {}).get('tool')} {json.dumps((e.details or {}).get('arguments') or {}, ensure_ascii=False, default=str)}"
                       f"{'' if e.event_type == 'tool.completed' else ' FAILED'}\nCAME BACK: {text}" for n, (e, text) in enumerate(zip(_steps(db, task), texts), 1))
    reply = await chat([{"role": "system", "content": PROOF}, {"role": "user", "content": f"QUESTION:\n{task.prompt}\n\nSTEPS:\n{told or '(none)'}\n\nANSWER:\n{answer}"}], _SCHEMA)
    out = []
    for s in json.loads(reply.get("content") or "{}").get("statements") or []:
        on, n, words = s.get("rests_on"), int(s.get("step") or 0), str(s.get("words") or "").strip()
        where = texts[n - 1] if on == "step" and 0 < n <= len(texts) else task.prompt if on == "question" else ""
        if on in {"step", "question"} and not (words and _plain(words) in _plain(where)):
            on, n, words = "nothing", 0, ""                         # the words it gave do not stand there
        out.append({"statement": str(s.get("statement") or ""), "rests_on": on, "step": n if on == "step" else 0, "words": words})
    add_execution_event(db, "answer.proof", f"Looked up what {len(out)} statements rest on", task_id=task.id, details={"statements": out})
    db.commit()
    return out
