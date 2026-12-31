"""Zero-knowledge Credential Vault for AI Browser (AES-256-GCM local store + optional Bitwarden/Vaultwarden `bw` CLI).

Security guarantees:
1. Passwords & TOTP secrets are encrypted at rest with AES-256-GCM (machine-local key file outside the repo,
   overridable via ``AI_BROWSER_VAULT_KEY``).
2. AI models NEVER receive raw passwords or TOTP secrets — ``list_metadata()`` returns only domain, label,
   masked username, and ``has_totp``.
3. Strict origin-binding: ``domain_matches(tab_url, cred_domain)`` ensures a credential saved for ``github.com``
   can ONLY be filled into ``github.com`` or ``*.github.com`` (never ``evil-github.com`` or ``github.com.evil.test``).
4. Optional open-source Bitwarden / Vaultwarden integration: when ``bw`` CLI is installed and ``BW_SESSION`` is set,
   reads credentials directly from your unlocked Bitwarden / self-hosted Vaultwarden vault without copying secrets to disk.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import shutil
import struct
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

DEFAULT_VAULT_DIR = Path(os.environ.get("DESKTOP_HOST_DATA") or Path.home() / ".agentoodle-desktop-host") / "vault"


def normalize_domain(raw: str) -> str:
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    if "://" not in s:
        s = "https://" + s
    try:
        host = (urlparse(s).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def domain_matches(tab_url: str, credential_domain: str) -> bool:
    """Strict origin-binding check preventing cross-site/phishing credential fill."""
    actual = normalize_domain(tab_url)
    want = normalize_domain(credential_domain)
    if not actual or not want:
        return False
    if tab_url.strip().lower().startswith("http://") and want not in {"localhost", "127.0.0.1"}:
        # Refuse filling real-site credentials over plaintext HTTP (MITM protection).
        return False
    return actual == want or actual.endswith("." + want)


def mask_username(username: str) -> str:
    u = str(username or "").strip()
    if not u:
        return ""
    if "@" in u:
        local, domain = u.split("@", 1)
        shown = local[:2] + ("*" * max(1, min(len(local) - 2, 5))) if len(local) > 2 else local[:1] + "*"
        return f"{shown}@{domain}"
    return u[:2] + ("*" * max(1, min(len(u) - 2, 5))) if len(u) > 2 else u[:1] + "*"


def generate_totp(secret_b32: str, *, for_time: float | None = None, digits: int = 6, interval: int = 30) -> str:
    """RFC 6238 TOTP generator (pure stdlib — never exposes the base32 secret to the LLM)."""
    given = str(secret_b32 or "").strip()
    if given.lower().startswith("otpauth://"):                              # as Bitwarden and QR codes give it: the secret and its settings in one address
        query = {k.lower(): v[0] for k, v in parse_qs(urlparse(given).query).items()}
        given, digits, interval = query.get("secret", ""), int(query.get("digits") or digits), int(query.get("period") or interval)
    clean = "".join(ch for ch in given.upper() if ch.isalnum())
    if not clean:
        return ""
    pad = "=" * ((8 - len(clean) % 8) % 8)
    key = base64.b32decode(clean + pad, casefold=True)
    counter = int((for_time if for_time is not None else time.time()) // interval)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def generate_password(length: int = 24) -> str:
    """Generate a high-entropy random password for new accounts."""
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!@#$%^&*-_"
    n = max(16, min(int(length or 24), 64))
    return "".join(secrets.choice(alphabet) for _ in range(n))


@dataclass(frozen=True)
class ResolvedCredential:
    credential_id: str
    domain: str
    label: str
    username: str
    password: str
    totp_secret: str = ""
    source: str = "local_vault"


class BitwardenAdapter:
    """Optional read-only bridge to open-source Bitwarden / self-hosted Vaultwarden via official `bw` CLI."""

    def is_available(self) -> bool:
        return bool(shutil.which("bw") and (os.environ.get("BW_SESSION") or "").strip())

    def _run_bw(self, args: list[str]) -> Any:
        bw = shutil.which("bw")
        sess = (os.environ.get("BW_SESSION") or "").strip()
        if not bw or not sess:
            return None
        env = {**os.environ, "BW_SESSION": sess}
        proc = subprocess.run([bw, *args], capture_output=True, text=True, timeout=15, env=env)
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        return json.loads(proc.stdout)

    def list_items(self, domain: str = "") -> list[dict[str, Any]]:
        if not self.is_available():
            return []
        try:
            items = self._run_bw(["list", "items"]) or []
        except Exception:
            return []
        want = normalize_domain(domain) if domain else ""
        out: list[dict[str, Any]] = []
        for it in items:
            if not isinstance(it, dict) or it.get("type") != 1:  # Login item
                continue
            login = it.get("login") or {}
            uris = [str(u.get("uri") or "") for u in (login.get("uris") or []) if isinstance(u, dict)]
            item_domain = normalize_domain(uris[0]) if uris else ""
            if want and not any(normalize_domain(u) == want or normalize_domain(u).endswith("." + want) for u in uris):
                continue
            out.append({
                "credential_id": f"bw:{it.get('id')}",
                "domain": item_domain,
                "label": str(it.get("name") or item_domain),
                "username_masked": mask_username(str(login.get("username") or "")),
                "has_totp": bool(login.get("totp")),
                "source": "bitwarden",
            })
        return out

    def get_secret(self, bw_id: str) -> ResolvedCredential | None:
        if not self.is_available():
            return None
        try:
            it = self._run_bw(["get", "item", bw_id])
        except Exception:
            return None
        if not isinstance(it, dict) or it.get("type") != 1:
            return None
        login = it.get("login") or {}
        uris = [str(u.get("uri") or "") for u in (login.get("uris") or []) if isinstance(u, dict)]
        domain = normalize_domain(uris[0]) if uris else ""
        return ResolvedCredential(
            credential_id=f"bw:{bw_id}",
            domain=domain,
            label=str(it.get("name") or domain),
            username=str(login.get("username") or ""),
            password=str(login.get("password") or ""),
            totp_secret=str(login.get("totp") or ""),
            source="bitwarden",
        )


class CredentialVault:
    """AES-256-GCM encrypted local credential store with optional Bitwarden/Vaultwarden backend."""

    def __init__(self, vault_dir: Path | None = None) -> None:
        self.vault_dir = vault_dir or DEFAULT_VAULT_DIR
        self.store_path = self.vault_dir / "credentials.enc"
        self.key_path = self.vault_dir / "vault.key"
        self.bitwarden = BitwardenAdapter()

    def _load_or_create_key(self) -> bytes:
        env_key = (os.environ.get("AI_BROWSER_VAULT_KEY") or "").strip()
        if env_key:
            return hashlib.sha256(env_key.encode("utf-8")).digest()
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        if self.key_path.is_file():
            raw = base64.b64decode(self.key_path.read_text(encoding="utf-8").strip())
            if len(raw) == 32:
                return raw
        if self.store_path.is_file():                                       # a new key would lock everything saved away for good
            raise RuntimeError(f"The key of the password store ({self.key_path}) is missing or damaged. The saved logins are untouched; put the key file back, or delete {self.store_path} to start anew.")
        key = AESGCM.generate_key(bit_length=256)
        self.key_path.write_text(base64.b64encode(key).decode("ascii"), encoding="utf-8")
        try:
            os.chmod(self.key_path, 0o600)
        except OSError:
            pass
        return key

    def _read_all(self) -> dict[str, dict[str, Any]]:
        if not self.store_path.is_file():
            return {}
        blob = base64.b64decode(self.store_path.read_bytes().strip())
        nonce, ct = blob[:12], blob[12:]
        aes = AESGCM(self._load_or_create_key())
        plain = aes.decrypt(nonce, ct, None)
        data = json.loads(plain.decode("utf-8"))
        return data if isinstance(data, dict) else {}

    def _write_all(self, entries: dict[str, dict[str, Any]]) -> None:
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        aes = AESGCM(self._load_or_create_key())
        nonce = os.urandom(12)
        plain = json.dumps(entries, ensure_ascii=False).encode("utf-8")
        ct = aes.encrypt(nonce, plain, None)
        tmp = self.store_path.with_suffix(".tmp")
        tmp.write_bytes(base64.b64encode(nonce + ct))
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self.store_path)

    def save(
        self,
        *,
        domain: str,
        username: str,
        password: str,
        label: str = "",
        totp_secret: str = "",
        credential_id: str = "",
    ) -> dict[str, Any]:
        """Save or update an encrypted login entry. Returns ONLY redacted metadata."""
        norm = normalize_domain(domain)
        if not norm:
            raise ValueError("A valid website domain (e.g. github.com or blinkit.com) is required.")
        if not username:
            raise ValueError("Username or email is required.")
        if not password:
            raise ValueError("Password is required.")
        entries = self._read_all()
        cid = (credential_id or "").strip() or f"cred_{secrets.token_hex(6)}"
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        entries[cid] = {
            "credential_id": cid,
            "domain": norm,
            "label": (label or norm).strip()[:100],
            "username": username.strip(),
            "password": password,
            "totp_secret": totp_secret.strip(),
            "updated_at": now,
        }
        self._write_all(entries)
        return {
            "credential_id": cid,
            "domain": norm,
            "label": entries[cid]["label"],
            "username_masked": mask_username(username),
            "has_totp": bool(totp_secret.strip()),
            "source": "local_vault",
            "updated_at": now,
        }

    def delete(self, credential_id: str) -> bool:
        cid = str(credential_id or "").strip()
        entries = self._read_all()
        if cid not in entries:
            return False
        entries.pop(cid, None)
        self._write_all(entries)
        return True

    def list_metadata(self, domain: str = "") -> list[dict[str, Any]]:
        """List ONLY safe metadata (NEVER returns raw passwords or TOTP secrets)."""
        want = normalize_domain(domain) if domain else ""
        out: list[dict[str, Any]] = []
        # 1. Bitwarden / Vaultwarden entries first if unlocked
        out.extend(self.bitwarden.list_items(domain=want))
        # 2. Local AES-256-GCM encrypted entries
        for cid, it in self._read_all().items():
            dom = str(it.get("domain") or "")
            if want and not (dom == want or dom.endswith("." + want) or want.endswith("." + dom)):
                continue
            out.append({
                "credential_id": cid,
                "domain": dom,
                "label": str(it.get("label") or dom),
                "username_masked": mask_username(str(it.get("username") or "")),
                "has_totp": bool(it.get("totp_secret")),
                "source": "local_vault",
                "updated_at": str(it.get("updated_at") or ""),
            })
        return out

    def resolve(self, credential_id: str) -> ResolvedCredential | None:
        """INTERNAL HOST-ONLY helper — NEVER return this object from an MCP tool or API route."""
        cid = str(credential_id or "").strip()
        if cid.startswith("bw:"):
            return self.bitwarden.get_secret(cid[3:])
        it = self._read_all().get(cid)
        if not isinstance(it, dict):
            return None
        return ResolvedCredential(
            credential_id=cid,
            domain=str(it.get("domain") or ""),
            label=str(it.get("label") or ""),
            username=str(it.get("username") or ""),
            password=str(it.get("password") or ""),
            totp_secret=str(it.get("totp_secret") or ""),
            source="local_vault",
        )

    def status(self) -> dict[str, Any]:
        local_count = len(self._read_all())
        bw_ready = self.bitwarden.is_available()
        return {
            "encryption": "AES-256-GCM",
            "local_vault_path": str(self.store_path),
            "local_count": local_count,
            "bitwarden_cli_installed": shutil.which("bw") is not None,
            "bitwarden_unlocked": bw_ready,
            "backend": "bitwarden+local" if bw_ready else "local_aes256_gcm",
        }


_GLOBAL_VAULT: CredentialVault | None = None


def get_credential_vault() -> CredentialVault:
    global _GLOBAL_VAULT
    if _GLOBAL_VAULT is None:
        _GLOBAL_VAULT = CredentialVault()
    return _GLOBAL_VAULT
