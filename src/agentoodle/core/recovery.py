"""Transactional Recovery, Modality Escalation & Checkpoint Engine (Windows, macOS, Linux/Ubuntu).

Guarantees disciplined self-recovery instead of blind retries or dumb improvisation:
1. Classifies every failure into a canonical taxonomy (`no_change`, `modal_blocked`, `stale_focus`,
   `wrong_target`, `schema_error`, `rate_limit`, `permission`, `network`, `not_found`, `unknown`).
2. Enforces an irreversibility gate so sends, deletes, payments, and submits are NEVER auto-retried.
3. Escalates across modalities: `api_cli_hotkey` -> `semantic_element` -> `visual_coordinate`
   -> `research_and_verify` -> `ask_user`.
4. Provides OS-aware checkpoints & rollback hints (`cmd+z` on macOS, `ctrl+z` on Windows/Linux).
5. Builds secret-scrubbed live web/docs lookup queries when stuck repeatedly.
"""
from __future__ import annotations

import platform
import re
import time
from dataclasses import dataclass, field
from typing import Any

from agentoodle.core.procedural import normalize_os, scrub_secrets

MODALITY_LADDER: tuple[str, ...] = (
    "api_cli_hotkey",
    "semantic_element",
    "visual_coordinate",
    "research_and_verify",
    "ask_user",
)

_IRREVERSIBLE_RE = re.compile(
    r"(?i)\b(send|submit|purchase|buy|pay|checkout|transfer|publish|post\s+message|"
    r"permanent|empty\s+trash|drop\s+table|rm\s+-rf|format\s+[a-z]:|kill(?:\s+app)?|terminate|"
    r"delete\s+forever|unsubscribe|revoke|deploy\s+prod)\b"
)

_RATE_LIMIT_RE = re.compile(r"(?i)(429|rate.?limit|quota|too many requests|model\.busy|overloaded|resource_exhausted)")
_PERMISSION_RE = re.compile(r"(?i)(401|403|unauthoriz|forbidden|permission denied|access denied|elevation|uac|sudo|not permitted)")
_NETWORK_RE = re.compile(r"(?i)(timeout|timed out|connection reset|econnrefused|dns|502|503|504|temporarily unavailable|unreachable)")
_NOT_FOUND_RE = re.compile(r"(?i)(404|not found|no such file|cannot find|does not exist|missing binary|command not found)")
_SCHEMA_RE = re.compile(r"(?i)(pre-flight validation|invalid_argument|validation failed|missing required|typeerror|keyerror|bad request|unknown parameter)")
_TARGET_RE = re.compile(r"(?i)(window not found|element not found|out of bounds|invalid coordinate|no matching|stale element|detached)")


def undo_hotkey(os_family: str | None = None) -> list[str]:
    """Return the native Undo chord for the target OS."""
    return ["cmd", "z"] if normalize_os(os_family) == "macos" else ["ctrl", "z"]


def select_all_hotkey(os_family: str | None = None) -> list[str]:
    """Return the native Select-All chord for the target OS."""
    return ["cmd", "a"] if normalize_os(os_family) == "macos" else ["ctrl", "a"]


def dismiss_hotkey() -> list[str]:
    return ["esc"]


def is_irreversible(name: str, args: dict[str, Any] | None = None) -> bool:
    """Return True when a call must NEVER be blindly auto-retried or replayed."""
    a = args or {}
    action = str(a.get("action") or "").strip().lower()
    if action in {"send", "submit", "delete", "remove", "rm", "kill", "kill_app", "pay", "purchase", "publish"}:
        return True
    # Normalize MCP separators (`__`, `_`, `-`, `:`, `/`) into spaces so word boundaries match tool names
    raw_haystack = f"{name} {action} {a.get('command') or ''}"
    haystack = re.sub(r"[_\-:/]+", " ", raw_haystack)
    return bool(_IRREVERSIBLE_RE.search(haystack)) or bool(_IRREVERSIBLE_RE.search(raw_haystack))


def classify_failure(result: dict[str, Any] | None, delta: dict[str, Any] | None = None) -> str:
    """Classify a tool/desktop failure into the canonical recovery taxonomy."""
    r = result or {}
    d = delta if isinstance(delta, dict) else (r.get("delta") if isinstance(r.get("delta"), dict) else None)
    if d:
        if d.get("dialog_opened"):
            return "modal_blocked"
        if d.get("active_window_changed") and r.get("ok") is not False:
            return "stale_focus"
        if d.get("screen_changed") is False and r.get("ok") is not False:
            return "no_change"

    if r.get("ok") is not False and not r.get("error"):
        return "none"

    err = str(r.get("error") or r.get("message") or r.get("hint") or "")
    if _RATE_LIMIT_RE.search(err):
        return "rate_limit"
    if _SCHEMA_RE.search(err):
        return "schema_error"
    if _PERMISSION_RE.search(err):
        return "permission"
    if _TARGET_RE.search(err):
        return "wrong_target"
    if _NOT_FOUND_RE.search(err):
        return "not_found"
    if _NETWORK_RE.search(err):
        return "network"
    return "unknown"


