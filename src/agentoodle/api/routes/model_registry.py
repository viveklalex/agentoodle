"""Model registry API: add any provider and any model, choose which model does which job, test them, see which
local model servers are still needed."""
from __future__ import annotations

import re
import time
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.llm import registry
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit

router = APIRouter(prefix="/api/v1/settings/registry", tags=["model registry"], dependencies=[Depends(require_api_key)])


class ProviderIn(BaseModel):
    id: str
    adapter: str = "openai"
    base_url: str
    api_key_env: str = ""
    requests_per_minute: int = Field(0, ge=0, le=100000)
    max_parallel: int = Field(0, ge=0, le=1000)
    label: str = ""


class ModelIn(BaseModel):
    provider: str
    name: str
    kinds: list[str] = ["chat"]
    ctx: int = Field(0, ge=0, le=10_000_000)
    extra: dict[str, Any] = {}
    price_in: float = Field(0, ge=0)            # for a million tokens read, and for a million written; 0: free, or not known
    price_out: float = Field(0, ge=0)


class RoleIn(BaseModel):
    provider: str | None = None
    model: str | None = None


class TestIn(BaseModel):
    provider: str
    model: str
    kind: str = "chat"


def _red_png() -> str:
    """A small plain red picture, so the vision test really checks that the model sees."""
    import base64
    import struct
    import zlib
    size = 64
    chunk = lambda tag, data: struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))  # noqa: E731
    rows = (b"\x00" + b"\xff\x00\x00" * size) * size
    return base64.b64encode(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
                            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")).decode()


def _key_state(p: dict[str, Any]) -> str:
    import os
    env = p.get("api_key_env") or ""
    return "not needed" if not env else ("set" if os.environ.get(env) else "missing")


async def _reachable(p: dict[str, Any]) -> bool:
    try:
        async with httpx.AsyncClient(timeout=3) as c:
            if p["adapter"] == "ollama":
                return (await c.get(p["base_url"].rstrip("/") + "/api/tags")).status_code == 200
            if p["id"] == "llamacpp":
                return (await c.get(p["base_url"].rstrip("/") + "/status")).status_code == 200
            return True                     # remote providers: checked by Test, not on every page load
    except httpx.HTTPError:
        return False


@router.get("")
async def get_registry():
    data = registry.load(fresh=True)
    used = registry.usage(data)
    out = []
    for p in registry.providers(data):
        local = bool(p.get("local"))
        up = await _reachable(p) if local else None
        roles = used.get(p["id"], [])
        out.append({**p, "key": _key_state(p), "running": up, "used_by": roles,
                    "note": (f"Used by: {', '.join(roles)}" if roles else
                             ("Not used by any role: you can stop it to free memory." if local else "Not used by any role."))})
    effective = {role: registry._role_choice(data, role) for role in registry.ROLES}
    return {"effective": effective, "local_defaults": registry.local_default_allowed(), "providers": out, "models": data.get("models") or [], "roles": data.get("roles") or {},
            "role_info": registry.ROLES, "kinds": list(registry.KINDS), "adapters": list(registry.ADAPTERS)}


@router.put("/providers")
def put_provider(body: ProviderIn, db: Session = Depends(get_db)):
    pid = body.id.strip().lower()
    if not re.match(r"^[a-z0-9][a-z0-9_-]{0,39}$", pid):
        raise HTTPException(400, "Provider name: lowercase letters, digits, - or _ (up to 40).")
    if body.adapter not in registry.ADAPTERS:
        raise HTTPException(400, f"Adapter must be one of {', '.join(registry.ADAPTERS)}.")
    if not re.match(r"^https?://", body.base_url.strip()):
        raise HTTPException(400, "Base URL must start with http:// or https://")
    if not registry.env_name_ok(body.api_key_env.strip()):
        raise HTTPException(400, "API key variable: a variable name from .env (platform secrets are not allowed).")
    data = registry.load(fresh=True)
    rest = [p for p in data.get("providers") or [] if p.get("id") != pid]
    builtin = pid in {b["id"] for b in registry.builtin_providers()}
    entry = ({"id": pid, "requests_per_minute": body.requests_per_minute, "max_parallel": body.max_parallel} if builtin else
             {"id": pid, "adapter": body.adapter, "base_url": body.base_url.strip(), "api_key_env": body.api_key_env.strip(),
              "requests_per_minute": body.requests_per_minute, "max_parallel": body.max_parallel,
              "label": body.label.strip()[:80] or pid, "local": bool(re.match(r"^https?://(localhost|127\.|host\.docker\.internal)", body.base_url))})
    saved = registry.save(db, {**data, "providers": [*rest, entry]})
    record_audit(db, "settings.registry.provider", "platform_setting", pid, entry, actor_type="user")
    db.commit()
    return {"ok": True, "providers": len(saved["providers"])}


@router.delete("/providers/{pid}")
def delete_provider(pid: str, db: Session = Depends(get_db)):
    data = registry.load(fresh=True)
    if pid in {b["id"] for b in registry.builtin_providers()}:
        raise HTTPException(400, "Built-in providers cannot be removed (they are simply unused when no role picks them).")
    if any((r or {}).get("provider") == pid for r in (data.get("roles") or {}).values()):
        raise HTTPException(400, "A role still uses this provider: choose another model for that role first.")
    registry.save(db, {**data, "providers": [p for p in data.get("providers") or [] if p.get("id") != pid],
                       "models": [m for m in data.get("models") or [] if m.get("provider") != pid]})
    record_audit(db, "settings.registry.provider_removed", "platform_setting", pid, {}, actor_type="user")
    db.commit()
    return {"ok": True}


@router.get("/providers/{pid}/models")
async def provider_models(pid: str):
    """The models a provider offers (asked from the provider itself, nothing hard-coded)."""
    p = registry.provider(pid)
    if not p:
        raise HTTPException(404, "No such provider.")
    target = registry.Target(provider=pid, adapter=p["adapter"], base_url=p["base_url"], model="", api_key_env=p.get("api_key_env") or "")
    if target.api_key_env and not target.api_key:
        raise HTTPException(400, f"{target.api_key_env} is not set in .env.")
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            if p["adapter"] == "ollama":
                r = await c.get(p["base_url"].rstrip("/") + "/api/tags")
                r.raise_for_status()
                return {"models": sorted(m.get("name") for m in r.json().get("models") or [])}
            url = target.url("models")
            r = await c.get(url, headers=target.headers())
            if r.status_code in (404, 405) and "/ai/v1/models" in url:
                alt = url.replace("/ai/v1/models", "/ai/models/search?per_page=100")
                r = await c.get(alt, headers=target.headers())
                r.raise_for_status()
                return {"models": sorted(str(m.get("name")) for m in r.json().get("result") or [] if m.get("name"))}
            r.raise_for_status()
            return {"models": sorted(str(m.get("id")) for m in r.json().get("data") or [])}
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Could not list models from {pid}: {exc}") from exc


@router.put("/models")
def put_model(body: ModelIn, db: Session = Depends(get_db)):
    if not registry.provider(body.provider):
        raise HTTPException(400, "Add the provider first.")
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "Model id is required.")
    kinds = [k for k in body.kinds if k in registry.KINDS] or ["chat"]
    data = registry.load(fresh=True)
    rest = [m for m in data.get("models") or [] if not (m.get("provider") == body.provider and m.get("name") == name)]
    entry = {"provider": body.provider, "name": name, "kinds": kinds, "ctx": body.ctx, "extra": body.extra, **({"price_in": body.price_in, "price_out": body.price_out} if body.price_in or body.price_out else {})}
    registry.save(db, {**data, "models": [*rest, entry]})
    record_audit(db, "settings.registry.model", "platform_setting", f"{body.provider}/{name}", entry, actor_type="user")
    db.commit()
    return {"ok": True}


