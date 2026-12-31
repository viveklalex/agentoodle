"""Which coding agents' histories Agentoodle may read: one owner switch per agent (all OFF by default), plus CASS and
live sync. Covers every agent CASS supports and Agentoodle's own readers; nothing is read until the owner turns it on."""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Any

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

KEY = "coding_agent_histories"
# Agentoodle's own reader -> the agent's CASS slug
OWN_TO_CASS = {"claude_code": "claude_code", "codex": "codex", "gemini_cli": "gemini", "antigravity": "antigravity",
               "cursor": "cursor", "cline": "cline", "opencode": "opencode", "chatgpt": "chatgpt"}
LABELS = {"claude_code": "Claude Code", "codex": "Codex CLI", "gemini": "Gemini CLI", "antigravity": "Google Antigravity",
          "cursor": "Cursor", "cline": "Cline / Roo / Kilo", "opencode": "OpenCode", "chatgpt": "ChatGPT", "aider": "Aider",
          "copilot": "GitHub Copilot (VS Code)", "copilot_cli": "GitHub Copilot CLI", "amp": "Amp", "continue": "Continue",
          "factory": "Factory Droid", "goose": "Goose", "kiro": "Kiro", "openhands": "OpenHands", "qwen": "Qwen Code",
          "grok": "Grok CLI", "devin": "Devin", "crush": "Crush", "kimi": "Kimi CLI", "codebuff": "Codebuff", "vibe": "Mistral Vibe",
          "openclaw": "OpenClaw", "clawdbot": "Clawdbot", "pi_agent": "Pi agent", "zcode": "ZCode", "hermes": "Hermes",
          "shelley": "Shelley", "muse": "Muse", "omp": "OMP", "prime_agent": "Prime agent", "pi_durable": "Pi durable",
          "grok_bot": "Grok bot"}
CASS_FALLBACK = sorted(LABELS)
_cache: dict[str, Any] = {}


def _row(db: Session):
    from agentoodle.models import PlatformSetting

    return db.get(PlatformSetting, KEY)


def config(db: Session) -> dict[str, Any]:
    row = _row(db)
    v = dict(row.value or {}) if row else {}
    return {"agents": dict(v.get("agents") or {}), "cass": bool(v.get("cass", False)), "live": bool(v.get("live", False)),
            "last_sync": v.get("last_sync"), "last_index": v.get("last_index")}


def save(db: Session, **changes: Any) -> dict[str, Any]:
    from agentoodle.models import PlatformSetting

    cur = config(db)
    if "agents" in changes:
        cur["agents"] = {**cur["agents"], **{str(k): bool(v) for k, v in (changes.pop("agents") or {}).items()}}
    cur.update({k: v for k, v in changes.items() if k in {"cass", "live", "last_sync", "last_index"}})
    row = _row(db)
    if row is None:
        db.add(PlatformSetting(key=KEY, value=cur))
    else:
        row.value = cur
    db.flush()
    return cur


def enabled_slugs(db: Session) -> list[str]:
    return sorted(k for k, v in config(db)["agents"].items() if v)


def enabled_connectors(db: Session) -> list[str]:
    on = set(enabled_slugs(db))
    return [own for own, slug in OWN_TO_CASS.items() if slug in on]


INFO_KEY = "coding_agent_histories.cass"
FRESH = 600.0                                 # seconds a look at CASS counts as current


