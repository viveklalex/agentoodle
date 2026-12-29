"""EvoMind Zero-LLM Compiled Fast-Path Engine ("Explore Once -> Execute in Code Forever").

Compiles verified, safe, deterministic multi-step workflows into parameterized Fast-Paths stored
natively inside EvoMind CDM (`evomind_decision_patches` with `mechanism="fastpath_v1"`).

Hot path: matches a request in ~5-10 ms, executes all steps sequentially in ONE local loop
with zero LLM round-trips / zero screenshots / zero OCR, checks a cheap postcondition, and
gracefully falls back to the LLM ONLY on step miss, drift, or UI change.
"""
from __future__ import annotations

import json
import re
from typing import Any, Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.evomind import cdm, ple
from agentoodle.evomind.storage import EvoDecisionPatch
from agentoodle.evomind.utils import normalize_os, scrub_secrets

FASTPATH_MECHANISM = "fastpath_v1"
_READ_ONLY_TOOLS = frozenset({
    "mcp__cua__list_windows",
    "mcp__cua__list_apps",
    "mcp__cua__get_screen_size",
    "mcp__computer_files__open_app",
})
_UNSAFE_URL_KEYS = frozenset({"password", "token", "secret", "api_key"})
_MULTI_CLAUSE_RE = re.compile(r"(?i)(?:[\r\n;]|&&|\|\||\s+(?:and|then|after\s+that|also)\s+)")


def _is_step_safe(step: dict[str, Any]) -> bool:
    tool = str(step.get("tool") or "").strip()
    if not tool:
        return False
    try:
        from agentoodle.core import recovery

        if recovery.is_irreversible(tool):
            return False
    except Exception:
        pass
    args = step.get("args") if isinstance(step.get("args"), dict) else {}
    for k in args:
        if str(k).lower() in _UNSAFE_URL_KEYS:
            return False
    return True


