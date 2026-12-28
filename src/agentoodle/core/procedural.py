"""Outcome-Verified Procedural Memory for Agentoodle (cross-OS: Windows, macOS, Linux/Ubuntu).

Stores *semantic*, verified recipes (what worked, with which modality & postcondition) and
negative pitfalls (what failed and why) keyed by normalized scope (app / domain / tool / OS).
Never hardcodes any app name and scrubs secrets before writing to disk.

Recall is automatic and token-budgeted so the agent stops re-learning the same workflows from
scratch — across desktop GUIs, browsers, CLIs, and APIs.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import re
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from agentoodle.core import memory as core_memory

MAX_RECORDS = 500
_LOCK = threading.RLock()

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{12,}", re.I),
    re.compile(r"\b(?:sk|pk|mstrl|nvapi|ghp|gho|xox[abp]|AIza)[A-Za-z0-9_\-]{12,}"),
    re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd|authorization)\s*[:=]\s*['\"]?[^\s'\",;]{6,}['\"]?"),
)

_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "onto", "your",
    "have", "will", "been", "were", "what", "when", "where", "which", "then",
    "than", "also", "just", "make", "open", "app", "window", "click", "use",
})


def normalize_os(os_name: str | None = None) -> str:
    """Map any platform/driver string to canonical ``windows | macos | linux | any``."""
    raw = str(os_name or platform.system() or "").strip().lower()
    if raw.startswith(("win", "nt")):
        return "windows"
    if raw.startswith(("dar", "mac", "osx")):
        return "macos"
    if raw.startswith(("lin", "ubu", "deb", "fed", "arch", "nix")):
        return "linux"
    if raw == "any":
        return "any"
    return raw or "any"


def scrub_secrets(text: str) -> str:
    """Redact API keys, bearer tokens, and passwords before persistence or search."""
    out = str(text or "")
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


def _slug(text: str, max_len: int = 48) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(text or "").strip().lower()).strip("-")
    return s[:max_len] or "general"


def normalize_scope(
    *,
    app: str = "",
    url: str = "",
    tool: str = "",
    title: str = "",
) -> str:
    """Build a canonical scope key like ``domain:example.com``, ``app:paint``, or ``tool:files``."""
    if url:
        try:
            host = (urlparse(url).hostname or "").lower().removeprefix("www.")
            if host:
                return f"domain:{host}"
        except Exception:
            pass
    if app:
        cleaned = re.sub(r"\.(exe|app|desktop)$", "", str(app).strip(), flags=re.I)
        return f"app:{_slug(cleaned)}"
    if title:
        # Take the app suffix after common separators ("Untitled - Paint" -> "paint")
        parts = [p.strip() for p in re.split(r"\s[-—–|]\s", str(title)) if p.strip()]
        if parts:
            return f"app:{_slug(parts[-1])}"
    if tool:
        return f"tool:{_slug(tool, max_len=64)}"
    return "scope:general"


def _tokens(text: str) -> list[str]:
    return [
        tok for tok in re.findall(r"[a-z0-9]{3,}", str(text or "").lower())
        if tok not in _STOPWORDS
    ]


def _ledger_path() -> Path:
    return core_memory.root() / "procedures" / "ledger.json"


def _load_unlocked() -> list[dict[str, Any]]:
    path = _ledger_path()
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_unlocked(records: list[dict[str, Any]]) -> None:
    path = _ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if len(records) > MAX_RECORDS:
        records = sorted(records, key=_rank_key, reverse=True)[:MAX_RECORDS]
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _reliability(rec: dict[str, Any]) -> float:
    """Bayesian Laplace-smoothed success rate in ``(0, 1)``."""
    s = max(0, int(rec.get("success_count") or 0))
    f = max(0, int(rec.get("fail_count") or 0))
    return (s + 1.0) / (s + f + 2.0)


def _recency(rec: dict[str, Any], now_ts: float | None = None) -> float:
    now_v = now_ts if now_ts is not None else time.time()
    age_days = max(0.0, (now_v - float(rec.get("updated_at") or now_v)) / 86400.0)
    return math.exp(-age_days / 45.0)


def _rank_key(rec: dict[str, Any]) -> float:
    uses = int(rec.get("success_count") or 0) + int(rec.get("fail_count") or 0)
    return (0.65 * _reliability(rec) + 0.35 * _recency(rec)) * math.log1p(uses + 1)


def _pattern_id(scope: str, os_family: str, summary: str, failure_kind: str = "") -> str:
    base = f"{scope}|{os_family}|{failure_kind}|{scrub_secrets(summary).strip().lower()[:240]}"
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]


def compile_semantic_recipe(steps: list[dict[str, Any]], os_family: str = "") -> dict[str, Any]:
    """Turn raw actions into a coordinate-free semantic procedure descriptor.

    Strips volatile pixel coordinates / window IDs so procedures remain portable across
    resolutions, DPI scales, and OS backends (Windows UIA, macOS AX, Linux AT-SPI2).
    """
    os_norm = normalize_os(os_family)
    compiled_steps: list[str] = []
    targets: list[str] = []
    modalities: set[str] = set()

    for raw in steps[:12]:
        if not isinstance(raw, dict):
            continue
        act = str(raw.get("action") or raw.get("op") or raw.get("tool") or "").strip().lower()
        if not act:
            continue
        if act == "hotkey":
            keys = raw.get("keys") or []
            if isinstance(keys, list) and keys:
                kstr = "+".join(str(k).lower() for k in keys)
                compiled_steps.append(f"hotkey:{kstr}")
                modalities.add("hotkey")
        elif act == "press_key":
            compiled_steps.append(f"key:{str(raw.get('key') or '').lower()}")
            modalities.add("hotkey")
        elif act in {"click_element", "invoke_element", "set_element_value"}:
            name = scrub_secrets(str(raw.get("name") or raw.get("role") or ""))[:60]
            compiled_steps.append(f"{act}:{name}" if name else act)
            if name:
                targets.append(name)
            modalities.add("semantic_element")
        elif act == "type_text":
            compiled_steps.append("type_text:<query>")
            modalities.add("keyboard")
        elif act in {"click", "double_click", "right_click", "drag", "drag_path", "scroll"}:
            compiled_steps.append(act)
            modalities.add("visual_coordinate")
        else:
            compiled_steps.append(act)
            modalities.add("tool")

    # Deduplicate consecutive identical step tokens
    compact: list[str] = []
    for st in compiled_steps:
        if not compact or compact[-1] != st:
            compact.append(st)

    return {
        "os_family": os_norm,
        "modalities": sorted(modalities),
        "steps": compact[:8],
        "semantic_targets": list(dict.fromkeys(targets))[:6],
    }


def record_episode(
    *,
    scope: str,
    summary: str,
    succeeded: bool,
    os_family: str = "",
    goal: str = "",
    modality: str = "",
    semantic_targets: list[str] | None = None,
    postcondition: str = "",
    failure_kind: str = "",
    avoid_note: str = "",
    steps: list[str] | None = None,
) -> dict[str, Any]:
    """Persist an outcome-verified recipe or pitfall (never raises on disk errors)."""
    clean_scope = str(scope or "scope:general").strip().lower()
    clean_os = normalize_os(os_family)
    clean_summary = scrub_secrets(str(summary or "")).strip()[:280]
    if not clean_summary:
        return {"ok": False, "error": "empty summary"}
    clean_goal = scrub_secrets(str(goal or "")).strip()[:200]
    clean_avoid = scrub_secrets(str(avoid_note or "")).strip()[:220]
    clean_post = scrub_secrets(str(postcondition or "")).strip()[:160]
    clean_kind = str(failure_kind or "").strip().lower()[:40]
    clean_targets = [scrub_secrets(str(t)).strip()[:60] for t in (semantic_targets or []) if str(t).strip()][:8]
    clean_steps = [scrub_secrets(str(s)).strip()[:60] for s in (steps or []) if str(s).strip()][:8]
    rid = _pattern_id(clean_scope, clean_os, clean_summary, clean_kind if not succeeded else "")
    now_ts = time.time()

    try:
        with _LOCK:
            records = _load_unlocked()
            existing = next((r for r in records if r.get("id") == rid), None)
            if existing is not None:
                if succeeded:
                    existing["success_count"] = int(existing.get("success_count") or 0) + 1
                    existing["last_verified_at"] = now_ts
                else:
                    existing["fail_count"] = int(existing.get("fail_count") or 0) + 1
                    if clean_avoid:
                        existing["avoid_note"] = clean_avoid
                if clean_post:
                    existing["postcondition"] = clean_post
                if clean_targets:
                    merged = list(dict.fromkeys([*(existing.get("semantic_targets") or []), *clean_targets]))
                    existing["semantic_targets"] = merged[:8]
                existing["updated_at"] = now_ts
                rec = existing
            else:
                rec = {
                    "id": rid,
                    "scope": clean_scope,
                    "os_family": clean_os,
                    "goal": clean_goal,
                    "summary": clean_summary,
                    "modality": str(modality or "").strip().lower()[:32],
                    "steps": clean_steps,
                    "semantic_targets": clean_targets,
                    "postcondition": clean_post,
                    "failure_kind": "" if succeeded else clean_kind,
                    "avoid_note": clean_avoid,
                    "success_count": 1 if succeeded else 0,
                    "fail_count": 0 if succeeded else 1,
                    "created_at": now_ts,
                    "updated_at": now_ts,
                    "last_verified_at": now_ts if succeeded else 0.0,
                }
                records.append(rec)
            _save_unlocked(records)
        return {"ok": True, "record": rec, "reliability": round(_reliability(rec), 3)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def query_procedures(
    *,
    query: str = "",
    scope: str = "",
    os_family: str = "",
    limit: int = 6,
    embedding_fn: Any = None,
) -> list[dict[str, Any]]:
    """Retrieve ranked verified recipes & pitfalls for a context (OS-aware, hybrid-scored)."""
    target_os = normalize_os(os_family)
    q_tokens = set(_tokens(f"{scope} {query}"))
    scope_prefix = str(scope or "").strip().lower()
    now_ts = time.time()

    with _LOCK:
        records = _load_unlocked()
    if not records:
        return []

    scored: list[tuple[float, dict[str, Any]]] = []
    for rec in records:
        rec_scope = str(rec.get("scope") or "").lower()
        rec_os = normalize_os(rec.get("os_family"))
        score = 0.0

        # Exact scope match gets the strongest signal
        if scope_prefix and rec_scope == scope_prefix:
            score += 4.0
        elif scope_prefix and ":" in scope_prefix and rec_scope.endswith(scope_prefix.split(":", 1)[1]):
            score += 2.5

        # Token overlap across goal, summary, semantic targets, and avoid_note
        r_tokens = set(_tokens(" ".join([
            rec_scope,
            str(rec.get("goal") or ""),
            str(rec.get("summary") or ""),
            " ".join(rec.get("semantic_targets") or []),
            str(rec.get("avoid_note") or ""),
        ])))
        if q_tokens and r_tokens:
            overlap = len(q_tokens & r_tokens) / max(1.0, math.sqrt(len(q_tokens) * len(r_tokens)))
            score += overlap * 3.0

        if score <= 0.0 and scope_prefix:
            continue

        # OS affinity bonus (cross-OS recipes still visible with a mild preference for same OS)
        if rec_os == target_os:
            score += 1.0
        elif rec_os == "any":
            score += 0.5
        else:
            score -= 0.4

        # Combine relevance with recency and Bayesian reliability (keep strong pitfalls visible!)
        rel = _reliability(rec)
        recency = _recency(rec, now_ts=now_ts)
        is_pitfall = int(rec.get("fail_count") or 0) > int(rec.get("success_count") or 0)
        quality_boost = (1.1 if is_pitfall else rel) * (0.6 + 0.4 * recency)
        final = score * quality_boost
        if final > 0.25:
            scored.append((final, {**rec, "score": round(final, 3), "reliability": round(rel, 3), "is_pitfall": is_pitfall}))

    scored.sort(key=lambda pair: -pair[0])
    # Optional semantic rerank hook when caller supplies an embedding function
    top = [r for _, r in scored[: max(limit * 3, 12)]]
    if embedding_fn and query and len(top) > 1:
        try:
            q_vec = embedding_fn(query)
            if q_vec:
                reranked = []
                for r in top:
                    r_vec = embedding_fn(f"{r.get('scope')} {r.get('goal')} {r.get('summary')}")
                    sim = _cosine(q_vec, r_vec) if r_vec else 0.0
                    reranked.append((float(r["score"]) + sim * 2.5, r))
                reranked.sort(key=lambda pair: -pair[0])
                top = [r for _, r in reranked]
        except Exception:
            pass
    return top[: max(1, limit)]


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


def recall_for_context(
    *,
    query: str = "",
    scope: str = "",
    os_family: str = "",
    max_chars: int = 800,
    limit: int = 5,
) -> str:
    """Format a compact, token-budgeted pre-flight block of verified recipes & pitfalls."""
    hits = query_procedures(query=query, scope=scope, os_family=os_family, limit=limit)
    if not hits:
        return ""
    lines = ["[Verified procedural memory for this context — reuse proven patterns, avoid listed pitfalls]"]
    used = len(lines[0])
    for r in hits:
        tag = "AVOID" if r.get("is_pitfall") else "VERIFIED"
        os_tag = r.get("os_family") or "any"
        pct = int(round(float(r.get("reliability") or 0.5) * 100))
        detail = r.get("avoid_note") if r.get("is_pitfall") and r.get("avoid_note") else r.get("summary")
        extra = f" | post: {r['postcondition']}" if (not r.get("is_pitfall") and r.get("postcondition")) else ""
        line = f"- [{tag} {pct}% · {os_tag} · {r.get('scope')}] {detail}{extra}"
        if used + len(line) + 1 > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines) if len(lines) > 1 else ""