def next_modality(current_modality: str, attempts: int) -> str:
    """Step forward along the modality escalation ladder as attempts accumulate."""
    cur = str(current_modality or "api_cli_hotkey").strip().lower()
    try:
        idx = MODALITY_LADDER.index(cur)
    except ValueError:
        idx = 0
    if attempts <= 1:
        return MODALITY_LADDER[idx]
    return MODALITY_LADDER[min(idx + (attempts - 1), len(MODALITY_LADDER) - 1)]


def build_research_query(
    *,
    scope: str,
    failure_kind: str,
    error_text: str = "",
    os_family: str | None = None,
) -> str:
    """Build a crisp, secret-scrubbed web search query for stuck recovery."""
    os_norm = normalize_os(os_family)
    label = str(scope or "").split(":", 1)[-1].replace("-", " ").strip()
    err = scrub_secrets(str(error_text or "")).replace("\n", " ").strip()[:100]
    err = re.sub(r"0x[0-9a-fA-F]+|\b\d{4,}\b", "", err).strip()
    if failure_kind in {"no_change", "modal_blocked", "stale_focus", "wrong_target"}:
        return f"{label} {os_norm} keyboard shortcut automation {failure_kind.replace('_', ' ')}".strip()
    return f"{label} {os_norm} {err or failure_kind}".strip()[:140]


@dataclass
class Checkpoint:
    """Lightweight reversible checkpoint descriptor across desktop, files, and tools."""
    checkpoint_id: str
    domain: str  # "desktop" | "files" | "tool"
    scope: str
    os_family: str
    window_id: int = 0
    window_title: str = ""
    undo_hint: list[str] = field(default_factory=list)
    file_snapshot_ids: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)


class CheckpointManager:
    """Bounded stack of checkpoints for safe rollback on failed mutating bursts."""

    def __init__(self, max_items: int = 30) -> None:
        self._max = max_items
        self._items: list[Checkpoint] = []
        self._seq = 0

    def push_desktop(
        self,
        *,
        scope: str,
        window_id: int = 0,
        window_title: str = "",
        os_family: str | None = None,
    ) -> Checkpoint:
        os_norm = normalize_os(os_family)
        self._seq += 1
        cp = Checkpoint(
            checkpoint_id=f"cp-{self._seq}",
            domain="desktop",
            scope=scope,
            os_family=os_norm,
            window_id=int(window_id or 0),
            window_title=str(window_title or ""),
            undo_hint=undo_hotkey(os_norm),
        )
        self._items.append(cp)
        if len(self._items) > self._max:
            self._items = self._items[-self._max :]
        return cp

    def push_files(self, *, scope: str, snapshot_ids: list[str], os_family: str | None = None) -> Checkpoint:
        os_norm = normalize_os(os_family)
        self._seq += 1
        cp = Checkpoint(
            checkpoint_id=f"cp-{self._seq}",
            domain="files",
            scope=scope,
            os_family=os_norm,
            file_snapshot_ids=list(snapshot_ids),
        )
        self._items.append(cp)
        if len(self._items) > self._max:
            self._items = self._items[-self._max :]
        return cp

    def latest(self, domain: str = "", scope: str = "") -> Checkpoint | None:
        for cp in reversed(self._items):
            if domain and cp.domain != domain:
                continue
            if scope and cp.scope != scope:
                continue
            return cp
        return None

    def rollback_plan(self, cp: Checkpoint | None = None) -> dict[str, Any]:
        """Return an OS-appropriate rollback action plan without executing blindly."""
        target = cp or self.latest()
        if target is None:
            return {"ok": False, "reason": "no_checkpoint"}
        if target.domain == "desktop":
            return {
                "ok": True,
                "checkpoint_id": target.checkpoint_id,
                "domain": "desktop",
                "window_id": target.window_id,
                "actions": [
                    {"action": "hotkey", "keys": dismiss_hotkey()},
                    {"action": "hotkey", "keys": list(target.undo_hint)},
                ],
                "note": f"Press Esc then {'+'.join(target.undo_hint)} to revert the last unverified action on '{target.window_title}'.",
            }
        if target.domain == "files":
            return {
                "ok": True,
                "checkpoint_id": target.checkpoint_id,
                "domain": "files",
                "snapshot_ids": list(target.file_snapshot_ids),
                "note": "Restore via cognition.undo.restore(db, snapshot_id).",
            }
        return {"ok": False, "reason": "unsupported_domain"}


