"""Pure EvoMind utility helpers (cross-OS normalization, secret scrubbing, semantic recipe compilation).

Zero filesystem or persistence dependencies.
"""
from __future__ import annotations

import platform
import re
from typing import Any
from urllib.parse import urlparse

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{12,}", re.I),
    re.compile(r"\b(?:sk|pk|mstrl|nvapi|ghp|gho|xox[abp]|AIza)[A-Za-z0-9_\-]{12,}"),
    re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd|authorization)\s*[:=]\s*['\"]?[^\s'\",;]{6,}['\"]?"),
)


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
    """Redact API keys, private keys, bearer tokens, and passwords before persistence or search."""
    from agentoodle.cognition.scrub import scrub

    out = scrub(str(text or ""))
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


def scrub_everything(value: Any) -> Any:
    """The same for every text inside a list or dict; nothing else is changed and nothing is left out."""
    if isinstance(value, dict):
        return {k: scrub_everything(v) for k, v in value.items()}
    if isinstance(value, list):
        return value if value and all(isinstance(v, (int, float)) for v in value) else [scrub_everything(v) for v in value]
    return scrub_secrets(value) if isinstance(value, str) else value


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
        parts = [p.strip() for p in re.split(r"\s[-—–|]\s", str(title)) if p.strip()]
        if parts:
            return f"app:{_slug(parts[-1])}"
    if tool:
        return f"tool:{_slug(tool, max_len=64)}"
    return "scope:general"


def compile_semantic_recipe(steps: list[dict[str, Any]], os_family: str = "") -> dict[str, Any]:
    """Turn raw actions into a coordinate-free semantic procedure descriptor."""
    os_norm = normalize_os(os_family)
    compiled_steps: list[str] = []
    targets: list[str] = []
    for st in steps[:16]:
        if not isinstance(st, dict):
            continue
        op = str(st.get("op") or st.get("action") or "").strip().lower()
        if not op:
            continue
        if op == "hotkey":
            keys = st.get("keys") or []
            desc = "+".join(str(k).lower() for k in keys) if isinstance(keys, list) else str(keys)
            compiled_steps.append(f"hotkey({desc})" if desc else "hotkey")
        elif op in {"type", "text", "write"}:
            compiled_steps.append("type_text")
        elif op in {"click", "double_click", "right_click"}:
            name = scrub_secrets(str(st.get("name") or st.get("element") or st.get("label") or "")).strip()[:48]
            role = str(st.get("role") or "").strip()[:24]
            if name:
                targets.append(f"{role}:{name}" if role else name)
                compiled_steps.append(f"{op}({name})")
            else:
                compiled_steps.append(op)
        elif op in {"drag", "drag_path"}:
            compiled_steps.append("drag_region")
        elif op in {"focus", "open_app"}:
            compiled_steps.append(op)
        elif op != "sleep":
            compiled_steps.append(op)
    return {
        "os_family": os_norm,
        "steps": compiled_steps[:8],
        "semantic_targets": list(dict.fromkeys(targets))[:6],
    }
