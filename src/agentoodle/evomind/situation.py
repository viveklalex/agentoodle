"""EvoMind Deterministic Live Situation Frame (PAST | NOW | NEXT).

Owned 100% by Python code, NEVER by the LLM's own chat transcript.
Rebuilt fresh before every multi-step turn under a strict character/token budget so even small
LLMs stay grounded in verified receipts, current world state, contradictions, active rules,
loop warnings, and irreversible-action gates.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.evomind import cdm, flywheel, rules
from agentoodle.evomind.storage import EvoContradiction
from agentoodle.evomind.utils import normalize_os, scrub_secrets

DEFAULT_MAX_CHARS = 1400


def _receipt_line(entry: dict[str, Any]) -> tuple[str, str, bool]:
    name = scrub_secrets(str(entry.get("name") or entry.get("tool") or "tool"))[:48]
    ok = entry.get("ok") is not False and not entry.get("error")
    err = scrub_secrets(str(entry.get("error") or ""))[:90]
    err_cls = ""
    if not ok and err:
        hit = flywheel.classify_error_pattern(err)
        err_cls = hit[0] if hit else ""
    if ok:
        line = f"  ✓ {name}"
        detail = scrub_secrets(str(entry.get("summary") or entry.get("result_preview") or ""))[:70]
        if detail:
            line += f" -> {detail}"
    else:
        tag = f"error_class={err_cls}" if err_cls else (err[:70] or "failed")
        line = f"  ✗ {name} -> FAILED ({tag})"
    return line, name, ok


def build_situation_frame(
    *,
    goal: str,
    step: int,
    receipts: list[dict[str, Any]] | None = None,
    os_family: str = "",
    scope_key: str = "",
    active_window: str = "",
    available_tools: list[str] | None = None,
    db: Session | None = None,
    cell_id: str = "default",
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """Compile a deterministic, secret-scrubbed `PAST | NOW | NEXT` frame within `max_chars`."""
    clean_goal = scrub_secrets(str(goal or "")).replace("\n", " ").strip()[:180]
    os_norm = normalize_os(os_family)
    rec_list = [r for r in (receipts or []) if isinstance(r, dict)]

    # ---- PAST (verified tool receipts, NOT prose) -------------------------
    past_lines: list[str] = []
    fail_counts: Counter[str] = Counter()
    for entry in rec_list:
        _, tname, ok = _receipt_line(entry)
        if not ok:
            fail_counts[tname] += 1
    for entry in rec_list[-6:]:
        line, _, _ = _receipt_line(entry)
        past_lines.append(line)

    loop_warnings = [
        f"  ! WARN: `{tname}` failed {cnt}x — DO NOT repeat identical arguments; change strategy or inspect state."
        for tname, cnt in fail_counts.most_common(2)
        if cnt >= 2
    ]

    # ---- NOW (live state snapshot from EvoMind) ---------------------------
    open_contradictions = 0
    active_rule_lines: list[str] = []
    patch_lines: list[str] = []
    if db is not None:
        try:
            open_contradictions = int(
                db.scalar(
                    select(func.count())
                    .select_from(EvoContradiction)
                    .where(EvoContradiction.cell_id == cell_id, EvoContradiction.status == "unresolved")
                )
                or 0
            )
        except Exception:
            open_contradictions = 0
        try:
            # Find the most recent error_class to activate deterministic If-Then guidance
            last_err_cls = ""
            for entry in reversed(rec_list):
                if entry.get("ok") is False or entry.get("error"):
                    hit = flywheel.classify_error_pattern(str(entry.get("error") or ""))
                    if hit:
                        last_err_cls = hit[0]
                    break
            r_eval = rules.evaluate_rules(
                db,
                {
                    "goal": clean_goal,
                    "scope_key": scope_key,
                    "os_family": os_norm,
                    "error_class": last_err_cls,
                    "retries_left": 1,
                },
                environment="any",
                cell_id=cell_id,
            )
            for m in (r_eval.get("matched") or []):
                if m.get("branch") == "then":
                    act = m.get("action") or {}
                    guidance = scrub_secrets(str(act.get("guidance") or act.get("action") or ""))[:120]
                    if guidance:
                        active_rule_lines.append(f"  - [RULE {m['name']} v{m.get('version', 1)}] {guidance}")
                    if len(active_rule_lines) >= 2:
                        break
        except Exception:
            active_rule_lines = []
        try:
            patches = cdm.find_applicable_patches(
                db,
                situation=clean_goal,
                scope_key=scope_key,
                os_family=os_norm,
                cell_id=cell_id,
                limit=2,
            )
            for p in patches:
                patch_lines.append(
                    f"  - [PATCH {str(p.get('status', 'shadow')).upper()} {int(round(float(p.get('reliability', 0.5)) * 100))}%] "
                    f"{scrub_secrets(str(p.get('intervention') or ''))[:120]}"
                )
        except Exception:
            patch_lines = []

    # ---- NEXT (irreversible-action guard reminders) -----------------------
    guarded_tools: list[str] = []
    if available_tools:
        try:
            from agentoodle.core import recovery

            for tname in available_tools:
                if recovery.is_irreversible(tname):
                    guarded_tools.append(str(tname)[:40])
                if len(guarded_tools) >= 4:
                    break
        except Exception:
            guarded_tools = []

    header = f"[LIVE SITUATION FRAME — step {max(1, int(step))}]"
    goal_cap = min(180, max(32, max_chars // 5))
    goal_line = f"GOAL: {clean_goal[:goal_cap]}"
    now_bits = [f"os={os_norm}", f"receipts={len(rec_list)}", f"open_contradictions={open_contradictions}"]
    if active_window:
        now_bits.append(f"window={scrub_secrets(active_window)[:60]}")
    if scope_key:
        now_bits.append(f"scope={scrub_secrets(scope_key)[:48]}")
    now_line = "NOW: " + " | ".join(now_bits)

    next_lines: list[str] = [*patch_lines, *active_rule_lines]
    if guarded_tools:
        next_lines.append(f"  ! IRREVERSIBLE (confirm before calling): {', '.join(guarded_tools)}")
    next_block = ("NEXT (guidance & guards):\n" + "\n".join(next_lines)) if next_lines else ""
    loop_block = ("LOOP GUARD:\n" + "\n".join(loop_warnings)) if loop_warnings else ""

    # Budget-aware assembly: ALWAYS keep header, GOAL, NOW, LOOP GUARD, and NEXT intact;
    # trim PAST receipts from oldest first so small-LLM budgets never lose NOW/NEXT.
    fixed_parts = [p for p in (header, goal_line, now_line, loop_block, next_block) if p]
    fixed_len = sum(len(p) for p in fixed_parts) + max(0, len(fixed_parts) - 1)
    past_budget = max(0, max_chars - fixed_len - 50)
    kept_past: list[str] = []
    if past_lines and past_budget > 10:
        per_line = max(24, min(110, past_budget // max(1, min(len(past_lines), 3))))
        used = 0
        for ln in reversed(past_lines):
            clipped = ln[:per_line]
            if kept_past and used + len(clipped) + 1 > past_budget:
                break
            if not kept_past and len(clipped) > past_budget:
                clipped = clipped[: max(12, past_budget)]
            kept_past.append(clipped)
            used += len(clipped) + 1
        kept_past.reverse()
    past_block = ("PAST (verified receipts — trust these, not prose):\n" + "\n".join(kept_past)) if kept_past else ("PAST: none" if past_lines else "")

    sections = [p for p in (header, goal_line, past_block, loop_block, now_line, next_block) if p]
    frame = "\n".join(sections)
    if len(frame) > max_chars:
        frame = frame[: max(80, max_chars - 3)].rstrip() + "..."
    return frame


def build_frame_safe(
    *,
    goal: str,
    step: int,
    receipts: list[dict[str, Any]] | None = None,
    os_family: str = "",
    scope_key: str = "",
    active_window: str = "",
    available_tools: list[str] | None = None,
    cell_id: str = "default",
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """Non-fatal live helper for `core/loop.py` — falls back cleanly to DB-free receipt frame if DB is unavailable."""
    try:
        from agentoodle.db import SessionLocal
        from agentoodle.evomind.storage import ensure_schema

        ensure_schema()
        with SessionLocal() as db:
            return build_situation_frame(
                goal=goal,
                step=step,
                receipts=receipts,
                os_family=os_family,
                scope_key=scope_key,
                active_window=active_window,
                available_tools=available_tools,
                db=db,
                cell_id=cell_id,
                max_chars=max_chars,
            )
    except Exception:
        try:
            return build_situation_frame(
                goal=goal,
                step=step,
                receipts=receipts,
                os_family=os_family,
                scope_key=scope_key,
                active_window=active_window,
                available_tools=available_tools,
                db=None,
                cell_id=cell_id,
                max_chars=max_chars,
            )
        except Exception:
            return ""
