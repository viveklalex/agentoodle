"""EvoMind Layer 4 — Unified Context Assembly Engine.

Fuses Identity + Org/Owner + WEM World Assertions + CDM Decision Patches + Procedural Experience
using one shared embedding pass (`local-embeddings` when available) under a strict token/char budget.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from sqlalchemy.orm import Session

from agentoodle.evomind import cdm, rules, wem
from agentoodle.evomind.contracts import ContextBundle, IdentityContext
from agentoodle.evomind.storage import embed_text, ensure_schema

logger = logging.getLogger(__name__)


def assemble_context(
    db: Session,
    *,
    query: str,
    identity: IdentityContext | None = None,
    scope_key: str = "",
    os_family: str = "",
    context_tags: set[str] | None = None,
    cell_id: str = "default",
    char_budget: int = 1600,
    max_assertions: int = 5,
    max_patches: int = 4,
    max_experience: int = 3,
    use_embeddings: bool = True,
) -> ContextBundle:
    """Compile governed, deduplicated, conflict-resolved context across WEM, CDM, and Procedural memory."""
    t0 = time.perf_counter()
    allowed_scopes = list(identity.allowed_scopes) if identity else ["agent_private", "owner_private", "project", "collective", "public_world"]
    q_vec = embed_text(query) if (use_embeddings and query) else None

    assertions = wem.current_assertions(
        db,
        query=query,
        cell_id=cell_id,
        allowed_scopes=allowed_scopes,
        limit=max_assertions,
        embedding=q_vec if use_embeddings else [],
    ) if max_assertions > 0 else []
    patches = cdm.find_applicable_patches(
        db,
        situation=query,
        scope_key=scope_key,
        os_family=os_family,
        context_tags=context_tags,
        allowed_scopes=allowed_scopes,
        cell_id=cell_id,
        limit=max_patches,
        embedding=q_vec,
    )

    # Include top non-duplicate CDM patches/interventions directly (EvoMind-only, no legacy ledger).
    exp_items: list[str] = []
    for p in patches[:max_experience]:
        detail = str(p.get("intervention") or "").strip()
        if not detail:
            continue
        tag = "AVOID" if int(p.get("fail_count") or 0) > int(p.get("success_count") or 0) else "PATCH"
        exp_items.append(f"[{tag} · {p.get('os_family', 'any')}] {detail[:180]}")

    # Evaluate active Conditional If-Then Rules relevant to the current context
    rule_hits: list[dict[str, Any]] = []
    try:
        r_res = rules.evaluate_rules(
            db,
            {"query": query, "scope_key": scope_key, "os_family": os_family},
            environment="any",
            cell_id=cell_id,
        )
        rule_hits = [m for m in (r_res.get("matched") or []) if m.get("branch") == "then"][:3]
    except Exception:
        rule_hits = []

    taint_warnings = []
    if any(a.get("taint") == "external" for a in assertions):
        taint_warnings.append("Some world assertions come from external untrusted sources — verify before acting.")

    bundle = ContextBundle(
        identity=identity,
        world_assertions=assertions,
        decision_patches=patches,
        active_rules=rule_hits,
        experience_items=exp_items,
        taint_warnings=taint_warnings,
        char_budget=char_budget,
        assembly_ms=round((time.perf_counter() - t0) * 1000.0, 2),
    )
    block = bundle.to_prompt_block()
    bundle.chars_used = len(block)
    return bundle


def assemble_safe(*, query: str, scope_key: str = "", os_family: str = "", cell_id: str = "default") -> str:
    """What the platform has seen to work, or was told by the owner, for a job or a program like this. Only what was more often right than wrong: single failures and mere
    lists of tools stood before every job as if they were advice (2026-12-31). What is remembered stands in `core/memory.py`, seen by whom it may be seen."""
    try:
        from agentoodle.db import PlatformSession

        ensure_schema()
        with PlatformSession() as db:
            bundle = assemble_context(db, query=query, scope_key=scope_key, os_family=os_family, cell_id=cell_id, char_budget=0, max_assertions=0, max_patches=50, max_experience=0)
    except Exception:  # noqa: BLE001 - the work goes on without it
        logger.exception("the rules and corrections could not be read")
        return ""
    proven = [p for p in bundle.decision_patches if p["status"] == "validated" or p["scope_key"] == "scope:owner_correction" or int(p["success_count"] or 0) > int(p["fail_count"] or 0)]
    lines = [f"- {p['intervention']} (when: {p['situation']})" for p in proven]
    lines += [f"- {(r.get('action') or {}).get('guidance') or (r.get('action') or {}).get('action')}" for r in bundle.active_rules]
    return "WHAT WAS SEEN TO WORK, OR SAID BY THE PERSON, IN WORK LIKE THIS:\n" + "\n".join(lines) if lines else ""
