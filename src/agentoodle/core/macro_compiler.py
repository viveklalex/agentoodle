"""Trace -> Resilient Semantic Recipe Compiler ("Show Me Once, It Owns That Job Forever").

Converts a raw cross-OS semantic demonstration trace from `omni_desktop.recorder` into a:
1. Clean, deduplicated, secret-scrubbed semantic workflow (NO brittle raw pixels!).
2. Automatically modality-upgraded execution plan:
   - Spreadsheet/document files -> `code_read_table` (fast Python execution instead of clicking Excel)
   - Web/browser sessions -> `browser_semantic` (direct filter URLs, deduplication, login/CAPTCHA pause)
   - Desktop apps -> `semantic_element` (role + name + hotkey + delta postconditions)
3. Irreversibility-locked safety gates (`Send`, `Submit`, `Apply`, `Delete`, `Pay`, `Publish` -> Draft only!)
4. Ready-to-run Agentoodle task prompt + schedule helper wired into `jobs.service.define()`.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from agentoodle.evomind import cdm as evomind_cdm
from agentoodle.evomind.utils import normalize_os, scrub_secrets

_DATA_FILE_RE = re.compile(r"([A-Za-z0-9_.\- ()]+\.(?:xlsx|xls|csv|tsv|json|pdf|docx))", re.I)
_BROWSER_HINT_RE = re.compile(r"(?i)\b(chrome|edge|msedge|firefox|safari|brave|opera|vivaldi|chromium)\b")
_SPREADSHEET_HINT_RE = re.compile(r"(?i)\b(excel|libreoffice\s+calc|calc|numbers|spreadsheet)\b")
# A step that sends, pays or deletes is never done by a taught workflow without the person.
_IRREVERSIBLE_RE = re.compile(r"(?i)\b(send|submit|apply|purchase|buy|pay|checkout|transfer|publish|post|delete|remove|permanent|empty\s+trash|kill|terminate|unsubscribe|revoke|deploy)\b")
_IGNORE_EVENT_TITLE_RE = re.compile(r"(?i)\b(agentoodle|localhost:8001|127\.0\.0\.1:8001)\b")


def _extract_query_params(url: str) -> dict[str, str]:
    out: dict[str, str] = {}
    if not url:
        return out
    try:
        for k, vals in parse_qs(urlparse(url).query).items():
            if str(vals[0]).strip():
                out[k] = scrub_secrets(str(vals[0]).strip())
    except ValueError:
        pass
    return out


def _detect_modality(ev: dict[str, Any]) -> str:
    app = str(ev.get("app") or "")
    title = str(ev.get("title") or "")
    url = str(ev.get("url") or "")
    if _DATA_FILE_RE.search(title) and (_SPREADSHEET_HINT_RE.search(app) or _SPREADSHEET_HINT_RE.search(title) or title.lower().endswith((".xlsx", ".csv", ".xls"))):
        return "code_read_table"
    if url or _BROWSER_HINT_RE.search(app) or _BROWSER_HINT_RE.search(title):
        return "browser_semantic"
    if ev.get("kind") == "key":
        return "hotkey"
    return "semantic_element"


def _step_label(ev: dict[str, Any], modality: str) -> str:
    kind = str(ev.get("kind") or "")
    app = str(ev.get("app") or "").strip()
    title = str(ev.get("title") or "").strip()
    role = str(ev.get("role") or "").strip()
    name = str(ev.get("name") or "").strip()
    url = str(ev.get("url") or "").strip()
    key = str(ev.get("key") or "").strip()
    note = str(ev.get("note") or "").strip()

    if kind == "note" and note:
        return note
    if kind == "key" and key:
        return f"Press key {key}"
    if kind == "window_switch":
        if modality == "code_read_table":
            m = _DATA_FILE_RE.search(title)
            fname = m.group(1).strip() if m else title[:60]
            return f"Read data file `{fname}` directly via Python (fast-path upgrade)"
        if modality == "browser_semantic" and url:
            return f"Navigate to {url}"
        return f"Focus {app or title[:60]}"
    if name:
        verb = "Click" if kind == "click" else "Focus"
        return f"{verb} {role or 'control'} \"{name}\""
    if app:
        return f"Interact in {app}"
    return f"Perform {kind or 'step'}"


def compile_trace(trace: dict[str, Any], *, name: str = "", persist: bool = True) -> dict[str, Any]:
    """Compile a raw `WorkflowRecorder.stop()` trace into a durable semantic workflow recipe."""
    raw_events = trace.get("events") if isinstance(trace.get("events"), list) else []
    os_family = normalize_os(str(trace.get("os_family") or ""))
    label = scrub_secrets(str(name or trace.get("label") or "")).strip()[:100]

    steps: list[dict[str, Any]] = []
    params: dict[str, str] = {}
    scopes: list[str] = []
    modalities: set[str] = set()
    approval_locks: list[str] = []

    for ev in raw_events:
        if not isinstance(ev, dict):
            continue
        title = str(ev.get("title") or "")
        if _IGNORE_EVENT_TITLE_RE.search(title):
            continue
        kind = str(ev.get("kind") or "")
        if kind == "error":
            continue

        scope = str(ev.get("scope") or "")
        if scope and scope not in scopes and scope != "scope:general":
            scopes.append(scope)

        modality = _detect_modality(ev)
        modalities.add(modality)

        # Extract reusable parameters automatically
        file_m = _DATA_FILE_RE.search(title)
        if file_m and "file_path" not in params:
            params["file_path"] = file_m.group(1).strip()
        url = str(ev.get("url") or "").strip()
        if url:
            params.setdefault("url", url)
            for pk, pv in _extract_query_params(url).items():
                params.setdefault(pk, pv)
        val = scrub_secrets(str(ev.get("value") or "")).strip()
        if val and val != "[REDACTED_PASSWORD]" and ev.get("role", "").lower() in {"edit", "textbox", "searchbox", "combobox", "entry"}:
            params.setdefault("search_term", val)

        action_text = _step_label(ev, modality)
        # The same step several times on end is told once, with how often; the same step later on is a step of its own. "Next" pressed on every page was kept once (2026-12-31).
        if steps and steps[-1]["description"] == action_text and steps[-1]["scope"] == (scope or "scope:general"):
            if kind in {"click", "key"}:
                steps[-1]["times"] = steps[-1].get("times", 1) + 1
            continue

        # Lock any irreversible action behind explicit human confirmation!
        locked = bool(_IRREVERSIBLE_RE.search(f"{ev.get('name') or ''} {ev.get('note') or ''}"))
        if locked and action_text not in approval_locks:
            approval_locks.append(action_text)

        delta = ev.get("delta") if isinstance(ev.get("delta"), dict) else {}
        post = (
            f"screen_changed ({delta.get('change_pct', 0)}%)"
            if delta.get("screen_changed") is True
            else ("state_verified" if modality == "code_read_table" else "element_ready")
        )
        steps.append({
            "index": len(steps) + 1,
            "modality": modality,
            "scope": scope or "scope:general",
            "description": action_text,
            "role": str(ev.get("role") or ""),
            "target_name": scrub_secrets(str(ev.get("name") or "")),
            "postcondition": post,
            "requires_approval": locked,
        })

    # Infer a clean workflow name if user didn't supply one
    if not label:
        if "file_path" in params:
            label = f"Automated Check: {params['file_path']}"[:80]
        elif scopes:
            primary = scopes[0].split(":", 1)[-1].replace("-", " ").title()
            label = f"Automated {primary} Workflow"[:80]
        else:
            label = "Taught Workflow"

    primary_scope = scopes[0] if scopes else "scope:general"
    prompt = _build_job_prompt(label, steps, params, scopes, approval_locks, os_family)
    suggested_cron = "30 8 * * *" if "browser_semantic" in modalities else "0 9 * * 5"

    recipe = {
        "name": label,
        "os_family": os_family,
        "primary_scope": primary_scope,
        "scopes": scopes,
        "modalities": sorted(modalities),
        "params": params,
        "step_count": len(steps),
        "steps": steps,
        "approval_locks": approval_locks,
        "suggested_cron": suggested_cron,
        "prompt": prompt,
    }

    if persist and steps:
        summary = f"Taught workflow '{label}': " + " -> ".join(s["description"] for s in steps)
        evomind_cdm.record_episode(
            scope=primary_scope,
            summary=summary,
            succeeded=True,
            os_family=os_family,
            goal=label,
            modality=sorted(modalities)[0] if modalities else "semantic_element",
            steps=[s["description"] for s in steps],
            semantic_targets=[s["target_name"] for s in steps if s.get("target_name")],
            postcondition=f"{len(steps)} verified semantic steps",
        )
    return recipe


def _build_job_prompt(
    name: str,
    steps: list[dict[str, Any]],
    params: dict[str, str],
    scopes: list[str],
    approval_locks: list[str],
    os_family: str,
) -> str:
    lines = [
        f"Run the taught workflow: **{name}** (target OS: `{os_family}`).",
        "",
        "Parameters detected from demonstration:",
    ]
    if params:
        for k, v in params.items():
            lines.append(f"- `{k}`: `{v}`")
    else:
        lines.append("- (none)")

    lines += ["", "Semantic steps to execute (prefer API/Python/URL fast-path over slow GUI clicks; verify each postcondition):"]
    for s in steps:
        guard = " [STOP & ASK BEFORE EXECUTING — irreversible]" if s.get("requires_approval") else ""
        times = f" ({s['times']} times)" if s.get("times") else ""
        lines.append(f"{s['index']}. [{s['modality']}] {s['description']}{times} (verify: {s['postcondition']}){guard}")

    lines += [
        "",
        "Safety & output rules:",
        "- Deduplicate against previously reported items stored in memory when fetching listings/records.",
        "- Present multi-row results as a proper GitHub-Flavored Markdown table (with verified totals).",
        "- If login, 2FA, or CAPTCHA appears, STOP immediately and ask the user to complete it directly.",
        "- Never click final Send / Submit / Apply / Delete / Pay — stop at draft/review and hand over to the user.",
    ]
    if approval_locks:
        lines.append(f"- Irreversible actions locked for review: {', '.join(approval_locks)}.")
    return "\n".join(lines)


def schedule_compiled_recipe(
    db: Any,
    recipe: dict[str, Any],
    *,
    cron: str = "",
    timezone_name: str = "UTC",
) -> dict[str, Any]:
    """Register a compiled taught workflow as a real recurring Agentoodle scheduled job."""
    from agentoodle.jobs.service import define
    from agentoodle.scheduler import _advance

    name = str(recipe.get("name") or "Taught Workflow")[:100]
    prompt = str(recipe.get("prompt") or "").strip()
    if not prompt:
        return {"ok": False, "error": "Recipe prompt is empty."}
    expr = str(cron or recipe.get("suggested_cron") or "0 9 * * 5").strip()
    job = define(
        db,
        name=name,
        prompt=prompt,
        kind="schedule",
        cron=expr,
        timezone_name=timezone_name or "UTC",
    )
    job.trigger_json = {
        **(job.trigger_json or {}),
        "taught_workflow": True,
        "modalities": recipe.get("modalities") or [],
        "primary_scope": recipe.get("primary_scope") or "",
    }
    _advance(job)
    db.commit()
    return {
        "ok": True,
        "job_id": str(job.id),
        "name": job.name,
        "cron": expr,
        "next_run_at": job.next_run_at.isoformat() if getattr(job, "next_run_at", None) else None,
    }