@dataclass
class RecoveryState:
    """Per-task failure counter & structured recovery advisor (never infinite-loops)."""
    os_family: str = field(default_factory=lambda: normalize_os(platform.system()))
    counts: dict[str, int] = field(default_factory=dict)
    researched_keys: set[str] = field(default_factory=set)
    checkpoints: CheckpointManager = field(default_factory=CheckpointManager)

    def _key(self, scope: str, signature: str) -> str:
        return f"{str(scope).lower()}::{str(signature).lower()[:80]}"

    def reset(self, scope: str, signature: str = "") -> None:
        if signature:
            self.counts.pop(self._key(scope, signature), None)
        else:
            prefix = f"{str(scope).lower()}::"
            for k in list(self.counts):
                if k.startswith(prefix):
                    self.counts.pop(k, None)

    def record_and_advise(
        self,
        *,
        scope: str,
        signature: str,
        result: dict[str, Any] | None,
        current_modality: str = "visual_coordinate",
        tool_name: str = "",
        args: dict[str, Any] | None = None,
        delta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Classify failure, update streak, and emit a deterministic recovery directive."""
        kind = classify_failure(result, delta=delta)
        if kind == "none":
            self.reset(scope, signature)
            return {"failure_kind": "none", "attempt": 0, "should_escalate": False, "should_research": False, "should_rollback": False}

        key = self._key(scope, signature)
        attempts = self.counts.get(key, 0) + 1
        self.counts[key] = attempts

        irreversible = is_irreversible(tool_name or signature, args)
        escalated_modality = next_modality(current_modality, attempts)
        should_research = (
            attempts >= 2
            and kind in {"no_change", "wrong_target", "not_found", "unknown", "schema_error"}
            and key not in self.researched_keys
            and not irreversible
        )
        if should_research:
            self.researched_keys.add(key)

        should_rollback = attempts >= 2 and not irreversible and kind in {"modal_blocked", "stale_focus", "no_change"}
        should_escalate = irreversible or attempts >= 4 or kind == "permission"

        undo_str = "+".join(undo_hotkey(self.os_family))
        if irreversible:
            guidance = (
                f"STOP — irreversible action ({tool_name or signature}) failed ({kind}). "
                "Do NOT retry automatically; report clearly and confirm with the user."
            )
        elif kind == "modal_blocked":
            guidance = (
                f"Modal/popup blocked the action (attempt {attempts}). "
                "Inspect the dialog with window_state before clicking the parent, or dismiss with Esc."
            )
        elif kind == "rate_limit":
            guidance = "Rate limit / busy response from the selected model or service. Wait briefly before retrying — do NOT spam identical requests."
        elif kind == "permission":
            guidance = "Permission/auth error. Stop retrying and tell the user which permission or credential is missing."
        elif kind == "schema_error":
            guidance = "Pre-flight schema error. Fix the malformed argument names/types directly before retrying."
        elif attempts >= 4:
            guidance = (
                f"Stopped after {attempts} consecutive '{kind}' failures on {scope}. "
                f"Switch approach completely or ask the user (last clean undo shortcut on {self.os_family}: {undo_str})."
            )
        elif should_research:
            guidance = (
                f"Repeated '{kind}' (attempt {attempts}) on {scope}. "
                f"Next modality: {escalated_modality}. Check live docs/shortcuts before trying again."
            )
        else:
            guidance = (
                f"Recovery ({kind}, attempt {attempts}): do NOT repeat the identical call. "
                f"Re-check state and switch modality -> {escalated_modality} (OS undo: {undo_str})."
            )

        err_txt = str((result or {}).get("error") or (result or {}).get("hint") or "")
        return {
            "failure_kind": kind,
            "attempt": attempts,
            "irreversible": irreversible,
            "next_modality": escalated_modality,
            "should_rollback": should_rollback,
            "should_research": should_research,
            "should_escalate": should_escalate,
            "research_query": build_research_query(scope=scope, failure_kind=kind, error_text=err_txt, os_family=self.os_family) if should_research else "",
            "rollback_plan": self.checkpoints.rollback_plan(self.checkpoints.latest(scope=scope)) if should_rollback else None,
            "guidance": guidance,
        }