@router.delete("/models")
def delete_model(provider: str, name: str, db: Session = Depends(get_db)):
    data = registry.load(fresh=True)
    if any((r or {}).get("provider") == provider and (r or {}).get("model") == name for r in (data.get("roles") or {}).values()):
        raise HTTPException(400, "A role still uses this model: choose another model for that role first.")
    registry.save(db, {**data, "models": [m for m in data.get("models") or [] if not (m.get("provider") == provider and m.get("name") == name)]})
    record_audit(db, "settings.registry.model_removed", "platform_setting", f"{provider}/{name}", {}, actor_type="user")
    db.commit()
    return {"ok": True}


@router.put("/roles/{role}")
def put_role(role: str, body: RoleIn, db: Session = Depends(get_db)):
    if role not in registry.ROLES:
        raise HTTPException(404, "No such role.")
    data = registry.load(fresh=True)
    roles = dict(data.get("roles") or {})
    if body.model:
        if not any(m.get("provider") == body.provider and m.get("name") == body.model for m in data.get("models") or []):
            raise HTTPException(400, "Register the model first.")
        roles[role] = {"provider": body.provider, "model": body.model}
    else:
        roles.pop(role, None)              # back to the .env default
    registry.save(db, {**data, "roles": roles})
    record_audit(db, "settings.registry.role", "platform_setting", role, roles.get(role) or {"default": True}, actor_type="user")
    db.commit()
    return {"ok": True, "roles": roles}


