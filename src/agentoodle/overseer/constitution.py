"""OWNER_CONSTITUTION.md: load, verify the owner signature, compile into Guardian policy data, amend safely.

Signature = HMAC-SHA256(owner_key, file bytes), stored as data/overseer/OWNER_CONSTITUTION.md.sig.
Missing / wrong signature ⇒ constitution_ok = False ⇒ the Guardian allows observe-only actions.
Amendments that LOOSEN class D are parked for `cooling_off_hours` before they apply."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from agentoodle.overseer.policy import CATALOGUE
from agentoodle.overseer.settings import data_dir, get_overseer_settings, owner_key

_BLOCK = re.compile(r"```json\s*(\{.*?\})\s*```", re.S)


def path() -> Path:
    return Path(get_overseer_settings().constitution_path)


def _sig_path() -> Path:
    from agentoodle.overseer.settings import data_dir
    return data_dir() / "OWNER_CONSTITUTION.md.sig"


def _pending_path() -> Path:
    return data_dir() / "constitution.pending.json"


def sign_bytes(raw: bytes) -> str:
    return hmac.new(owner_key(), raw, hashlib.sha256).hexdigest()


def parse(text: str) -> dict[str, Any]:
    m = _BLOCK.search(text)
    if not m:
        raise ValueError("constitution has no ```json policy block")
    data = json.loads(m.group(1))
    if not isinstance(data, dict):
        raise ValueError("policy block must be a JSON object")
    return data


def load() -> dict[str, Any]:
    """Returns {ok, policy, text, version_hash, reason}. Applies a due pending amendment first."""
    _apply_due_amendment()
    p = path()
    if not p.exists():
        return {"ok": False, "policy": {}, "text": "", "version_hash": "", "reason": "constitution file missing"}
    raw = p.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    try:
        policy = parse(text)
    except (ValueError, json.JSONDecodeError) as exc:
        return {"ok": False, "policy": {}, "text": text, "version_hash": "", "reason": f"unparseable: {exc}"}
    sig = _sig_path().read_text(encoding="utf-8").strip() if _sig_path().exists() else ""
    ok = bool(sig) and hmac.compare_digest(sig, sign_bytes(raw))
    return {"ok": ok, "policy": policy, "text": text, "version_hash": hashlib.sha256(raw).hexdigest()[:16],
            "reason": "" if ok else ("not signed by the owner yet" if not sig else "signature does not match (edited without re-signing)")}


def sign_current() -> dict[str, Any]:
    raw = path().read_bytes()
    parse(raw.decode("utf-8"))            # refuse to sign something the Guardian could not parse
    _sig_path().write_text(sign_bytes(raw), encoding="utf-8")
    return load()


def loosens_class_d(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    out = []
    for action, (cls, _, _) in CATALOGUE.items():
        if cls != "D":
            continue
        was_locked = (old.get("classes") or {}).get(action, "D") == "D" and action not in (old.get("amended_from_d") or [])
        now_locked = (new.get("classes") or {}).get(action, "D") == "D" and action not in (new.get("amended_from_d") or [])
        if was_locked and not now_locked:
            out.append(action)
    return out


def amend(new_text: str) -> dict[str, Any]:
    """Owner-only (the API checks the owner session). Tightening applies now; loosening class D waits."""
    new_policy = parse(new_text)
    current = load()
    loosened = loosens_class_d(current.get("policy") or {}, new_policy)
    _archive(current.get("text") or "")
    if loosened:
        hours = int((current.get("policy") or {}).get("cooling_off_hours", 24))
        effective = datetime.now(timezone.utc) + timedelta(hours=hours)
        _pending_path().write_text(json.dumps({"text": new_text, "effective_at": effective.isoformat(), "loosens": loosened}),
                                   encoding="utf-8")
        return {"status": "pending", "effective_at": effective.isoformat(), "loosens": loosened}
    raw = new_text.encode("utf-8")
    path().write_bytes(raw)
    _sig_path().write_text(sign_bytes(raw), encoding="utf-8")
    return {"status": "applied", "version_hash": hashlib.sha256(raw).hexdigest()[:16]}


def pending() -> dict[str, Any] | None:
    p = _pending_path()
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def cancel_pending() -> None:
    _pending_path().unlink(missing_ok=True)


def _apply_due_amendment() -> None:
    pend = pending()
    if not pend:
        return
    if datetime.fromisoformat(pend["effective_at"]) <= datetime.now(timezone.utc):
        raw = pend["text"].encode("utf-8")
        _archive(path().read_text(encoding="utf-8") if path().exists() else "")
        path().write_bytes(raw)
        _sig_path().write_text(sign_bytes(raw), encoding="utf-8")
        _pending_path().unlink(missing_ok=True)


def _archive(text: str) -> None:
    if not text:
        return
    d = data_dir() / "constitution-history"
    d.mkdir(exist_ok=True)
    (d / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}.md").write_text(text, encoding="utf-8")


def history() -> list[dict[str, str]]:
    d = data_dir() / "constitution-history"
    if not d.exists():
        return []
    return [{"version": f.stem, "text": f.read_text(encoding="utf-8")} for f in sorted(d.glob("*.md"), reverse=True)[:50]]