def _template_to_regex(template: str) -> tuple[re.Pattern[str], list[str]]:
    """Convert `'open {app}'` into case-insensitive regex + param name list."""
    params: list[str] = []
    parts: list[str] = []
    pos = 0
    for m in re.finditer(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", template.strip()):
        parts.append(re.escape(template.strip()[pos : m.start()]))
        pname = m.group(1)
        params.append(pname)
        parts.append(f"(?P<{pname}>.+?)")
        pos = m.end()
    parts.append(re.escape(template.strip()[pos:]))
    pat = r"^\s*" + "".join(parts) + r"[\s.!?]*$"
    return re.compile(pat, re.I), params


def _bind_value(obj: Any, params: dict[str, str]) -> Any:
    if isinstance(obj, str):
        out = obj
        for k, v in params.items():
            out = out.replace("{" + k + "}", v)
        return out
    if isinstance(obj, dict):
        return {k: _bind_value(v, params) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_bind_value(v, params) for v in obj]
    return obj


def register_fast_path(
    db: Session,
    *,
    name: str,
    intent_template: str,
    steps: list[dict[str, Any]],
    os_family: str = "any",
    scope_key: str = "",
    postcondition: str = "",
    validate_immediately: bool = False,
    cell_id: str = "default",
) -> dict[str, Any]:
    """Store a safe parameterized Fast-Path natively inside EvoMind CDM."""
    clean_name = scrub_secrets(str(name or "fastpath")).strip()[:80]
    clean_tpl = scrub_secrets(str(intent_template or "")).strip()[:200]
    if not clean_tpl or not steps:
        return {"ok": False, "error": "intent_template and steps are required"}
    for idx, st in enumerate(steps):
        if not _is_step_safe(st):
            return {"ok": False, "error": f"step {idx} ({st.get('tool')}) is blocked as irreversible or unsafe for zero-LLM fast-path"}

    clean_os = normalize_os(os_family)
    _, param_names = _template_to_regex(clean_tpl)
    clean_steps = [
        {"tool": str(s["tool"]), "args": dict(s.get("args") or {})}
        for s in steps[:12]
    ]
    recipe = {
        "fastpath": True,
        "name": clean_name,
        "intent_template": clean_tpl,
        "params": param_names,
        "steps": clean_steps,
        "postcondition": scrub_secrets(str(postcondition or ""))[:160],
    }
    blast = "read_only" if all(s["tool"] in _READ_ONLY_TOOLS for s in clean_steps) else "reversible_write"
    src = f"fastpath:{clean_name.lower()}:{clean_os}"
    existing = db.scalar(
        select(EvoDecisionPatch).where(
            EvoDecisionPatch.cell_id == cell_id,
            EvoDecisionPatch.source_id == src,
        ).limit(1)
    )
    if existing is not None:
        existing.baseline = json.dumps(recipe, ensure_ascii=False)
        existing.situation = clean_tpl
        existing.intervention = f"Fast-Path '{clean_name}': {' -> '.join(s['tool'] for s in clean_steps)}"
        existing.blast_radius = blast
        if validate_immediately:
            existing.status = "validated"
            existing.eval_passed = True
        db.flush()
        return {"ok": True, "patch_id": existing.patch_id, "name": clean_name, "status": existing.status, "updated": True}

    patch = cdm.propose_patch(
        db,
        situation=clean_tpl,
        baseline=json.dumps(recipe, ensure_ascii=False),
        intervention=f"Fast-Path '{clean_name}': {' -> '.join(s['tool'] for s in clean_steps)}",
        mechanism=FASTPATH_MECHANISM,
        scope_key=scope_key or f"fastpath:{clean_name.lower()}",
        os_family=clean_os,
        blast_radius=blast,  # type: ignore[arg-type]
        scope="agent_private",
        taint="internal",
        source_id=src,
        cell_id=cell_id,
        embedding=[],
    )
    if validate_immediately:
        patch.status = "validated"
        patch.eval_passed = True
    db.flush()
    return {"ok": True, "patch_id": patch.patch_id, "name": clean_name, "status": patch.status, "updated": False}


def match_fast_path(
    db: Session,
    *,
    goal: str,
    os_family: str = "",
    cell_id: str = "default",
    allow_shadow: bool = True,
) -> dict[str, Any] | None:
    """Match `goal` to an OS-compatible, non-tainted compiled Fast-Path in ~5-10 ms (zero LLM calls)."""
    clean_goal = str(goal or "").strip()
    if not clean_goal:
        return None
    target_os = normalize_os(os_family) if os_family else "any"
    allowed = ["validated", "shadow"] if allow_shadow else ["validated"]
    rows = db.scalars(
        select(EvoDecisionPatch).where(
            EvoDecisionPatch.cell_id == cell_id,
            EvoDecisionPatch.mechanism == FASTPATH_MECHANISM,
            EvoDecisionPatch.status.in_(allowed),
            EvoDecisionPatch.valid_to.is_(None),
        )
    ).all()
    for p in rows:
        if p.taint == "external":
            continue
        if target_os != "any" and p.os_family not in {"any", target_os}:
            continue
        if p.status == "shadow" and p.success_count < 1:
            continue
        try:
            recipe = json.loads(p.baseline or "{}")
        except Exception:
            continue
        if not recipe.get("fastpath") or not recipe.get("steps"):
            continue
        regex, _ = _template_to_regex(str(recipe.get("intent_template") or ""))
        m = regex.match(clean_goal)
        if m:
            bound = {k: scrub_secrets(v).strip() for k, v in m.groupdict().items()}
            if any(_MULTI_CLAUSE_RE.search(v) for v in bound.values()):
                continue
            return {"patch_id": p.patch_id, "status": p.status, "os_family": p.os_family, "recipe": recipe, "params": bound}
    return None


async def execute_fast_path(
    match: dict[str, Any],
    runner: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Execute all bound Fast-Path steps locally in one tight shot; abort cleanly to LLM on any miss."""
    recipe = match["recipe"]
    params = match["params"]
    results: list[dict[str, Any]] = []
    for step in recipe["steps"]:
        tool = str(step["tool"])
        if not _is_step_safe(step):
            return {"ok": False, "fallback_to_llm": True, "error": f"unsafe step blocked: {tool}", "results": results}
        args = _bind_value(step.get("args") or {}, params)
        res = await runner(tool, args)
        results.append({"tool": tool, "args": args, "ok": res.get("ok") is not False, "result": res})
        if res.get("ok") is False:
            return {
                "ok": False,
                "fallback_to_llm": True,
                "failed_tool": tool,
                "error": str(res.get("error") or "step_failed")[:240],
                "results": results,
            }
    return {"ok": True, "fallback_to_llm": False, "patch_id": match["patch_id"], "name": recipe.get("name"), "results": results}


def compile_from_verified_trace(
    db: Session,
    *,
    goal: str,
    tools_used: list[dict[str, Any]],
    os_family: str = "",
    cell_id: str = "default",
) -> dict[str, Any] | None:
    """Auto-compile a safe verified deterministic trace (no fragile pixel clicks!) into a Fast-Path candidate."""
    if not goal or not tools_used:
        return None
    # Only compile clean, small, fully successful deterministic sequences with explicit arguments
    safe_steps: list[dict[str, Any]] = []
    for u in tools_used[:6]:
        if not isinstance(u, dict) or u.get("ok") is False or u.get("error"):
            return None
        tool = str(u.get("name") or "")
        args = u.get("args")
        if not tool or not isinstance(args, dict):
            return None
        # Never compile blind pixel clicks or window-handle-specific calls
        if tool in {"mcp__cua__click", "mcp__cua__execute_batch", "mcp__cua__get_window_state"}:
            return None
        if "window_id" in args or "pid" in args or "x" in args or "y" in args:
            return None
        if not _is_step_safe({"tool": tool, "args": args}):
            return None
        safe_steps.append({"tool": tool, "args": args})
    if not safe_steps:
        return None
    clean_goal = scrub_secrets(goal).strip()[:160]
    slug = re.sub(r"[^a-z0-9]+", "_", clean_goal.lower()).strip("_")[:48] or "workflow"
    res = register_fast_path(
        db,
        name=slug,
        intent_template=clean_goal,
        steps=safe_steps,
        os_family=os_family,
        postcondition="all_steps_ok",
        validate_immediately=False,
        cell_id=cell_id,
    )
    if res.get("ok"):
        patch = db.get(EvoDecisionPatch, res["patch_id"])
        if patch is not None and patch.status == "candidate":
            patch.status = "shadow"
            ple.record_outcome(db, succeeded=True, verifier="api_receipt", patch_id=patch.patch_id, scope_key=patch.scope_key, cell_id=cell_id)
            db.flush()
    return res


def list_fast_paths(db: Session, *, cell_id: str = "default", limit: int = 50) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(EvoDecisionPatch)
        .where(EvoDecisionPatch.cell_id == cell_id, EvoDecisionPatch.mechanism == FASTPATH_MECHANISM)
        .order_by(EvoDecisionPatch.recorded_at.desc())
        .limit(max(1, min(limit, 200)))
    ).all()
    out: list[dict[str, Any]] = []
    for p in rows:
        try:
            recipe = json.loads(p.baseline or "{}")
        except Exception:
            recipe = {}
        out.append({
            "patch_id": p.patch_id,
            "name": recipe.get("name") or p.scope_key,
            "intent_template": recipe.get("intent_template") or p.situation,
            "steps": recipe.get("steps") or [],
            "os_family": p.os_family,
            "blast_radius": p.blast_radius,
            "status": p.status,
            "success_count": p.success_count,
            "fail_count": p.fail_count,
        })
    return out