def _cass_info(db: Session) -> dict[str, Any]:
    """What CASS supports and how much it holds, as last seen, at once. Counting takes CASS half a minute and more on a large history, so an older
    look is renewed in the background and the page has the new one the next time; `as_of` says from when it is."""
    from agentoodle.models import PlatformSetting

    row = db.get(PlatformSetting, INFO_KEY)
    known = dict(row.value or {}) if row else {}
    if known.get("at", 0) > time.time() - FRESH:
        return known["info"]
    if db.get_bind().dialect.name != "postgresql":                  # one connection for all: looked at here and now
        return _look_at_cass(db)
    import threading

    from sqlalchemy.orm import Session as _Session

    bind = db.get_bind()

    def renew() -> None:
        try:
            with _Session(bind, info=dict(db.info)) as own:
                _look_at_cass(own)
                own.commit()
        finally:
            _cache["looking"] = False

    if not _cache.get("looking"):
        _cache["looking"] = True
        threading.Thread(target=renew, daemon=True, name="cass-info").start()
    return known.get("info") or {"available": False, "checking": True, "connectors": [], "counts": {}}


def _look_at_cass(db: Session) -> dict[str, Any]:
    info: dict[str, Any] = {"available": False, "connectors": [], "counts": {}}
    try:
        from agentoodle.cognition import cass, histories

        rem = None if cass.available() else histories.remote()
        if cass.available():
            caps = cass._run("capabilities", [], timeout=20) or {}
            stats = cass._run("stats", [], timeout=cass.COUNTING) or {}
        elif rem is not None:
            d = rem._post("cass_info", {}, timeout=cass.COUNTING + 60)
            caps, stats = d.get("capabilities") or {}, d.get("stats") or {}
        else:
            caps, stats = {}, {}
        if caps or stats:
            info = {"available": True, "connectors": list(caps.get("connectors") or []),
                    "counts": {x.get("agent"): x.get("count") for x in stats.get("by_agent") or [] if isinstance(x, dict)},
                    "conversations": stats.get("conversations"), "messages": stats.get("messages")}
    except Exception as exc:  # noqa: BLE001
        info["error"] = str(exc)[:200]
    if info["available"]:                 # a failure (helper still starting…) is retried on the next look
        from agentoodle.models import PlatformSetting

        info["as_of"] = datetime.now(timezone.utc).isoformat()
        row = db.get(PlatformSetting, INFO_KEY)
        if row is None:
            db.add(PlatformSetting(key=INFO_KEY, value={"at": time.time(), "info": info}))
        else:
            row.value = {"at": time.time(), "info": info}
        db.flush()
    return info


def listing(db: Session) -> dict[str, Any]:
    from agentoodle.cognition import cass_install, histories
    from agentoodle.cognition.models import Cursor

    cfg = config(db)
    info = _cass_info(db)
    rem = histories.remote()
    try:
        own = {d["agent"]: d for d in (rem.discover() if rem else histories.discover())}
    except Exception:  # noqa: BLE001
        own = {}
    cass_slugs = info["connectors"] or CASS_FALLBACK
    slugs = list(dict.fromkeys([*OWN_TO_CASS.values(), *cass_slugs]))
    reader_of = {v: k for k, v in OWN_TO_CASS.items()}
    from sqlalchemy import select

    turns: dict[str, int] = {}
    for c in db.scalars(select(Cursor).where(Cursor.name.like("hist:%"))):
        name = c.name.split(":")[1]
        turns[name] = turns.get(name, 0) + 1
    rows = []
    for s in slugs:
        r = reader_of.get(s)
        local = own.get(r) if r else None
        rows.append({"agent": s, "label": LABELS.get(s, s.replace("_", " ").title()), "enabled": bool(cfg["agents"].get(s)),
                     "own_reader": bool(r), "local_sources": (local or {}).get("sources", 0),
                     "cass_supported": s in cass_slugs, "cass_conversations": info["counts"].get(s, 0),
                     "synced_sources": turns.get(r, 0) if r else 0})
    rows.sort(key=lambda x: (-(x["local_sources"] + x["cass_conversations"] > 0), x["label"].lower()))
    return {"cass": {**{k: v for k, v in info.items() if k != "connectors"}, "enabled": cfg["cass"],
                     "install": cass_install.status()},
            "live": cfg["live"], "last_sync": cfg["last_sync"], "last_index": cfg["last_index"], "agents": rows}