@router.post("/use")
def use_everywhere(body: RoleIn, db: Session = Depends(get_db)):
    """One choice for the whole platform: this model becomes the main model and every other role follows it."""
    data = registry.load(fresh=True)
    if not any(m.get("provider") == body.provider and m.get("name") == body.model for m in data.get("models") or []):
        raise HTTPException(400, "Register the model first.")
    saved = registry.save(db, {**data, "roles": {"main": {"provider": body.provider, "model": body.model}}})
    record_audit(db, "settings.registry.use_everywhere", "platform_setting", "main", saved["roles"]["main"], actor_type="user")
    db.commit()
    return {"ok": True, "effective": {role: registry._role_choice(saved, role) for role in registry.ROLES}}


@router.post("/test")
async def test_model(body: TestIn):
    """One small real call to the model (counts against the provider's budget)."""
    data = registry.load(fresh=True)
    target = registry._target(data, body.provider, body.model)
    if target is None or not (registry._model_entry(data, body.provider, body.model) or body.kind == "embedding"):
        raise HTTPException(400, "Register the model first.")
    if target.api_key_env and not target.api_key:
        raise HTTPException(400, f"{target.api_key_env} is not set in .env.")
    started = time.perf_counter()
    try:
        if body.kind == "embedding":
            await registry.take(target)
            async with httpx.AsyncClient(timeout=60) as c:
                if target.adapter == "ollama":
                    r = await c.post(target.base_url.rstrip("/") + "/api/embed", json={"model": target.model, "input": ["hello"]})
                    r.raise_for_status()
                    vec = (r.json().get("embeddings") or [[]])[0]
                else:
                    r = await c.post(target.url("embeddings"), headers=target.headers(),
                                     json={"model": target.model, "input": ["hello"], "encoding_format": "float", **target.extra})
                    r.raise_for_status()
                    vec = ((r.json().get("data") or [{}])[0]).get("embedding") or []
            return {"ok": bool(vec), "dimensions": len(vec), "latency_ms": round((time.perf_counter() - started) * 1000)}
        if body.kind == "image":
            from agentoodle.chatcaps.images import _from_model
            picture = await _from_model(target, "A red circle on a white background", None)
            return {"ok": len(picture) > 100, "reply": f"a picture of {len(picture) // 1024} KB", "latency_ms": round((time.perf_counter() - started) * 1000)}
        from agentoodle.llm.ollama import OllamaClient
        ask: dict[str, Any] = {"role": "user", "content": "Reply with exactly: OK"}
        if body.kind == "vision":
            ask = {"role": "user", "content": "What is the main colour of this image? One word.", "images": [_red_png()]}
        reply = await OllamaClient().chat([ask], model=body.model, max_tokens=64)
        return {"ok": True, "reply": str(reply.get("content") or "")[:200], "latency_ms": round((time.perf_counter() - started) * 1000),
                "routed_to": (registry.target_for(body.model) or target).provider}
    except Exception as exc:  # noqa: BLE001
        detail = exc.response.text[:300] if isinstance(exc, httpx.HTTPStatusError) else str(exc)[:300]
        return {"ok": False, "error": detail or type(exc).__name__, "latency_ms": round((time.perf_counter() - started) * 1000)}
