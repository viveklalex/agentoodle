"""Overseer settings from the environment (kept apart from agentoodle.config so the Overseer can evolve on its own).

Secrets never get defaults that work in production: if a key is not set, one is generated once into
OVERSEER_DATA_DIR (a host-mounted folder) with owner-only permissions."""
from __future__ import annotations

import os
import secrets
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class OverseerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OVERSEER_", env_file=".env", extra="ignore")

    data_dir: str = "./data/overseer"
    # Where the host-side kill flag lives. The host agent writes it; containers see it through the ./data mount.
    kill_flag: str = "./data/overseer/KILL"
    guardian_url: str | None = None          # http://guardian:8010 in compose; empty = in-process (dev)
    gateway_url: str | None = None           # http://gateway:8020 in compose
    opa_url: str | None = None               # http://opa:8181 — when set, OPA must ALSO allow (deny wins)
    model: str | None = None                 # Brain model; default = platform model
    critic_model: str | None = None          # devil's advocate model; default = same model, different prompt
    heartbeat_minutes: int = 15
    observe_seconds: int = 5
    verdict_ttl_seconds: int = 60
    approval_ttl_minutes: int = 15
    session_hours: int = 12
    l2_actions_per_hour: int = 20
    llm_calls_per_hour: int = 60
    stuck_minutes: int = 10
    briefing_hour_local: int = 8
    timezone: str = "Asia/Kolkata"
    constitution_path: str = "./OWNER_CONSTITUTION.md"
    ingest_token: str | None = None          # host collector → API token (defaults to DESKTOP_HOST_TOKEN)
    world_poll_minutes: int = 15


@lru_cache
def get_overseer_settings() -> OverseerSettings:
    return OverseerSettings()


def data_dir() -> Path:
    p = Path(get_overseer_settings().data_dir)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _secret_file(name: str, env: str, nbytes: int = 32) -> bytes:
    value = os.environ.get(env, "").strip()
    if value:
        return value.encode()
    # Secrets live in data/overseer/secrets/. The Brain container gets an EMPTY tmpfs there, so it can never read
    # the Guardian signing key, the owner key or the passphrase hash (it cannot forge verdicts or approvals).
    sdir = data_dir() / "secrets"
    sdir.mkdir(parents=True, exist_ok=True)
    path = sdir / name
    if not path.exists() and os.environ.get("OVERSEER_ROLE") == "brain":
        raise RuntimeError(f"secret {name} is not available to the Brain (by design)")
    if not path.exists():
        path.write_text(secrets.token_hex(nbytes), encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path.read_text(encoding="utf-8").strip().encode()


def guardian_key() -> bytes:
    """Signs verdicts. Shared only by Guardian and Gateway (never given to the Brain container in compose)."""
    return _secret_file("guardian.key", "OVERSEER_GUARDIAN_KEY")


def owner_key() -> bytes:
    """Signs the constitution, policy versions and owner sessions/approvals."""
    return _secret_file("owner.key", "OVERSEER_OWNER_KEY")


def ingest_token() -> str:
    s = get_overseer_settings()
    return s.ingest_token or os.environ.get("DESKTOP_HOST_TOKEN", "") or _secret_file("ingest.token", "OVERSEER_INGEST_TOKEN").decode()
