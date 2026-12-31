"""Owner sign-in for the Control Center. Approvals, policy edits, constitution signing, vault access and clearing the
kill switch all require an owner session — an API key alone is not enough.

Passphrase: set once (first sign-in sets it), stored as scrypt hash in OVERSEER_DATA_DIR/owner.pass.
Session token: "<id>.<hmac(owner_key, id)>", sent as header X-Owner-Session. Sessions live in the DB and can be revoked."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.overseer.models import OwnerSession
from agentoodle.overseer.settings import data_dir, get_overseer_settings, owner_key


def _pass_file():
    d = data_dir() / "secrets"
    d.mkdir(parents=True, exist_ok=True)
    return d / "owner.pass"


def passphrase_set() -> bool:
    return _pass_file().exists() or bool(os.environ.get("OVERSEER_OWNER_PASSPHRASE"))


def _hash(passphrase: str, salt: bytes) -> bytes:
    return hashlib.scrypt(passphrase.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


def set_passphrase(passphrase: str) -> None:
    if len(passphrase) < 10:
        raise ValueError("use at least 10 characters")
    salt = secrets.token_bytes(16)
    _pass_file().write_text(json.dumps({"salt": base64.b64encode(salt).decode(), "hash": base64.b64encode(_hash(passphrase, salt)).decode()}),
                            encoding="utf-8")
    try:
        os.chmod(_pass_file(), 0o600)
    except OSError:
        pass


def check_passphrase(passphrase: str) -> bool:
    env = os.environ.get("OVERSEER_OWNER_PASSPHRASE")
    if not _pass_file().exists() and env:
        return hmac.compare_digest(passphrase, env)
    if not _pass_file().exists():
        return False
    data = json.loads(_pass_file().read_text(encoding="utf-8"))
    return hmac.compare_digest(_hash(passphrase, base64.b64decode(data["salt"])), base64.b64decode(data["hash"]))


def _mac(sid: str) -> str:
    return hmac.new(owner_key(), f"session:{sid}".encode(), hashlib.sha256).hexdigest()[:32]


def create_session(db: Session) -> tuple[str, datetime]:
    sid = secrets.token_hex(16)
    expires = datetime.now(timezone.utc) + timedelta(hours=get_overseer_settings().session_hours)
    db.add(OwnerSession(id=sid, expires_at=expires))
    db.commit()
    return f"{sid}.{_mac(sid)}", expires


def session_from_token(db: Session, token: str | None) -> OwnerSession | None:
    if not token or "." not in token:
        return None
    sid, mac = token.split(".", 1)
    if not hmac.compare_digest(mac, _mac(sid)):
        return None
    row = db.get(OwnerSession, sid)
    if not row or row.revoked:
        return None
    exp = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
    return row if exp > datetime.now(timezone.utc) else None


def signed_in(x_owner_session: str | None = Header(default=None), db: Session = Depends(get_db)) -> bool:
    """For a page that shows more to the owner than to whoever has it open."""
    return session_from_token(db, x_owner_session) is not None


def require_owner(x_owner_session: str | None = Header(default=None), db: Session = Depends(get_db)) -> OwnerSession:
    row = session_from_token(db, x_owner_session)
    if row is None:
        raise HTTPException(status_code=401, detail="Owner sign-in required (Control Center)")
    return row
