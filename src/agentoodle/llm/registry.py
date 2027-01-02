"""Model registry: any provider, any model, and which model does which job (an adapter, switchable at any time).

Providers  - where models are served. Two adapters:
             "openai": any OpenAI-compatible endpoint (llama.cpp gateway, NVIDIA, a cloud or a LAN server)
             "ollama": an Ollama server (its own /api protocol)
             A provider's API key is never stored: the provider names an environment variable (in .env) that holds it.
             requests_per_minute is a budget shared by every process (api, worker, overseer...), so a 44/min plan is
             never exceeded; background calls only use part of it, so a person waiting always gets through.
Models     - a model id on a provider, with what it can do (kinds: chat, reasoning, tools, vision, embedding),
             its context size and any extra request fields the provider wants.
Roles      - which registered model each job uses. Roles not set keep the .env defaults (OLLAMA_MODEL, PLAN_MODEL...).

The registry lives in platform_settings["model_registry"]; every process re-reads it every few seconds, so a switch
in the UI takes effect without restarts.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("agentoodle.llm.registry")

KEY = "model_registry"
ADAPTERS = ("openai", "ollama")
KINDS = ("chat", "reasoning", "tools", "vision", "embedding", "image")
ROLES = {
    "main": "Agents and chat answers (does the work with tools)",
    "plan": "Longer thinking of the platform about itself: ideas, findings, what to look into",
    "coding": "Building and changing AI Boards and app storage",
    "decision": "Fast routing and yes/no judgements",
    "critic": "Reading over what was learned, and results of repeating jobs",
    "vision": "Reading screenshots and images",
    "embedding": "Meaning search over memory and skills",
    "image": "Making and editing pictures (an OpenAI-compatible images endpoint)",
}
# Settings each role overrides (the .env value stays the default when the role is not set).
_ROLE_SETTING = {"main": "ollama_model", "plan": "plan_model", "decision": "decision_model",
                 "critic": "critic_model", "vision": "ollama_vision_model"}
# Platform secrets that a provider may never send anywhere.
_PROTECTED_ENV = {"API_KEY", "DATA_SOURCE_ENCRYPTION_KEY", "DESKTOP_HOST_TOKEN", "DATABASE_URL", "EXTERNAL_DATABASE_URL",
                  "APP_MYSQL_ADMIN_PASSWORD", "APP_MYSQL_ADMIN_URL", "OWNER_SIGNING_KEY"}
_ENV_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{1,80}$")
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_TTL = 8.0


@dataclass
class Target:
    """Where one model's calls go."""
    provider: str
    adapter: str
    base_url: str
    model: str
    api_key_env: str = ""
    rpm: int = 0
    ctx: int = 0
    kinds: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def api_key(self) -> str:
        return os.environ.get(self.api_key_env, "") if self.api_key_env else ""

    def url(self, path: str) -> str:
        """OpenAI paths: base URLs may be given with or without /v1."""
        base = self.base_url.rstrip("/")
        return f"{base}/{path}" if base.endswith("/v1") else f"{base}/v1/{path}"

    def headers(self) -> dict[str, str]:
        from agentoodle.llm.priority import current
        h = {"X-Priority": current()}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h


def env_name_ok(name: str) -> bool:
    name = (name or "").strip()
    return not name or (bool(_ENV_NAME.match(name)) and name.upper() not in _PROTECTED_ENV and "PASSWORD" not in name.upper())


def builtin_providers() -> list[dict[str, Any]]:
    from agentoodle.config import get_settings
    s = get_settings()
    return [
        {"id": "llamacpp", "adapter": "openai", "base_url": s.llamacpp_url, "api_key_env": "INFER_API_KEY" if s.infer_api_key else "",
         "requests_per_minute": 0, "local": True, "builtin": True, "label": "llama.cpp (this computer)"},
        {"id": "ollama", "adapter": "ollama", "base_url": s.ollama_base_url, "api_key_env": "",
         "requests_per_minute": 0, "local": True, "builtin": True, "label": "Ollama (this computer)"},
    ]


def empty() -> dict[str, Any]:
    return {"providers": [], "models": [], "roles": {}}


_cache: tuple[float, dict[str, Any]] = (0.0, empty())


def _own_session_ok() -> bool:
    """An in-memory SQLite database (tests) shares one connection: a session of our own would roll back the caller's
    unsaved work, so the registry keeps to its cache there."""
    try:
        from agentoodle.db import engine
        return not (engine.url.get_backend_name() == "sqlite" and engine.url.database in (None, "", ":memory:"))
    except Exception:  # noqa: BLE001
        return False
_env_defaults: dict[str, Any] = {}


