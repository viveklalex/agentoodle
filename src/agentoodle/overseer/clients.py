"""How the Brain reaches the Guardian and Gateway. In compose they are separate services (HTTP + internal token);
without OVERSEER_GUARDIAN_URL / OVERSEER_GATEWAY_URL (dev) the same functions run in-process.
The Brain never imports policy-writing code paths — it can only *propose* and *ask to execute a verdict id*."""
from __future__ import annotations

import uuid
from typing import Any

import httpx

from agentoodle.db import PlatformSession
from agentoodle.overseer.settings import get_overseer_settings, ingest_token


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {ingest_token()}"}


def propose(*, action: str, target: str = "", params: dict[str, Any] | None = None, reason: str = "",
            decision_id: str | None = None, devils_advocate: str | None = None, correlation_id: str | None = None,
            proposer: str = "overseer") -> dict[str, Any]:
    url = get_overseer_settings().guardian_url
    body = {"proposer": proposer, "action": action, "target": target, "params": params or {}, "reason": reason,
            "decision_id": decision_id, "devils_advocate": devils_advocate, "correlation_id": correlation_id}
    if url:
        try:
            r = httpx.post(f"{url.rstrip('/')}/propose", json=body, headers=_headers(), timeout=15)
            r.raise_for_status()
            return r.json()
        except Exception as exc:  # noqa: BLE001 - Guardian down ⇒ nothing happens (fail closed)
            return {"verdict": "DENY", "reasons": [f"Guardian unreachable: {exc}"], "proposal_id": None, "verdict_id": None}
    from agentoodle.overseer import guardian
    with PlatformSession() as db:
        p, v = guardian.propose(db, proposer=proposer, action=action, target=target, params=params or {}, reason=reason,
                                decision_id=uuid.UUID(decision_id) if decision_id else None, devils_advocate=devils_advocate,
                                correlation_id=correlation_id)
        return {"proposal_id": str(p.id), "verdict": v.verdict, "verdict_id": str(v.id), "reasons": v.reasons,
                "class": v.permission_class, "risk": v.risk}


def execute(verdict_id: str) -> dict[str, Any]:
    url = get_overseer_settings().gateway_url
    if url:
        try:
            r = httpx.post(f"{url.rstrip('/')}/execute", json={"verdict_id": verdict_id}, headers=_headers(), timeout=120)
            if r.status_code == 409:
                return {"status": "refused", "error": r.json().get("detail")}
            r.raise_for_status()
            return r.json()
        except Exception as exc:  # noqa: BLE001
            return {"status": "failed", "error": f"Gateway unreachable: {exc}"}
    from agentoodle.overseer import gateway
    with PlatformSession() as db:
        try:
            return gateway.execute(db, uuid.UUID(verdict_id))
        except gateway.GatewayRefused as exc:
            return {"status": "refused", "error": str(exc)}


def propose_and_execute(**kw: Any) -> dict[str, Any]:
    """ALLOW ⇒ execute now. APPROVAL ⇒ waits for the owner (the approval endpoint executes it). DENY ⇒ nothing."""
    res = propose(**kw)
    if res.get("verdict") == "ALLOW" and res.get("verdict_id"):
        res["execution"] = execute(res["verdict_id"])
    return res
