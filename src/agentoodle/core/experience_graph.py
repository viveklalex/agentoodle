"""Self-Healing Right + Wrong Path Experience Graph (general across browser, SQL, files, APIs, desktop).

Stores directed `(state -> action)` edges with BOTH positive (wins) and negative (fails) outcomes:
  - Recency-weighted confidence score (`0.78^age` over the last 10 outcomes):
      * Previously RIGHT edges that start failing (site drift, schema change, API update)
        DECAY and flip to `avoid` automatically (`consecutive_fails >= 2` triggers immediate drift flag!).
      * Previously WRONG edges that later succeed (bug fix, layout revert)
        HEAL back to `recovering` -> `preferred` automatically!
  - Dead-end pruning + ranked alternative suggestions (`preferred` vs `avoid`).
  - Zero site/domain hardcoding; strips secrets and ephemeral IDs before storing.

Persisted with zero DB migrations in `platform_settings` (`key="experience_graph_v1"`).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any
from urllib.parse import urlsplit

from agentoodle.db import SessionLocal
from agentoodle.models import PlatformSetting
from agentoodle.timeutil import now

logger = logging.getLogger(__name__)

SETTINGS_KEY = "experience_graph_v1"
MAX_STATES = 200
MAX_EDGES_PER_STATE = 25
RECENT_WINDOW = 10
DECAY = 0.78
_SECRET_KEYS = ("password", "passwd", "token", "secret", "cookie", "authorization", "api_key", "otp", "totp")


def _load_raw() -> dict[str, Any]:
    try:
        with SessionLocal() as db:
            row = db.get(PlatformSetting, SETTINGS_KEY)
            if row and isinstance(row.value, dict) and isinstance(row.value.get("states"), dict):
                return {"states": dict(row.value["states"])}
    except Exception:  # noqa: BLE001
        logger.exception("could not load experience graph")
    return {"states": {}}


def _save_raw(data: dict[str, Any]) -> None:
    try:
        states = data.get("states") or {}
        if len(states) > MAX_STATES:
            ordered = sorted(states.items(), key=lambda kv: str((kv[1] or {}).get("updated_at") or ""), reverse=True)[:MAX_STATES]
            states = dict(ordered)
        with SessionLocal() as db:
            row = db.get(PlatformSetting, SETTINGS_KEY) or PlatformSetting(key=SETTINGS_KEY, value={})
            row.value = {"states": states}
            db.add(row)
            db.commit()
    except Exception:  # noqa: BLE001
        logger.exception("could not save experience graph")


def _sanitize_args(args: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in (args or {}).items():
        lk = str(k).lower()
        if lk in {"agent_id", "tab_id", "confirm_sensitive"}:
            continue
        if any(s in lk for s in _SECRET_KEYS):
            out[k] = "<redacted>"
        elif isinstance(v, str):
            out[k] = v[:120]
        elif isinstance(v, (int, float, bool)):
            out[k] = v
        elif isinstance(v, list):
            out[k] = f"list[{len(v)}]"
        elif isinstance(v, dict):
            out[k] = f"dict[{','.join(sorted(str(x) for x in v.keys())[:6])}]"
    return out


def state_key_for(tool: str, args: dict[str, Any] | None = None, *, current_url: str = "") -> tuple[str, str]:
    """Derive a clean, site-agnostic `(scope, state_key)` for ANY tool call (browser, SQL, desktop, files, code)."""
    a = args or {}
    t = str(tool or "")
    if t.startswith("mcp__ai_browser__"):
        raw_url = current_url or str(a.get("url") or "")
        if raw_url.startswith(("http://", "https://")):
            sp = urlsplit(raw_url)
            # Generalize numeric IDs in URL path so /orders/123 and /orders/456 share experience!
            norm_path = re.sub(r"/\d+(?=/|$)", "/<id>", sp.path or "/").rstrip("/") or "/"
            return "browser", f"browser::{sp.netloc.lower()}{norm_path}"
        return "browser", "browser::generic"
    if t in {"workspace_query", "database_query"}:
        db_name = str(a.get("database") or "default").strip().lower()[:60]
        return "data", f"data::{db_name}"
    if t.startswith(("mcp__cua__", "screen_")):
        win = str(a.get("window") or "desktop").strip().lower()[:60]
        return "desktop", f"desktop::{win}"
    if t.startswith("mcp__python__"):
        code = str(a.get("code") or "")
        if "_browser_data/" in code:
            return "python", "python::parse_browser_data"
        return "python", "python::general"
    return "tool", f"tool::{t.split('__')[0]}"


def edge_sig(tool: str, args: dict[str, Any] | None) -> str:
    """Stable signature capturing tool + parameter shape & key selector/action values (generalizes across runs)."""
    sanitized = _sanitize_args(args)
    shape = {
        "tool": str(tool or ""),
        "keys": sorted(sanitized.keys()),
        "action": sanitized.get("action") or sanitized.get("op") or "",
        "mode": sanitized.get("mode") or "",
    }
    raw = json.dumps(shape, sort_keys=True, ensure_ascii=False)
    return f"{tool}:{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:10]}"


def recency_score(recent: list[int]) -> float:
    """Exponentially recency-weighted win rate (`DECAY^age` over the recent window, newest at end)."""
    if not recent:
        return 0.5
    num = 0.0
    den = 0.0
    n = len(recent)
    for i, outcome in enumerate(recent):
        age = (n - 1) - i
        w = DECAY ** age
        num += w * (1.0 if outcome else 0.0)
        den += w
    return round(num / den, 4) if den > 0 else 0.5


def classify_edge(edge: dict[str, Any]) -> str:
    """Classify an edge dynamically — right can flip to `avoid` on drift, and wrong can heal back to `preferred`."""
    consec_fail = int(edge.get("consecutive_fails") or 0)
    score = recency_score(list(edge.get("recent") or []))
    if consec_fail >= 2 or score < 0.35:
        return "avoid"
    if score >= 0.65 and consec_fail == 0:
        return "preferred"
    return "recovering"


def record_outcome(
    state_key: str,
    tool: str,
    args: dict[str, Any] | None,
    *,
    ok: bool,
    duration_ms: float = 0.0,
    error: str = "",
    store: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record a single win or failure on `(state_key -> edge_sig)` and recompute its live status."""
    persist = store is None
    data = _load_raw() if persist else store
    states = data.setdefault("states", {})
    now_iso = now().isoformat()
    bucket = states.setdefault(state_key, {"edges": {}, "updated_at": now_iso})
    edges = bucket.setdefault("edges", {})

    esig = edge_sig(tool, args)
    edge = edges.setdefault(
        esig,
        {
            "edge_id": esig,
            "tool": str(tool or ""),
            "keys": sorted(_sanitize_args(args).keys()),
            "wins": 0,
            "fails": 0,
            "consecutive_fails": 0,
            "recent": [],
            "avg_ms": 0.0,
            "last_error": "",
            "status": "recovering",
            "sample_args": _sanitize_args(args),
        },
    )
    prev_status = str(edge.get("status") or "recovering")
    total_prev = int(edge.get("wins") or 0) + int(edge.get("fails") or 0)
    if ok:
        edge["wins"] = int(edge.get("wins") or 0) + 1
        edge["consecutive_fails"] = 0
        edge["last_win_at"] = now_iso
    else:
        edge["fails"] = int(edge.get("fails") or 0) + 1
        edge["consecutive_fails"] = int(edge.get("consecutive_fails") or 0) + 1
        edge["last_error"] = str(error or "")[:200]
        edge["last_fail_at"] = now_iso

    recent = list(edge.get("recent") or [])
    recent.append(1 if ok else 0)
    edge["recent"] = recent[-RECENT_WINDOW:]

    if duration_ms > 0:
        prev_avg = float(edge.get("avg_ms") or 0.0)
        edge["avg_ms"] = round(((prev_avg * total_prev) + duration_ms) / (total_prev + 1), 1)

    edge["score"] = recency_score(edge["recent"])
    edge["status"] = classify_edge(edge)
    edge["flipped"] = prev_status != edge["status"] and total_prev >= 1
    edge["updated_at"] = now_iso
    bucket["updated_at"] = now_iso

    if len(edges) > MAX_EDGES_PER_STATE:
        ordered = sorted(edges.items(), key=lambda kv: str((kv[1] or {}).get("updated_at") or ""), reverse=True)[:MAX_EDGES_PER_STATE]
        bucket["edges"] = dict(ordered)

    if persist:
        _save_raw(data)
    return dict(edge)