def sync_now(db: Session, budget_seconds: float = 30.0, max_turns: int = 2000) -> dict[str, Any]:
    """Read new history from the switched-on agents (and refresh CASS's index when it is on)."""
    from agentoodle.cognition import histories

    agents = enabled_connectors(db)
    out: dict[str, Any] = {"agents": agents}
    if agents:
        out["histories"] = histories.sync(db, agents=agents, budget_seconds=budget_seconds, max_turns=max_turns)
    cfg = config(db)
    if cfg["cass"] and enabled_slugs(db):
        out["cass_index"] = index_cass(db)
    save(db, last_sync=datetime.now(timezone.utc).isoformat())
    return out


def index_cass(db: Session, every_minutes: float = 0) -> dict[str, Any]:
    """Start an incremental `cass index` in the background (where CASS lives); at most every `every_minutes`."""
    cfg = config(db)
    last = cfg.get("last_index")
    if every_minutes and last:
        try:
            if (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() < every_minutes * 60:
                return {"skipped": "recent"}
        except ValueError:
            pass
    from agentoodle.cognition import cass, histories

    try:
        if cass.available():
            res = start_index_thread()
        else:
            rem = histories.remote()
            res = rem._post("cass_index", {}, timeout=30) if rem else {"error": "CASS is not available"}
    except Exception as exc:  # noqa: BLE001
        res = {"error": str(exc)[:200]}
    save(db, last_index=datetime.now(timezone.utc).isoformat())
    return res


_index_state: dict[str, Any] = {"running": False}
REST = 9.0                                    # after an index run the computer has nine times as long free of it


def start_index_thread() -> dict[str, Any]:
    """One run at a time, and never more than a tenth of the time: how long a run takes depends on how much history there is, so it is measured, not set."""
    import threading

    from agentoodle.cognition import cass

    if _index_state["running"]:
        return {"started": False, "running": True}
    if (wait := _index_state.get("rest_until", 0) - time.monotonic()) > 0:
        return {"started": False, "resting": round(wait)}
    _index_state["running"] = True

    def run() -> None:
        began = time.monotonic()
        try:
            _index_state["result"] = cass.index(timeout=3600)
        except Exception as exc:  # noqa: BLE001
            _index_state["result"] = {"error": str(exc)[:300]}
        finally:
            took = time.monotonic() - began
            _index_state.update(running=False, took=round(took, 1), rest_until=time.monotonic() + REST * took)

    threading.Thread(target=run, daemon=True, name="cass-index").start()
    return {"started": True}


def _live_step() -> dict[str, Any]:
    from agentoodle.cognition import histories
    from agentoodle.db import PlatformSession

    with PlatformSession() as db:
        cfg = config(db)
        agents = enabled_connectors(db)
        out: dict[str, Any] = {}
        if cfg["live"] and agents:
            out = histories.sync(db, agents=agents, budget_seconds=float(os.environ.get("COGNITION_HISTORY_SECONDS", "20")))
            save(db, last_sync=datetime.now(timezone.utc).isoformat())
            db.commit()
            out["embedded"] = histories.embed_pending(db)
        # What Agentoodle reads itself is searchable within a minute; the index of CASS covers the same agents again and the ones it alone can read.
        if cfg["live"] and cfg["cass"] and enabled_slugs(db):
            out["cass_index"] = index_cass(db, every_minutes=float(os.environ.get("COGNITION_CASS_INDEX_MINUTES", "60")))
        db.commit()
        return out


async def run_forever(interval: float = 60.0) -> None:
    """Live sync on its own loop (started by the Overseer), so slow work elsewhere never delays it."""
    import asyncio
    import logging

    log = logging.getLogger("agentoodle.cognition.sources")
    while True:
        try:
            await asyncio.to_thread(_live_step)
        except Exception as exc:  # noqa: BLE001
            log.warning("live history sync failed: %s", exc)
        await asyncio.sleep(interval)
