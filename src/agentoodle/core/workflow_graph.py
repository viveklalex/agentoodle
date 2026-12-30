"""Self-Compiling Workflow Graphs ("Think Once, Run as Deterministic Code Forever").

Compiles a verified multi-step winning run into a parameterized, deterministic workflow graph with:
  - Typed input parameters (e.g. url, query, month, year, path)
  - Automatic cross-step dataflow links (`{{s1.tab_id}}`, `{{s2.data_path}}`)
  - Deterministic post-condition assertions per step (`ok_true`, `key_exists`, `non_empty`, `status_eq`, `min_count`)
  - Native replay through the normal tool gate (zero permission bypass, 0 LLM calls on exact match)
  - Single-step self-healing on drift (preserves completed steps `s1..s_{k-1}`, wakes LLM ONLY for failed step `#k`,
    and patches ONLY that node back into the graph!)

Persisted with zero DB migrations in `platform_settings` (`key="compiled_workflow_graphs"`).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from typing import Any, Awaitable, Callable

from sqlalchemy import select

from agentoodle.db import SessionLocal
from agentoodle.models import PlatformSetting
from agentoodle.timeutil import now

logger = logging.getLogger(__name__)

SETTINGS_KEY = "compiled_workflow_graphs"
MAX_GRAPHS = 100
_UNSAFE_TOOL_HINTS = (
    "handover_to_user",
    "fill_credential",
    "delete",
    "remove",
    "drop",
    "send_mail",
    "send_message",
    "post_",
    "pay",
    "buy",
    "purchase",
    "install",
    "kill_",
    "shutdown",
    "restart",
)
_MONTH_RE = re.compile(
    r"\b(january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\b",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://[^\s'\",)>]+", re.IGNORECASE)
_DOMAIN_RE = re.compile(r"\b([a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|io|ai|dev|co|in|app|gov|edu))\b", re.IGNORECASE)
_TEMPLATE_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")
_STOP_WORDS = frozenset({
    "the", "a", "an", "and", "or", "to", "for", "of", "in", "on", "with", "me", "my", "please",
    "can", "you", "could", "it", "this", "that", "from", "into", "is", "are", "then", "also",
})
_EPHEMERAL_ARGS = frozenset({"agent_id", "confirm_sensitive"})
_CAPTURE_KEYS = ("tab_id", "data_path", "path", "url", "credential_id", "result_ref", "closed_tab_id", "file_path")


def _open_json(value: Any) -> Any:
    """Unwrap nested JSON/MCP content envelopes into plain Python data."""
    if isinstance(value, dict):
        if value.get("structured_content") and isinstance(value["structured_content"], dict):
            return value["structured_content"]
        content = value.get("content")
        if isinstance(content, list) and len(content) == 1 and isinstance(content[0], str):
            try:
                parsed = json.loads(content[0])
                if isinstance(parsed, dict):
                    return parsed
            except (ValueError, TypeError):
                pass
        return value
    if isinstance(value, str) and value.lstrip()[:1] in ("{", "["):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return value
    return value


def _canonical_intent(goal: str) -> str:
    """Replace typed parameter literals (URL, domain, month, year) with placeholders so parameterized repeats match 100%."""
    txt = str(goal or "").lower()
    txt = _URL_RE.sub(" __url__ ", txt)
    txt = _DOMAIN_RE.sub(" __url__ ", txt)
    txt = _MONTH_RE.sub(" __month__ ", txt)
    txt = re.sub(r"\b20\d{2}\b", " __year__ ", txt)
    return txt


def _norm_tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9_]+", _canonical_intent(text))
    return [w for w in words if len(w) >= 2 and w not in _STOP_WORDS]


def _intent_key(goal: str) -> str:
    norm = " ".join(_norm_tokens(goal))
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _extract_goal_params(goal: str) -> dict[str, dict[str, str]]:
    """Extract generic typed parameters from a natural-language goal (zero site/domain hardcoding)."""
    found: dict[str, dict[str, str]] = {}
    txt = str(goal or "")
    u = _URL_RE.search(txt)
    if u:
        found["url"] = {"name": "url", "type": "url", "example": u.group(0).rstrip(".,;")}
    else:
        d = _DOMAIN_RE.search(txt)
        if d:
            found["url"] = {"name": "url", "type": "url", "example": f"https://{d.group(1).lower()}"}
            found["domain"] = {"name": "domain", "type": "string", "example": d.group(1).lower()}
    m = _MONTH_RE.search(txt)
    if m:
        found["month"] = {"name": "month", "type": "string", "example": m.group(1).lower()}
    y = re.search(r"\b(20\d{2})\b", txt)
    if y:
        found["year"] = {"name": "year", "type": "integer", "example": y.group(1)}
    return found


def _load_all() -> list[dict[str, Any]]:
    try:
        with SessionLocal() as db:
            row = db.get(PlatformSetting, SETTINGS_KEY)
            raw = row.value if row and isinstance(row.value, dict) else {}
            items = raw.get("graphs") if isinstance(raw, dict) else []
            return [dict(g) for g in (items or []) if isinstance(g, dict)]
    except Exception:  # noqa: BLE001
        logger.exception("could not load compiled workflow graphs")
        return []


def _save_all(graphs: list[dict[str, Any]]) -> None:
    try:
        with SessionLocal() as db:
            row = db.get(PlatformSetting, SETTINGS_KEY) or PlatformSetting(key=SETTINGS_KEY, value={})
            row.value = {"graphs": list(graphs)[-MAX_GRAPHS:]}
            db.add(row)
            db.commit()
    except Exception:  # noqa: BLE001
        logger.exception("could not save compiled workflow graphs")


def list_graphs() -> list[dict[str, Any]]:
    """Return all compiled workflow graphs sorted by most recently updated."""
    graphs = _load_all()
    graphs.sort(key=lambda g: str(g.get("updated_at") or ""), reverse=True)
    return graphs


def get_graph(graph_id: str) -> dict[str, Any] | None:
    gid = str(graph_id or "").strip()
    return next((g for g in _load_all() if g.get("id") == gid), None)


def delete_graph(graph_id: str) -> bool:
    gid = str(graph_id or "").strip()
    graphs = _load_all()
    kept = [g for g in graphs if g.get("id") != gid]
    if len(kept) == len(graphs):
        return False
    _save_all(kept)
    return True


def _is_safe_to_compile(tool_name: str, args: dict[str, Any]) -> bool:
    low = str(tool_name or "").lower()
    if any(tok in low for tok in _UNSAFE_TOOL_HINTS):
        return False
    if args.get("confirm_sensitive"):
        return False
    if low in {"notes", "ask_first", "find_tools", "result_read"}:
        return False
    return True


def _build_assertions(res: dict[str, Any]) -> list[dict[str, Any]]:
    """Derive deterministic post-condition assertions directly from what a winning step returned."""
    checks: list[dict[str, Any]] = [{"type": "ok_true"}]
    if not isinstance(res, dict):
        return checks
    for key in ("tab_id", "data_path", "path"):
        if isinstance(res.get(key), str) and res[key].strip():
            checks.append({"type": "key_exists", "key": key})
    if isinstance(res.get("status"), int) and 200 <= res["status"] < 400:
        checks.append({"type": "status_eq", "key": "status", "value": res["status"]})
    for key in ("text", "nodes", "items", "rows"):
        val = res.get(key)
        if isinstance(val, (str, list)) and len(val) > 0:
            checks.append({"type": "non_empty", "key": key})
            break
    if isinstance(res.get("count"), int) and res["count"] >= 1:
        checks.append({"type": "min_count", "key": "count", "value": 1})
    return checks


def check_assertions(assertions: list[dict[str, Any]], raw_result: Any) -> tuple[bool, str]:
    """Evaluate deterministic post-condition assertions (pure Python, zero LLM, <0.1 ms)."""
    res = _open_json(raw_result)
    if not isinstance(res, dict):
        return (False, "Result is not a JSON object") if assertions else (True, "")
    for a in assertions or []:
        t = str(a.get("type") or "")
        k = str(a.get("key") or "")
        if t == "ok_true":
            if res.get("ok") is False or res.get("error"):
                return False, f"ok_true failed: {res.get('error') or 'ok=False'}"
        elif t == "key_exists":
            if k not in res or res.get(k) in (None, ""):
                return False, f"Missing required key {k!r}"
        elif t == "non_empty":
            val = res.get(k)
            if not isinstance(val, (str, list, dict)) or len(val) == 0:
                return False, f"Key {k!r} is empty"
        elif t == "status_eq":
            if res.get(k) != a.get("value"):
                return False, f"Expected {k}=={a.get('value')!r}, got {res.get(k)!r}"
        elif t == "min_count":
            val = res.get(k)
            if not isinstance(val, (int, float)) or val < int(a.get("value") or 1):
                return False, f"Expected {k}>={a.get('value')}, got {val!r}"
        elif t == "contains":
            if str(a.get("value") or "").lower() not in str(res.get(k) or "").lower():
                return False, f"Key {k!r} missing expected text {a.get('value')!r}"
    return True, ""


def _parse_call_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return dict(raw_args)
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
            return dict(parsed) if isinstance(parsed, dict) else {}
        except (ValueError, TypeError):
            return {}
    return {}


def _templatize_value(val: Any, value_map: dict[str, str]) -> Any:
    """Replace exact literal strings matching captured step outputs or goal params with `{{var}}` templates."""
    if isinstance(val, str):
        if val in value_map:
            return "{{" + value_map[val] + "}}"
        stripped = val.rstrip("/")
        if stripped in value_map and not val.startswith("about:"):
            return "{{" + value_map[stripped] + "}}"
        out = val
        for lit, ref in sorted(value_map.items(), key=lambda kv: -len(kv[0])):
            if len(lit) >= 8 and lit in out and not ref.startswith("s"):
                out = out.replace(lit, "{{" + ref + "}}")
        return out
    if isinstance(val, list):
        return [_templatize_value(x, value_map) for x in val]
    if isinstance(val, dict):
        return {k: _templatize_value(v, value_map) for k, v in val.items()}
    return val


def compile_from_trace(
    goal: str,
    brought: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]],
    *,
    name: str = "",
) -> dict[str, Any] | None:
    """Compile a verified multi-step execution trace (`brought`) into a parameterized workflow graph.

    Returns `None` if fewer than 2 safe steps succeeded or any unsafe/sensitive step is present.
    """
    if not goal or not brought:
        return None
    params_map = _extract_goal_params(goal)
    value_map: dict[str, str] = {}
    for pname, pmeta in params_map.items():
        ex = str(pmeta.get("example") or "")
        if ex:
            value_map[ex] = pname
            value_map[ex.rstrip("/")] = pname

    steps: list[dict[str, Any]] = []
    for calls, results in brought:
        for call, res in zip(calls or [], results or []):
            fn = (call.get("function") or {}) if isinstance(call, dict) else {}
            tool_name = str(fn.get("name") or "").strip()
            args = _parse_call_args(fn.get("arguments"))
            if not tool_name or not _is_safe_to_compile(tool_name, args):
                return None
            opened = _open_json(res)
            if not isinstance(opened, dict) or opened.get("ok") is False or opened.get("blocked_by"):
                continue
            step_id = f"s{len(steps) + 1}"
            clean_args = {k: v for k, v in args.items() if k not in _EPHEMERAL_ARGS}
            templated = _templatize_value(clean_args, value_map)
            captures: dict[str, str] = {}
            for ck in _CAPTURE_KEYS:
                cv = opened.get(ck)
                if isinstance(cv, str) and cv.strip():
                    captures[ck] = ck
                    # Link subsequent steps automatically to this step's output!
                    value_map[cv] = f"{step_id}.{ck}"
                    if ck == "url":
                        value_map[cv.rstrip("/")] = f"{step_id}.{ck}"
            steps.append({
                "step_id": step_id,
                "tool": tool_name,
                "args": templated,
                "capture": captures,
                "assertions": _build_assertions(opened),
            })

    if len(steps) < 2 or len(steps) > 20:
        return None

    ikey = _intent_key(goal)
    tokens = _norm_tokens(goal)
    now_iso = now().isoformat()
    graph = {
        "id": f"wg_{uuid.uuid4().hex[:10]}",
        "intent_key": ikey,
        "name": (name or goal.strip())[:100],
        "intent_template": goal.strip()[:240],
        "keywords": list(dict.fromkeys(tokens))[:16],
        "params": list(params_map.values()),
        "steps": steps,
        "stats": {"runs": 0, "passes": 0, "repairs": 0, "avg_ms": 0.0},
        "version": 1,
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    return graph


def save_graph(graph: dict[str, Any], *, persist: bool = True) -> dict[str, Any]:
    """Upsert compiled graph by `intent_key` (preserves stats if updating existing workflow)."""
    if not persist:
        return graph
    graphs = _load_all()
    existing_idx = next((i for i, g in enumerate(graphs) if g.get("intent_key") == graph.get("intent_key")), None)
    if existing_idx is not None:
        old = graphs[existing_idx]
        graph["id"] = old.get("id", graph["id"])
        graph["version"] = int(old.get("version") or 1) + 1
        graph["stats"] = old.get("stats") or graph["stats"]
        graph["created_at"] = old.get("created_at") or graph["created_at"]
        graphs[existing_idx] = graph
    else:
        graphs.append(graph)
    _save_all(graphs)
    return graph


def match_goal(goal: str, *, graphs: list[dict[str, Any]] | None = None) -> tuple[dict[str, Any], dict[str, str]] | None:
    """Match a new goal against compiled workflow graphs and bind typed parameters deterministically (0 LLM calls).

    Exact `intent_key` match wins immediately; otherwise matches high-overlap (`>= 0.72`) parameterized intents
    where all declared required params are extractable from the new goal.
    """
    pool = graphs if graphs is not None else _load_all()
    if not pool:
        return None
    ikey = _intent_key(goal)
    new_params = {k: v["example"] for k, v in _extract_goal_params(goal).items()}
    new_toks = set(_norm_tokens(goal))

    for g in pool:
        if g.get("intent_key") == ikey:
            bound = {p["name"]: new_params.get(p["name"], p.get("example", "")) for p in (g.get("params") or [])}
            return g, bound

    best: tuple[float, dict[str, Any], dict[str, str]] | None = None
    for g in pool:
        g_toks = set(g.get("keywords") or [])
        if not g_toks or not new_toks:
            continue
        inter = len(g_toks & new_toks)
        union = len(g_toks | new_toks)
        score = inter / union if union else 0.0
        if score < 0.72:
            continue
        bound: dict[str, str] = {}
        ok_all = True
        for p in g.get("params") or []:
            pname = str(p.get("name") or "")
            if pname in new_params:
                bound[pname] = new_params[pname]
            elif p.get("example"):
                bound[pname] = str(p["example"])
            else:
                ok_all = False
                break
        if ok_all and (best is None or score > best[0]):
            best = (score, g, bound)
    return (best[1], best[2]) if best else None


def resolve_templates(obj: Any, ctx: dict[str, Any]) -> Any:
    """Recursively resolve `{{param}}` and `{{s1.tab_id}}` placeholders from runtime context."""
    if isinstance(obj, str):
        full = _TEMPLATE_RE.fullmatch(obj.strip())
        if full:
            key = full.group(1)
            return ctx[key] if key in ctx else obj

        def _rep(m: re.Match[str]) -> str:
            key = m.group(1)
            return str(ctx[key]) if key in ctx else m.group(0)

        return _TEMPLATE_RE.sub(_rep, obj)
    if isinstance(obj, list):
        return [resolve_templates(x, ctx) for x in obj]
    if isinstance(obj, dict):
        return {k: resolve_templates(v, ctx) for k, v in obj.items()}
    return obj


async def execute_graph(
    graph: dict[str, Any],
    bindings: dict[str, Any],
    runner: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
    *,
    persist_stats: bool = True,
) -> dict[str, Any]:
    """Execute a compiled workflow graph deterministically step-by-step with per-step assertions.

    On drift at step `#k`, STOPS immediately at `#k` (preserving all completed outputs `s1..s_{k-1}`)
    and returns structured repair context so the LLM repairs ONLY step `#k` instead of restarting from step `#1`.
    """
    t0 = time.perf_counter()
    ctx: dict[str, Any] = {str(k): v for k, v in (bindings or {}).items()}
    steps = list(graph.get("steps") or [])
    executed: list[dict[str, Any]] = []

    for idx, step in enumerate(steps):
        sid = str(step.get("step_id") or f"s{idx + 1}")
        tool = str(step.get("tool") or "")
        args = resolve_templates(dict(step.get("args") or {}), ctx)
        try:
            raw = await runner(tool, args)
        except Exception as exc:  # noqa: BLE001
            raw = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        passed, reason = check_assertions(list(step.get("assertions") or []), raw)
        opened = _open_json(raw)
        executed.append({"step_id": sid, "tool": tool, "args": args, "ok": passed, "result": opened, **({"error": reason} if not passed else {})})
        if not passed:
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
            if persist_stats:
                _record_stats(str(graph.get("id") or ""), passed=False, elapsed_ms=elapsed_ms)
                try:
                    from agentoodle.core import experience_graph

                    _sc, skey = experience_graph.state_key_for(tool, args)
                    experience_graph.record_outcome(skey, tool, args, ok=False, error=reason)
                except Exception:  # noqa: BLE001
                    pass
            return {
                "ok": False,
                "mode": "compiled_graph_drifted",
                "graph_id": graph.get("id"),
                "failed_step_index": idx,
                "failed_step_id": sid,
                "failed_tool": tool,
                "failure_reason": reason,
                "completed_steps": executed[:-1],
                "context": ctx,
                "remaining_steps": steps[idx + 1 :],
                "elapsed_ms": elapsed_ms,
                "llm_calls": 0,
            }
        if isinstance(opened, dict):
            for ck, src_key in (step.get("capture") or {}).items():
                if src_key in opened and opened[src_key] not in (None, ""):
                    ctx[f"{sid}.{ck}"] = opened[src_key]

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    if persist_stats:
        _record_stats(str(graph.get("id") or ""), passed=True, elapsed_ms=elapsed_ms)
    return {
        "ok": True,
        "mode": "compiled_graph",
        "graph_id": graph.get("id"),
        "graph_version": graph.get("version", 1),
        "steps_run": len(executed),
        "elapsed_ms": elapsed_ms,
        "executed": executed,
        "context": ctx,
        "llm_calls": 0,
    }


def patch_step(graph_id: str, step_id: str, new_tool: str, new_args: dict[str, Any], *, new_assertions: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    """Self-healing patch: replace ONLY the drifted step node inside a compiled graph."""
    if not _is_safe_to_compile(new_tool, new_args):
        return None
    graphs = _load_all()
    for g in graphs:
        if g.get("id") != graph_id:
            continue
        for s in g.get("steps") or []:
            if s.get("step_id") == step_id:
                s["tool"] = new_tool
                s["args"] = {k: v for k, v in dict(new_args or {}).items() if k not in _EPHEMERAL_ARGS}
                if new_assertions is not None:
                    s["assertions"] = list(new_assertions)
                g["version"] = int(g.get("version") or 1) + 1
                stats = dict(g.get("stats") or {})
                stats["repairs"] = int(stats.get("repairs") or 0) + 1
                g["stats"] = stats
                g["updated_at"] = now().isoformat()
                _save_all(graphs)
                return g
    return None


def _record_stats(graph_id: str, *, passed: bool, elapsed_ms: float) -> None:
    if not graph_id:
        return
    graphs = _load_all()
    for g in graphs:
        if g.get("id") != graph_id:
            continue
        stats = dict(g.get("stats") or {})
        runs = int(stats.get("runs") or 0) + 1
        passes = int(stats.get("passes") or 0) + (1 if passed else 0)
        prev_avg = float(stats.get("avg_ms") or 0.0)
        stats["runs"] = runs
        stats["passes"] = passes
        stats["avg_ms"] = round(((prev_avg * (runs - 1)) + elapsed_ms) / runs, 1)
        g["stats"] = stats
        g["updated_at"] = now().isoformat()
        _save_all(graphs)
        return