def advise(state_key: str, *, store: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return ranked `preferred` edges (right paths) and `avoid` edges (known-bad/drifted paths) for a state."""
    data = _load_raw() if store is None else store
    bucket = (data.get("states") or {}).get(state_key)
    if not isinstance(bucket, dict):
        return {"state_key": state_key, "preferred": [], "avoid": [], "recovering": []}
    preferred: list[dict[str, Any]] = []
    avoid: list[dict[str, Any]] = []
    recovering: list[dict[str, Any]] = []
    for e in (bucket.get("edges") or {}).values():
        if not isinstance(e, dict):
            continue
        status = classify_edge(e)
        entry = {
            "edge_id": e.get("edge_id"),
            "tool": e.get("tool"),
            "keys": e.get("keys") or [],
            "score": recency_score(list(e.get("recent") or [])),
            "wins": int(e.get("wins") or 0),
            "fails": int(e.get("fails") or 0),
            "consecutive_fails": int(e.get("consecutive_fails") or 0),
            "avg_ms": float(e.get("avg_ms") or 0.0),
            "status": status,
            **({"last_error": e.get("last_error")} if status == "avoid" and e.get("last_error") else {}),
        }
        if status == "preferred":
            preferred.append(entry)
        elif status == "avoid":
            avoid.append(entry)
        else:
            recovering.append(entry)
    preferred.sort(key=lambda x: (-x["score"], x["avg_ms"] or 1e9))
    avoid.sort(key=lambda x: (x["score"], -x["consecutive_fails"]))
    return {"state_key": state_key, "preferred": preferred[:5], "avoid": avoid[:5], "recovering": recovering[:5]}


def should_avoid(
    state_key: str,
    tool: str,
    args: dict[str, Any] | None,
    *,
    store: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Check whether `(state_key, tool, args)` is currently marked `avoid`, returning better proven alternatives."""
    data = _load_raw() if store is None else store
    bucket = (data.get("states") or {}).get(state_key)
    if not isinstance(bucket, dict):
        return {"avoid": False}
    esig = edge_sig(tool, args)
    edge = (bucket.get("edges") or {}).get(esig)
    if not isinstance(edge, dict):
        return {"avoid": False}
    status = classify_edge(edge)
    if status != "avoid":
        return {"avoid": False, "status": status, "score": recency_score(list(edge.get("recent") or []))}
    adv = advise(state_key, store=data)
    return {
        "avoid": True,
        "status": status,
        "score": recency_score(list(edge.get("recent") or [])),
        "consecutive_fails": int(edge.get("consecutive_fails") or 0),
        "last_error": str(edge.get("last_error") or ""),
        "alternatives": adv["preferred"][:3],
    }


def list_states(limit: int = 30) -> list[dict[str, Any]]:
    """Compact summary for observability/API inspection."""
    data = _load_raw()
    items = []
    for skey, bucket in (data.get("states") or {}).items():
        adv = advise(skey, store=data)
        items.append({
            "state_key": skey,
            "updated_at": (bucket or {}).get("updated_at"),
            "preferred_count": len(adv["preferred"]),
            "avoid_count": len(adv["avoid"]),
            "preferred": adv["preferred"],
            "avoid": adv["avoid"],
        })
    items.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
    return items[:limit]
