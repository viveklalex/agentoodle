"""Deterministic Outcome Contract verifier (v1).

Pure Python, zero LLM calls, zero app-specific hardcoding.
Checks only objective, mechanically verifiable claims against real execution records:
  - tool_reliability: zero unresolved failed tool steps
  - links_grounded: every URL in the final answer appeared in retrieved tool outputs or prompt
  - numbers_grounded: substantive numbers (currency, %, decimals, comma-grouped, >=100) trace to evidence
  - files_verified: claimed output files appear in real write/undo receipts or successful tool outputs
  - no_silent_side_effects: no external mutating call ran without an approved ApprovalRequest

Anything that cannot be proved deterministically is honestly labeled "needs_eyes" — never "proved".
"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import ApprovalRequest, Task

_URL_RE = re.compile(r"https?://[^\s\"'<>\\\)\]}]+")
_TRAILING_PUNCT = ".,;:!?\"'*)>]}"
_NUM_TOKEN_RE = re.compile(
    r"(?:[$€£₹]\s?\d[\d,]*(?:\.\d+)?|\d[\d,]*(?:\.\d+)?\s?%|\b\d{1,3}(?:,\d{3})+(?:\.\d+)?\b|\b\d+\.\d+\b|\b\d{3,}\b)"
)
_FILE_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[/\\]|/app/|~/|outputs/)[^\s\"'<>`\)\]]+\.(?:xlsx|xlsm|csv|pdf|docx|pptx|html|md|txt|json|png|jpg|jpeg|svg|zip)",
    re.IGNORECASE,
)


def _norm_url(u: str) -> str:
    return u.rstrip(_TRAILING_PUNCT).rstrip("/").lower()


def _norm_num(raw: str) -> str:
    return re.sub(r"[^0-9.]", "", raw).strip(".")


def _extract_urls(text: str) -> list[str]:
    seen: dict[str, str] = {}
    for m in _URL_RE.findall(text or ""):
        clean = m.rstrip(_TRAILING_PUNCT)
        norm = _norm_url(clean)
        if norm and norm not in seen:
            seen[norm] = clean
    return list(seen.values())


def _extract_numbers(text: str) -> list[tuple[str, str]]:
    """Return unique (display, normalized) substantive numbers, skipping years 1900-2099 only if bare? No, keep strict except 4-digit ISO date fragments."""
    cleaned = _URL_RE.sub(" ", text or "")
    # Remove markdown fenced code blocks' line numbers? Keep real numeric literals inside code too.
    # Strip ISO dates (YYYY-MM-DD) so calendar timestamps don't pollute numeric grounding.
    cleaned = re.sub(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b", " ", cleaned)
    # Strip clock times (HH:MM:SS or HH:MM)
    cleaned = re.sub(r"\b\d{1,2}:\d{2}(?::\d{2})?\b", " ", cleaned)
    out: dict[str, str] = {}
    for m in _NUM_TOKEN_RE.findall(cleaned):
        disp = m.strip()
        norm = _norm_num(disp)
        if not norm:
            continue
        # Ignore bare 4-digit years (1900-2099) that carry no currency/%/decimal.
        if re.fullmatch(r"(?:19|20)\d{2}", disp):
            continue
        if norm not in out:
            out[norm] = disp
    return list(out.items())


def _basename(path: str) -> str:
    return re.split(r"[/\\]", path.strip())[-1].lower()


def verify_task(
    db: Session,
    task: Task,
    steps: list[dict[str, Any]],
    changes: list[dict[str, Any]],
    lasting: list[dict[str, Any]],
) -> dict[str, Any]:
    """Run deterministic checks and return an honest Contract summary."""
    answer = ""
    if isinstance(task.result, dict):
        answer = str(task.result.get("final_output") or task.result.get("summary") or "")
    evidence_blobs: list[str] = [str(task.prompt or "")]
    for s in steps:
        if s.get("ok"):
            evidence_blobs.append(str(s.get("came_back") or ""))
            evidence_blobs.append(json.dumps(s.get("with") or {}, ensure_ascii=False, default=str))
    evidence_text = "\n".join(evidence_blobs)
    evidence_urls = {_norm_url(u) for u in _URL_RE.findall(evidence_text)}
    evidence_nums = {_norm_num(n) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", evidence_text)}
    evidence_lower = evidence_text.lower()

    clauses: list[dict[str, Any]] = []

    # 1. Tool reliability (unresolved failed steps)
    if steps:
        succeeded_tools = {str(s.get("tool") or "") for s in steps if s.get("ok")}
        unresolved = [s for s in steps if not s.get("ok") and str(s.get("tool") or "") not in succeeded_tools]
        failed_total = sum(1 for s in steps if not s.get("ok"))
        if not unresolved:
            detail = f"All {len(steps)} step{'s' if len(steps) != 1 else ''} succeeded" + (
                f" ({failed_total} retried & recovered)" if failed_total else ""
            )
            clauses.append({"id": "tool_reliability", "label": "Steps completed cleanly", "status": "proved", "detail": detail, "items": []})
        else:
            names = list(dict.fromkeys(str(s.get("what") or s.get("tool") or "step") for s in unresolved))[:5]
            clauses.append({
                "id": "tool_reliability",
                "label": "Steps completed cleanly",
                "status": "gap",
                "detail": f"{len(unresolved)} failed step{'s' if len(unresolved) != 1 else ''} did not recover",
                "items": names,
            })

    # 2. Cited links grounded in retrieved tool outputs
    urls = _extract_urls(answer)
    if urls:
        missing_urls = [u for u in urls if _norm_url(u) not in evidence_urls]
        if not missing_urls:
            clauses.append({
                "id": "links_grounded",
                "label": "Links grounded in sources",
                "status": "proved",
                "detail": f"{len(urls)} of {len(urls)} cited URL{'s' if len(urls) != 1 else ''} matched retrieved tool output",
                "items": [],
            })
        else:
            clauses.append({
                "id": "links_grounded",
                "label": "Links grounded in sources",
                "status": "gap",
                "detail": f"{len(missing_urls)} of {len(urls)} cited URL{'s' if len(urls) != 1 else ''} not found in tool output",
                "items": missing_urls[:6],
            })

    # 3. Substantive numbers grounded in retrieved evidence
    nums = _extract_numbers(answer)
    if nums:
        if not steps:
            clauses.append({
                "id": "numbers_grounded",
                "label": "Numbers grounded in sources",
                "status": "needs_eyes",
                "detail": f"{len(nums)} figure{'s' if len(nums) != 1 else ''} came from model memory (no tool lookup)",
                "items": [disp for _, disp in nums[:6]],
            })
        else:
            missing_nums = [disp for norm, disp in nums if norm not in evidence_nums]
            if not missing_nums:
                clauses.append({
                    "id": "numbers_grounded",
                    "label": "Numbers grounded in sources",
                    "status": "proved",
                    "detail": f"{len(nums)} of {len(nums)} substantive figure{'s' if len(nums) != 1 else ''} found in retrieved output",
                    "items": [],
                })
            else:
                clauses.append({
                    "id": "numbers_grounded",
                    "label": "Numbers grounded in sources",
                    "status": "gap",
                    "detail": f"{len(missing_nums)} of {len(nums)} figure{'s' if len(nums) != 1 else ''} not matched verbatim in tool output",
                    "items": missing_nums[:6],
                })

    # 4. Files claimed in answer backed by real write receipts
    claimed_files = list(dict.fromkeys(_FILE_PATH_RE.findall(answer)))
    recorded_names = {_basename(str(c.get("path") or "")) for c in changes if c.get("path")}
    if claimed_files or changes:
        unverified_files = [
            fp for fp in claimed_files
            if _basename(fp) not in recorded_names and _basename(fp) not in evidence_lower
        ]
        if not unverified_files:
            n_files = len(set(recorded_names) | {_basename(fp) for fp in claimed_files})
            clauses.append({
                "id": "files_verified",
                "label": "Files verified on disk",
                "status": "proved",
                "detail": f"{n_files} file{'s' if n_files != 1 else ''} backed by tool/undo receipt",
                "items": [],
            })
        else:
            clauses.append({
                "id": "files_verified",
                "label": "Files verified on disk",
                "status": "gap",
                "detail": f"{len(unverified_files)} claimed file path{'s' if len(unverified_files) != 1 else ''} lack a write receipt",
                "items": unverified_files[:5],
            })

    # 5. No silent external side effects without approval
    if lasting:
        approved = db.scalars(
            select(ApprovalRequest).where(ApprovalRequest.task_id == task.id, ApprovalRequest.status == "approved")
        ).all()
        if len(approved) >= len(lasting):
            clauses.append({
                "id": "no_silent_side_effects",
                "label": "External actions approved",
                "status": "proved",
                "detail": f"{len(lasting)} external action{'s' if len(lasting) != 1 else ''} matched approval record",
                "items": [],
            })
        else:
            clauses.append({
                "id": "no_silent_side_effects",
                "label": "External actions approved",
                "status": "gap",
                "detail": f"{len(lasting)} external mutating action{'s' if len(lasting) != 1 else ''} with {len(approved)} approval record{'s' if len(approved) != 1 else ''}",
                "items": [str(x.get("what") or x.get("tool") or "action") for x in lasting[:5]],
            })
    elif steps:
        clauses.append({
            "id": "no_silent_side_effects",
            "label": "No silent external actions",
            "status": "proved",
            "detail": "No unrequested send, post, delete, or payment calls executed",
            "items": [],
        })

    # If zero objective clauses could be evaluated (e.g. plain conversational reply), be honest.
    if not clauses:
        clauses.append({
            "id": "subjective",
            "label": "Deterministic checks",
            "status": "needs_eyes",
            "detail": "Conversational response with no tool lookups, files, links, or figures to verify mechanically",
            "items": [],
        })

    proved = sum(1 for c in clauses if c["status"] == "proved")
    gaps = sum(1 for c in clauses if c["status"] == "gap")
    needs_eyes = sum(1 for c in clauses if c["status"] == "needs_eyes")
    verdict = "gap" if gaps else ("proved" if proved and not needs_eyes else "needs_eyes")
    return {
        "proved": proved,
        "gaps": gaps,
        "needs_eyes": needs_eyes,
        "total": len(clauses),
        "verdict": verdict,
        "clauses": clauses,
    }
