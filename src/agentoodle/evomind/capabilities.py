"""EvoMind Attenuated Capability Tokens (Biscuit / Macaroon style, zero DB lookups).

Guarantees safe delegation at 1–10M logical agents:
- Root token grants bounded tools, scopes, budget, and expiry.
- `attenuate()` chains a signed caveat onto a parent token so a child agent can ONLY
  narrow (never widen) tools, scopes, budget, or TTL.
- `verify()` validates the full HMAC chain and caveats deterministically outside the LLM.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any

_FALLBACK_SECRET: bytes | None = None


def _default_secret() -> bytes:
    global _FALLBACK_SECRET
    env_key = os.environ.get("EVOMIND_TOKEN_SECRET") or os.environ.get("DESKTOP_HOST_TOKEN") or ""
    if env_key:
        return env_key.encode("utf-8")
    if _FALLBACK_SECRET is None:
        _FALLBACK_SECRET = secrets.token_bytes(32)
    return _FALLBACK_SECRET


def _sign(key: bytes, data: dict[str, Any]) -> str:
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hmac.new(key, raw, hashlib.sha256).hexdigest()


def _chain_key(prev_sig_hex: str) -> bytes:
    return bytes.fromhex(prev_sig_hex)


def encode_token(token: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(token, sort_keys=True, separators=(",", ":")).encode("utf-8")).decode("ascii")


def decode_token(encoded: str) -> dict[str, Any]:
    return json.loads(base64.urlsafe_b64decode(encoded.encode("ascii")).decode("utf-8"))


def issue_root_token(
    *,
    owner_id: str,
    agent_id: str,
    tools: list[str],
    scopes: list[str],
    max_budget_usd: float = 1.0,
    ttl_s: int = 3600,
    secret: bytes | None = None,
) -> str:
    now_ts = int(time.time())
    payload = {
        "owner_id": str(owner_id),
        "agent_id": str(agent_id),
        "tools": sorted(set(tools)),
        "scopes": sorted(set(scopes)),
        "max_budget_usd": max(0.0, float(max_budget_usd)),
        "issued_at": now_ts,
        "expires_at": now_ts + max(1, int(ttl_s)),
    }
    sig = _sign(secret or _default_secret(), payload)
    return encode_token({"root": payload, "caveats": [], "sig": sig})


def attenuate(
    parent_encoded: str,
    *,
    child_agent_id: str,
    tools: list[str] | None = None,
    scopes: list[str] | None = None,
    max_budget_usd: float | None = None,
    ttl_s: int | None = None,
) -> str:
    """Derive a strictly narrower child token WITHOUT needing the root signing secret!"""
    tok = decode_token(parent_encoded)
    now_ts = int(time.time())
    caveat: dict[str, Any] = {"agent_id": str(child_agent_id)}
    if tools is not None:
        caveat["tools"] = sorted(set(tools))
    if scopes is not None:
        caveat["scopes"] = sorted(set(scopes))
    if max_budget_usd is not None:
        caveat["max_budget_usd"] = max(0.0, float(max_budget_usd))
    if ttl_s is not None:
        caveat["expires_at"] = now_ts + max(1, int(ttl_s))
    new_sig = _sign(_chain_key(tok["sig"]), caveat)
    return encode_token({"root": tok["root"], "caveats": [*tok["caveats"], caveat], "sig": new_sig})


def verify(
    encoded: str,
    *,
    required_tool: str = "",
    required_scope: str = "",
    cost_usd: float = 0.0,
    secret: bytes | None = None,
) -> dict[str, Any]:
    """Deterministically verify HMAC chain + effective attenuated rights in <1ms."""
    try:
        tok = decode_token(encoded)
        root = tok["root"]
        caveats = tok.get("caveats") or []
        expected = _sign(secret or _default_secret(), root)
        for cav in caveats:
            expected = _sign(_chain_key(expected), cav)
        if not hmac.compare_digest(expected, str(tok.get("sig") or "")):
            return {"ok": False, "reason": "invalid_signature"}
    except Exception:
        return {"ok": False, "reason": "malformed_token"}

    eff_tools = set(root.get("tools") or [])
    eff_scopes = set(root.get("scopes") or [])
    eff_budget = float(root.get("max_budget_usd") or 0.0)
    eff_exp = int(root.get("expires_at") or 0)
    eff_agent = str(root.get("agent_id") or "")

    for cav in caveats:
        eff_agent = str(cav.get("agent_id") or eff_agent)
        if "tools" in cav:
            eff_tools &= set(cav["tools"])
        if "scopes" in cav:
            eff_scopes &= set(cav["scopes"])
        if "max_budget_usd" in cav:
            eff_budget = min(eff_budget, float(cav["max_budget_usd"]))
        if "expires_at" in cav:
            eff_exp = min(eff_exp, int(cav["expires_at"]))

    if time.time() > eff_exp:
        return {"ok": False, "reason": "token_expired"}
    if required_tool and "*" not in eff_tools and required_tool not in eff_tools:
        return {"ok": False, "reason": f"tool_denied:{required_tool}"}
    if required_scope and "*" not in eff_scopes and required_scope not in eff_scopes:
        return {"ok": False, "reason": f"scope_denied:{required_scope}"}
    if cost_usd > eff_budget:
        return {"ok": False, "reason": f"budget_exceeded:{cost_usd}>{eff_budget}"}

    return {
        "ok": True,
        "owner_id": root.get("owner_id"),
        "agent_id": eff_agent,
        "effective_tools": sorted(eff_tools),
        "effective_scopes": sorted(eff_scopes),
        "effective_budget_usd": eff_budget,
        "expires_at": eff_exp,
    }
