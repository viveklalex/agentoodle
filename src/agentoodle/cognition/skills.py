"""Phase 3 — skill compilation: a procedure that keeps working becomes a deterministic workflow that needs no model.

Source: procedures the learning loop marked TRUSTED (overseer/learning.py). For each, the tool calls of the jobs it
came from are lined up step by step: an argument that had the same value every time is a constant; one that varied
is a parameter the caller fills in. The result is a Skill: steps with {param} slots and an expected outcome (the tool
reports success). Running it goes through the tool gateway with the calling agent's own permissions, stops at the
first failed step and hands back to the model. Skills that stop working are retired.
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.cognition.models import Skill

_SLOT = re.compile(r"^\{([a-z0-9_]+)\}$")


def _calls(db: Session, task_id: str) -> list[dict[str, Any]]:
    from agentoodle.models import ExecutionEvent

    try:
        tid = uuid.UUID(str(task_id))
    except ValueError:
        return []
    rows = db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == tid, ExecutionEvent.event_type == "tool.completed")
                      .order_by(ExecutionEvent.created_at))
    out = []
    for e in rows:
        d = e.details or {}
        if d.get("ok", True) is False or not d.get("tool"):
            continue
        out.append({"tool": str(d["tool"]), "args": d.get("arguments") if isinstance(d.get("arguments"), dict) else {}})
    return out


def compile_runs(runs: list[list[dict[str, Any]]]) -> tuple[list[dict[str, Any]], list[str]] | None:
    """Line up the tool calls of several successful runs. Same shape required; varying values become parameters."""
    runs = [r for r in runs if r]
    if len(runs) < 2:
        return None
    shape = [c["tool"] for c in runs[0]]
    runs = [r for r in runs if [c["tool"] for c in r] == shape]
    if len(runs) < 2:
        return None
    steps, params = [], []
    for i, tool in enumerate(shape):
        keys = sorted({k for r in runs for k in (r[i]["args"] or {}) if not str(k).startswith("_")})
        args: dict[str, Any] = {}
        for k in keys:
            values = [json.dumps(r[i]["args"].get(k), sort_keys=True, default=str) for r in runs]
            if len(set(values)) == 1:
                args[k] = runs[0][i]["args"].get(k)
            else:
                name = re.sub(r"[^a-z0-9_]", "_", f"{tool.split('__')[-1]}_{k}".lower())[:60]
                if name in params:
                    name = f"{name}_{i}"
                params.append(name)
                args[k] = "{" + name + "}"
        steps.append({"tool": tool, "args": args, "expect": "ok"})
    return steps, params


def compile_trusted(db: Session, limit: int = 10) -> list[Skill]:
    from agentoodle.overseer.models import OverseerProcedure

    made = []
    for p in db.scalars(select(OverseerProcedure).where(OverseerProcedure.status == "trusted").limit(200)):
        if db.scalar(select(Skill.id).where(Skill.source_procedure == p.signature).limit(1)):
            continue
        compiled = compile_runs([_calls(db, t) for t in (p.task_ids or [])[-6:]])
        if not compiled:
            continue
        steps, params = compiled
        s = Skill(name=f"{p.kind} ({len(steps)} steps)"[:200], kind=p.kind, source_procedure=p.signature, params=params,
                  steps=steps, example=(p.goal or "")[:1000], embedding=p.embedding)
        db.add(s)
        made.append(s)
        if len(made) >= limit:
            break
    db.flush()
    return made


def search(db: Session, query: str, limit: int = 5) -> list[dict[str, Any]]:
    from agentoodle.llm import embeddings

    rows = list(db.scalars(select(Skill).where(Skill.status == "active")))
    q = embeddings.embed_many([query[:1500]]) if embeddings.model() else None
    scored = []
    for s in rows:
        if q and s.embedding and len(s.embedding) == len(q[0]):
            score = embeddings.cosine(q[0], s.embedding)
        else:
            words = set(re.findall(r"\w{4,}", query.lower()))
            score = len(words & set(re.findall(r"\w{4,}", (s.kind + " " + s.example).lower()))) / (len(words) or 1)
        scored.append((score, s))
    scored.sort(key=lambda x: -x[0])
    return [{"id": str(s.id), "name": s.name, "kind": s.kind, "params": s.params, "example": s.example[:200],
             "tools": [st["tool"] for st in s.steps], "runs": s.runs, "successes": s.successes, "score": round(sc, 3)}
            for sc, s in scored[:limit] if sc > 0.3]


def _fill(value: Any, params: dict[str, Any]) -> Any:
    if isinstance(value, str):
        m = _SLOT.match(value)
        if m:
            return params.get(m.group(1))
        return value
    if isinstance(value, dict):
        return {k: _fill(v, params) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, params) for v in value]
    return value


async def run(db: Session, agent, skill_id: str, params: dict[str, Any], task_id=None) -> dict[str, Any]:
    """Execute a compiled skill step by step through the gateway (the agent's own permissions apply)."""
    from agentoodle import taint
    from agentoodle.agents.fundamentals import load_profile, profile_text
    from agentoodle.hitl.controller import effective_tool_policy, hitl_config
    from agentoodle.hitl.supervisor import review
    from agentoodle.models import Task
    from agentoodle.tools.gateway import tool_gateway

    try:
        skill = db.get(Skill, uuid.UUID(str(skill_id)))
    except ValueError:
        skill = None
    if skill is None or skill.status != "active":
        return {"ok": False, "error": "No active skill with that id. Use skill_search first."}
    missing = [p for p in skill.params if p not in params]
    if missing:
        return {"ok": False, "error": f"Missing parameters: {', '.join(missing)}", "params": skill.params}
    results = []
    skill.runs += 1
    for i, step in enumerate(skill.steps, 1):
        args = _fill(step.get("args") or {}, params)
        policy = "always" if taint.needs_owner(db, task_id, step["tool"], args) else effective_tool_policy(db, hitl_config(db, agent.id), step["tool"], args)[0]
        if policy == "supervised":
            task = db.get(Task, uuid.UUID(str(task_id))) if task_id else None
            policy = "never" if task and (await review(task.prompt or "", step["tool"], args, profile_text(load_profile(db))))[0] else "always"
        if policy != "never":
            # What a person has to allow is never repeated unasked: the agent makes this call itself, where the question is put.
            return {"ok": False, "stopped_before": {"step": i, "tool": step["tool"], "arguments": args}, "results": results,
                    "note": "The steps before this one are done. This one may need the person's permission: call the tool yourself with these "
                            "arguments, then continue with your own tools."}
        try:
            r = await tool_gateway.execute(db, agent, step["tool"], args, task_id=task_id)
        except Exception as exc:  # noqa: BLE001
            r = {"ok": False, "error": str(getattr(exc, "detail", None) or exc)[:300]}
        ok = not (isinstance(r, dict) and (r.get("ok") is False or r.get("error")))
        results.append({"step": i, "tool": step["tool"], "ok": ok,
                        "result": r if len(json.dumps(r, default=str)) < 3000 else str(r)[:3000]})
        if not ok:
            _retire_if_failing(skill)
            return {"ok": False, "failed_step": i, "results": results,
                    "note": "The skill stopped at a failed step. Continue this part yourself with your tools."}
    skill.successes += 1
    return {"ok": True, "results": results}


def _retire_if_failing(skill: Skill) -> None:
    if skill.runs >= 4 and skill.successes / skill.runs < 0.5:
        skill.status = "retired"