def load(fresh: bool = False) -> dict[str, Any]:
    """The stored registry (cached a few seconds; an unreadable database keeps the last good copy)."""
    global _cache
    if not fresh and time.monotonic() - _cache[0] < _TTL:
        return _cache[1]
    data = _cache[1]
    if not _own_session_ok():
        return data
    try:
        from agentoodle.db import SessionLocal
        from agentoodle.models import PlatformSetting
        with SessionLocal() as db:
            row = db.get(PlatformSetting, KEY)
            data = {**empty(), **(row.value if row and isinstance(row.value, dict) else {})}
    except Exception as exc:  # noqa: BLE001
        logger.debug("model registry not readable: %s", exc)
    _cache = (time.monotonic(), data)
    _apply(data)
    return data


def save(db, data: dict[str, Any]) -> dict[str, Any]:
    from agentoodle.models import PlatformSetting
    row = db.get(PlatformSetting, KEY)
    if row is None:
        row = PlatformSetting(key=KEY, value={})
        db.add(row)
    row.value = {"providers": data.get("providers") or [], "models": data.get("models") or [], "roles": data.get("roles") or {}}
    db.commit()
    global _cache
    _cache = (time.monotonic(), dict(row.value))
    _apply(row.value)
    return row.value


def providers(data: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    data = data or load()
    stored = {p["id"]: p for p in data.get("providers") or []}
    out = []
    for b in builtin_providers():
        out.append({**b, **{k: v for k, v in stored.pop(b["id"], {}).items() if k in ("requests_per_minute", "max_parallel")}})
    return out + list(stored.values())


def provider(pid: str, data: dict[str, Any] | None = None) -> dict[str, Any] | None:
    return next((p for p in providers(data) if p["id"] == pid), None)


def _model_entry(data: dict[str, Any], pid: str, name: str) -> dict[str, Any]:
    return next((m for m in data.get("models") or [] if m.get("provider") == pid and m.get("name") == name), {})


def _target(data: dict[str, Any], pid: str, name: str) -> Target | None:
    p = provider(pid, data)
    if not p or not name:
        return None
    m = _model_entry(data, pid, name)
    return Target(provider=pid, adapter=p["adapter"], base_url=p["base_url"], model=name,
                  api_key_env=p.get("api_key_env") or "", rpm=int(p.get("requests_per_minute") or 0),
                  ctx=min(int(m.get("ctx") or 0) or 10**9, narrowed.get((pid, name)) or 10**9) % 10**9, kinds=list(m.get("kinds") or []), extra=dict(m.get("extra") or {}))


# A chosen model its provider refuses (in its list, but not open for this account; or taken away): another registered model of the same provider that can do
# the same stands in, and the chosen one is asked again after a while. So a wish for a model never brings the platform to a halt (2026-12-24).
_refused: dict[tuple[str, str], float] = {}
narrowed: dict[tuple[str, str], int] = {}       # a smaller window that is being tried right now (window.step_back)
ASK_AGAIN = 600.0


def refused(target: Target) -> bool:
    """The provider said it does not serve this model. True when another one stands in from now on."""
    _refused[(target.provider, target.model)] = time.time() + ASK_AGAIN
    return _serving(load(), target).model != target.model


def answered(target: Target) -> None:
    """The model works (again)."""
    _refused.pop((target.provider, target.model), None)
    _taken_again(target.provider)


def _serving(data: dict[str, Any], target: Target | None, now: float | None = None) -> Target | None:
    now = time.time() if now is None else now
    closed = lambda p, m: _refused.get((p, m), 0) > now  # noqa: E731
    if target is None or not closed(target.provider, target.model):
        return target
    kinds = set(target.kinds) or {"chat"}
    others = [m for m in data.get("models") or [] if m.get("provider") == target.provider and m.get("name") != target.model
              and "chat" in (m.get("kinds") or []) and not closed(m["provider"], m["name"])]
    best = max(others, key=lambda m: (len(kinds & set(m["kinds"])), len(m["kinds"])), default=None) if "chat" in kinds else None
    return _target(data, best["provider"], best["name"]) if best else target


def _is_local(pid: str) -> bool:
    return pid in ("llamacpp", "ollama")


def _role_choice(data: dict[str, Any], role: str) -> dict[str, str] | None:
    """The {provider, model} a role really uses. A role without its own choice follows the main model: text roles use
    the main model itself; vision and embedding use the main model if it can do that, else a registered model of the
    same provider that can. None = nothing chosen (the .env default applies) or, with a remote main model, nothing on
    that provider can do it (the role is off; it never silently goes back to a local server)."""
    roles = data.get("roles") or {}
    own = roles.get(role) or {}
    if own.get("model"):
        return own
    main = roles.get("main") or {}
    if not main.get("model"):
        return None
    if role not in ("vision", "embedding", "image"):
        return main
    if role in (_model_entry(data, main["provider"], main["model"]).get("kinds") or []):
        return main
    return next(({"provider": m["provider"], "model": m["name"]} for m in data.get("models") or []
                 if m.get("provider") == main["provider"] and role in (m.get("kinds") or [])), None)


def role_target(role: str) -> Target | None:
    data = load()
    r = _role_choice(data, role)
    return _serving(data, _target(data, r["provider"], r["model"])) if r else None


def local_default_allowed() -> bool:
    """Whether a role nobody serves may use the local Ollama default. Not when the main model is on another provider:
    choosing a provider means every call goes there."""
    main = (load().get("roles") or {}).get("main") or {}
    return not main.get("model") or _is_local(main.get("provider", ""))


def target_for(model: str | None) -> Target | None:
    data = load()
    return _serving(data, _chosen_for(data, model))


def reader_for(model: str | None) -> Target | None:
    """The model that really reads what is prepared for this one: the stand-in, until the chosen one has answered. (Each time the chosen one was due to be
    asked again, pages were measured for its smaller window for a moment.)"""
    data = load()
    return _serving(data, _chosen_for(data, model), now=0)


def _chosen_for(data: dict[str, Any], model: str | None) -> Target | None:
    """Where a call for this model name goes (Target.model is the model to ask for). A registered model goes to its
    provider. Any other name (an old name saved on an agent, the Overseer or a fallback) goes to the chosen main
    model, so one choice moves every call. None = nothing chosen in the registry: the default route (LLM_BACKEND)."""
    if not model:
        return None
    for r in (data.get("roles") or {}).values():
        if isinstance(r, dict) and r.get("model") == model:
            return _target(data, r.get("provider", ""), model)
    for m in data.get("models") or []:
        if m.get("name") == model:
            return _target(data, m.get("provider", ""), model)
    main = (data.get("roles") or {}).get("main") or {}
    if main.get("model") and not _is_local(main.get("provider", "")):
        return _target(data, main["provider"], main["model"])
    return None


def _apply(data: dict[str, Any]) -> None:
    """Point the settings the rest of the platform reads at the registry's role choices. A role that is not set leaves
    the setting alone (the .env value); clearing a role puts the .env value back."""
    try:
        from agentoodle.config import get_settings
        s = get_settings()
    except Exception:  # noqa: BLE001
        return
    for role, attr in _ROLE_SETTING.items():
        chosen = (_role_choice(data, role) or {}).get("model")
        try:
            if chosen:
                _env_defaults.setdefault(attr, getattr(s, attr))
                setattr(s, attr, chosen)
            elif attr in _env_defaults:
                setattr(s, attr, _env_defaults.pop(attr))
        except Exception:  # noqa: BLE001
            pass


def usage(data: dict[str, Any] | None = None) -> dict[str, list[str]]:
    """Which roles use each provider (roles not set use the .env default route)."""
    from agentoodle.config import get_settings
    data = data or load()
    s = get_settings()
    default = "llamacpp" if (s.llm_backend or "").lower() == "llamacpp" else "ollama"
    used: dict[str, list[str]] = {p["id"]: [] for p in providers(data)}
    for role in ROLES:
        r = _role_choice(data, role)
        if r:
            pid = r["provider"]
        elif not _is_local(((data.get("roles") or {}).get("main") or {}).get("provider", "ollama")):
            continue                          # a remote main model and nothing there can do it: the role is off
        elif role == "image":
            continue                          # no default: chat draws a vector picture instead
        elif role in ("vision", "embedding"):
            pid = "ollama"                    # images and embeddings default to Ollama
        else:
            pid = default
        used.setdefault(pid, []).append(role)
    return used


def describe() -> str:
    """One true sentence about which model runs the platform and where, for prompts and status texts."""
    from agentoodle.config import get_settings
    data = load()
    name = get_settings().ollama_model
    target = target_for(name)
    if target is None or (provider(target.provider, data) or {}).get("local"):
        return f"The AI model is {target.model if target else name}, running on this computer."
    return (f"The AI model is {target.model}, served by the provider '{target.provider}' over the internet: text sent to the "
            "model leaves this computer. Data, memory, tools and approvals are kept on this computer.")


# --------------------------------------------------------------------------- shared requests-per-minute budget
_SHARE = {"high": 1.0, "normal": 0.85, "low": 0.6}
_local: dict[str, deque] = {}
# NVIDIA is overloaded in waves: then it takes one call of ten, whatever its size, and refuses the others within 0.3 s (HTTP 429, measured 2027-01-02). Thirteen background questions, each asking again every few seconds,
# used up the 44 tries of a minute, and whoever had spoken got a try every ten or twenty seconds. So while it refuses, only one of all programs tries, after pauses that grow, until a talk is answered the others stand
# aside, and what was refused because the model itself had no room is no call that was used.
LONGEST = {"high": 5.0, "normal": 30.0, "low": 30.0}            # seconds between two tries while it refuses
ASIDE = 8.0                                                     # seconds after the question of somebody who talks in which nobody else asks
_was_busy: set[str] = set()


def _pause(n: int, priority: str) -> float:
    return min(LONGEST.get(priority, 30.0), 3.0 * 1.6 ** (n - 1))


def _change(pid: str, how: Any) -> None:
    from sqlalchemy import select

    from agentoodle.db import SessionLocal
    from agentoodle.models import PlatformSetting
    try:
        if not _own_session_ok():
            return
        with SessionLocal() as db:
            row = db.scalar(select(PlatformSetting).where(PlatformSetting.key == f"llm_rate:{pid}"[:80]).with_for_update())
            if row is not None:
                row.value = how(dict(row.value or {}))
                db.commit()
    except Exception:  # noqa: BLE001 - only this process knows it then
        logger.debug("the state of %s could not be kept", pid, exc_info=True)


def turned_away(pid: str, no_room: bool = False) -> None:
    """The service said "not now" (HTTP 429): all programs hear of it. `no_room`: the model is overloaded, it is not our limit."""
    _was_busy.add(pid)
    now = time.time()
    _change(pid, lambda v: {**v, "no": min(8, int(v.get("no") or 0) + 1) if now - float(v.get("no_at") or 0) < 60 else 1, "no_at": now, **({"t": (v.get("t") or [])[:-1]} if no_room else {})})


def _taken_again(pid: str) -> None:
    if pid in _was_busy:
        _was_busy.discard(pid)
        _change(pid, lambda v: {k: x for k, x in v.items() if k not in ("no", "no_at")})


def _try_take(pid: str, rpm: int, priority: str, talks: bool = False) -> float:
    """Take one request from the provider's budget. 0 = taken; >0 = seconds until one may be free.
    The window is kept in the database so every process shares it."""
    limit = max(1, int(rpm * _SHARE.get(priority, 0.85)))
    now = time.time()
    try:
        if not _own_session_ok():
            raise RuntimeError("no shared database")
        from sqlalchemy import select
        from agentoodle.db import SessionLocal
        from agentoodle.models import PlatformSetting
        key = f"llm_rate:{pid}"[:80]
        with SessionLocal() as db:
            row = db.scalar(select(PlatformSetting).where(PlatformSetting.key == key).with_for_update())
            if row is None:
                db.add(PlatformSetting(key=key, value={"t": [now]}))
                db.commit()
                return 0.0
            stamps = sorted(t for t in (row.value or {}).get("t", []) if now - t < 60)
            if len(stamps) < limit:
                state = {k: v for k, v in (row.value or {}).items() if k != "t"}
                if talks:
                    state["talk"] = now
                elif (wait := ASIDE - (now - float(state.get("talk") or 0))) > 0:
                    db.rollback()
                    return wait
                elif state.get("no"):
                    _was_busy.add(pid)
                    if now - float(state["no_at"]) < 60 and (wait := _pause(int(state["no"]), priority) - (now - float(state["no_at"]))) > 0:
                        db.rollback()
                        return wait
                    state["no_at"] = now                         # this one tries; the others wait for what comes of it
                row.value = {**state, "t": [*stamps, now]}
                db.commit()
                return 0.0
            db.rollback()
            return max(0.2, stamps[len(stamps) - limit] + 60 - now)
    except Exception:  # noqa: BLE001 — no database: keep the budget in this process
        window = _local.setdefault(pid, deque())
        while window and now - window[0] >= 60:
            window.popleft()
        if len(window) < limit:
            window.append(now)
            return 0.0
        return max(0.2, window[len(window) - limit] + 60 - now)


async def take(target: Target | None, max_wait: float = 600.0) -> None:
    """Wait for room in the provider's per-minute budget (no budget set = no wait)."""
    if not target or not target.rpm:
        return
    from agentoodle.llm.priority import IN_TALK, current
    waited = 0.0
    while waited < max_wait:
        wait = await asyncio.to_thread(_try_take, target.provider, target.rpm, current(), IN_TALK.get())
        if wait <= 0:
            return
        step = min(wait, 5.0)
        await asyncio.sleep(step)
        waited += step


def take_sync(target: Target | None, max_wait: float = 300.0) -> None:
    if not target or not target.rpm:
        return
    from agentoodle.llm.priority import current
    waited = 0.0
    while waited < max_wait:
        wait = _try_take(target.provider, target.rpm, current())
        if wait <= 0:
            return
        time.sleep(min(wait, 5.0))
        waited += min(wait, 5.0)
