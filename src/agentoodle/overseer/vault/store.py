"""Vault database, models and encryption."""
from __future__ import annotations

import base64
import json
import os
import secrets
import uuid
from datetime import datetime
from functools import lru_cache
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import Boolean, DateTime, Float, Index, Integer, JSON, LargeBinary, String, Text, Uuid, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from agentoodle.overseer.settings import data_dir
from agentoodle.timeutil import now as _now

# Legacy only (memories stored before the Memory Intelligence Engine). New knowledge is organised into DYNAMIC
# domains discovered from the information itself (see memory_engine.py) — there are no predefined categories.
CATEGORIES = ["identity", "preferences", "behaviour", "communication", "goals", "decisions", "knowledge", "projects",
              "productivity", "relationships", "personal"]
DOMAIN_CATEGORY = "domain"   # OwnerMemory.category value for engine-organised memories
PERMISSIONS = ["observe", "remember", "analyse", "infer", "share", "act"]
MEMORY_TYPES = ["explicit", "observation", "inference", "temporary", "outdated"]


class VaultBase(DeclarativeBase):
    pass


class OwnerMemory(VaultBase):
    __tablename__ = "owner_memories"
    __table_args__ = (Index("ix_owner_memories_cat_status", "category", "status"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    category: Mapped[str] = mapped_column(String(24))
    memory_type: Mapped[str] = mapped_column(String(16))
    statement_enc: Mapped[bytes] = mapped_column(LargeBinary)
    evidence_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    source: Mapped[str] = mapped_column(String(40))            # owner | conversation | behaviour | outcome
    first_observed: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_confirmed: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active")   # active | needs_confirmation | superseded | revoked
    owner_consent: Mapped[bool] = mapped_column(Boolean, default=False)
    embedding: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)
    domain_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True, index=True)
    at_hand: Mapped[bool] = mapped_column(Boolean, default=False)       # the person let it stand in front of every agent
    memory: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)   # rows of the catalogue (evomind/catalogue.py)


class OwnerMemoryEdge(VaultBase):
    __tablename__ = "owner_memory_edges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    src: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    dst: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    relation: Mapped[str] = mapped_column(String(40))      # supports | contradicts | about_project | supersedes


class OwnerConsent(VaultBase):
    __tablename__ = "owner_consents"

    category: Mapped[str] = mapped_column(String(24), primary_key=True)
    observe: Mapped[bool] = mapped_column(Boolean, default=False)
    remember: Mapped[bool] = mapped_column(Boolean, default=True)     # explicit facts only by default (see service)
    analyse: Mapped[bool] = mapped_column(Boolean, default=False)
    infer: Mapped[bool] = mapped_column(Boolean, default=False)
    share: Mapped[bool] = mapped_column(Boolean, default=False)
    act: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class ContextSlice(VaultBase):
    __tablename__ = "context_slices"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    task_id: Mapped[str] = mapped_column(String(64), index=True)
    purpose: Mapped[str] = mapped_column(Text)
    categories: Mapped[list[str]] = mapped_column(JSON, default=list)
    memory_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    content_enc: Mapped[bytes] = mapped_column(LargeBinary)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class VaultAccess(VaultBase):
    __tablename__ = "vault_access_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    who: Mapped[str] = mapped_column(String(60))
    action: Mapped[str] = mapped_column(String(40))
    category: Mapped[str | None] = mapped_column(String(24), nullable=True)
    memory_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    detail: Mapped[str] = mapped_column(Text, default="")


class VaultKey(VaultBase):
    __tablename__ = "vault_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    wrapped_dek: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    destroyed: Mapped[bool] = mapped_column(Boolean, default=False)


# =========================================================================================== Memory Intelligence Engine
# Three separate concepts:
#   Memory Domain   – logical organisation of knowledge (discovered, evolving hypothesis)   → MemoryDomain
#   Memory Type     – nature of the information (explicit / observation / inference / temporary / outdated) → OwnerMemory.memory_type
#   Storage Backend – where it physically lives (memory_storage.py; PostgreSQL by default)  → never per domain
class MemoryDomain(VaultBase):
    __tablename__ = "memory_domains"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name_enc: Mapped[bytes] = mapped_column(LargeBinary)            # names can reveal private things → encrypted
    description_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="active")   # active | pending_authorization | archived | merged | split
    sensitive: Mapped[bool] = mapped_column(Boolean, default=False)
    authorized: Mapped[bool] = mapped_column(Boolean, default=True)   # sensitive domains start False: hold, never expose
    permissions: Mapped[dict] = mapped_column(JSON, default=dict)     # observe/remember/analyse/infer/share/act
    centroid: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)     # how sure we are this domain is a real grouping
    version: Mapped[int] = mapped_column(Integer, default=1)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)   # merged into / split from
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)
    last_activity: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MemoryEntity(VaultBase):
    __tablename__ = "memory_entities"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name_enc: Mapped[bytes] = mapped_column(LargeBinary)
    name_key: Mapped[str] = mapped_column(String(64), index=True)   # keyed hash of the normalised name (match without decrypting)
    kind: Mapped[str] = mapped_column(String(60), default="")       # discovered, free text (company, person, technology…)
    embedding: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)
    mentions: Mapped[int] = mapped_column(Integer, default=1)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MemoryMention(VaultBase):
    __tablename__ = "memory_mentions"

    memory_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    entity_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, index=True)


class MemoryRelation(VaultBase):
    __tablename__ = "memory_relations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    src_entity: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    dst_entity: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    relation_enc: Mapped[bytes] = mapped_column(LargeBinary)
    domain_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True, index=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.6)
    provenance: Mapped[list[str]] = mapped_column(JSON, default=list)    # memory ids that support it
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DomainLink(VaultBase):
    __tablename__ = "memory_domain_links"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    domain_a: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    domain_b: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    strength: Mapped[float] = mapped_column(Float, default=0.0)
    reason: Mapped[str] = mapped_column(Text, default="")


class DomainEvent(VaultBase):
    """Provenance + history for every structural change (append-only)."""
    __tablename__ = "memory_domain_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    action: Mapped[str] = mapped_column(String(24))   # discover|create|update|merge|split|connect|archive|reclassify|authorize|rename|permissions
    domain_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    memory_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    actor: Mapped[str] = mapped_column(String(40), default="engine")
    detail_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)   # reasons can quote private content
    confidence: Mapped[float] = mapped_column(Float, default=0.5)


class WorldFact(VaultBase):
    """What the Overseer knows about the WORLD (not about the owner): built daily from news and market feeds.
    One active fact per subject; a newer fact on the same subject supersedes the old one (history is kept)."""
    __tablename__ = "world_facts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    subject: Mapped[str] = mapped_column(String(160), index=True)          # normalized, e.g. "usd/inr exchange rate"
    statement_enc: Mapped[bytes] = mapped_column(LargeBinary)
    area: Mapped[str] = mapped_column(String(80), default="")
    level: Mapped[str] = mapped_column(String(4), default="L8")
    sources: Mapped[list[str]] = mapped_column(JSON, default=list)          # feed URLs (untrusted origin)
    status: Mapped[str] = mapped_column(String(16), default="active")      # active | superseded | expired
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)
    expires: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class VaultState(VaultBase):
    """Small encrypted working state of the Overseer's own analyses (e.g. coverage labels and snapshots). Kept in the
    vault, not in files: the Brain's data folder is read-only, and this can mention private things."""
    __tablename__ = "vault_state"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_enc: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class KnowledgeLink(VaultBase):
    """A connection the Overseer found between pieces of knowledge: a world fact/headline touching an owner fact
    (world_link), two things that cannot both be true (contradiction), or one thing causing another (causal).
    a/b point at owner memories ("memory"), world facts ("world"), news items ("news") or agent outputs ("task")."""
    __tablename__ = "knowledge_links"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(20), index=True)             # world_link | contradiction | causal
    a_type: Mapped[str] = mapped_column(String(12))
    a_id: Mapped[str] = mapped_column(String(64), index=True)
    b_type: Mapped[str] = mapped_column(String(12))
    b_id: Mapped[str] = mapped_column(String(64), index=True)
    note_enc: Mapped[bytes] = mapped_column(LargeBinary)                   # why they are linked (may be private)
    score: Mapped[float] = mapped_column(Float, default=0.5)               # strength / confidence
    status: Mapped[str] = mapped_column(String(16), default="open")        # open | confirmed | dismissed | resolved
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)     # method, second opinion (no private text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Prediction(VaultBase):
    """A forecast the Overseer made, checked afterwards so it can measure how well calibrated it is."""
    __tablename__ = "predictions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    statement_enc: Mapped[bytes] = mapped_column(LargeBinary)
    basis_enc: Mapped[bytes] = mapped_column(LargeBinary)                  # why it expects this
    probability: Mapped[float] = mapped_column(Float)                      # as stated when made (0..1)
    check: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)      # how to resolve: market threshold or judge
    resolve_by: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    status: Mapped[str] = mapped_column(String(12), default="open")        # open | true | false | unknown
    resolution_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)     # area, second opinion
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


def state_get(db: Session, key: str, default: Any = None) -> Any:
    row = db.get(VaultState, key)
    return decrypt(db, row.value_enc) if row is not None else default


def state_put(db: Session, key: str, value: Any) -> None:
    row = db.get(VaultState, key)
    if row is None:
        db.add(VaultState(key=key, value_enc=encrypt(db, value)))
    else:
        row.value_enc = encrypt(db, value)


# ------------------------------------------------------------------------------------------- engine
def vault_url() -> str:
    explicit = os.environ.get("OWNER_VAULT_URL")
    if explicit:
        return explicit
    main = os.environ.get("DATABASE_URL", "")
    if main.startswith("postgresql"):
        return make_url(main).set(database="owner_vault").render_as_string(hide_password=False)
    return f"sqlite:///{(data_dir() / 'owner_vault.db').as_posix()}"


def _ensure_database(url: str) -> None:
    u = make_url(url)
    if not u.drivername.startswith("postgresql"):
        return
    admin = create_engine(u.set(database="postgres"), isolation_level="AUTOCOMMIT", future=True)
    with admin.connect() as c:
        if not c.execute(text("SELECT 1 FROM pg_database WHERE datname=:n"), {"n": u.database}).scalar():
            c.execute(text(f'CREATE DATABASE "{u.database}"'))
    admin.dispose()


@lru_cache
def _sessionmaker():
    url = vault_url()
    _ensure_database(url)
    kw: dict[str, Any] = {"future": True, "pool_pre_ping": True}
    if url.startswith("sqlite"):
        kw["connect_args"] = {"check_same_thread": False}
    eng = create_engine(url, **kw)
    from agentoodle.evomind import personal  # noqa: F401  (its tables; whoever opens the vault first makes all of them)
    from agentoodle.perception import gather  # noqa: F401

    VaultBase.metadata.create_all(eng)
    _migrate(eng)
    return sessionmaker(bind=eng, expire_on_commit=False, class_=Session)


def _migrate(eng) -> None:
    """Additive columns for vaults created before the Memory Intelligence Engine."""
    from sqlalchemy import inspect
    cols = {c["name"] for c in inspect(eng).get_columns("owner_memories")}
    if "domain_id" not in cols:
        typ = "UUID" if eng.dialect.name == "postgresql" else "CHAR(32)"
        with eng.begin() as con:
            con.execute(text(f"ALTER TABLE owner_memories ADD COLUMN domain_id {typ}"))
    if "at_hand" not in cols:
        with eng.begin() as con:
            con.execute(text("ALTER TABLE owner_memories ADD COLUMN at_hand BOOLEAN NOT NULL DEFAULT FALSE"))
    if "memory" not in cols:
        with eng.begin() as con:
            con.execute(text("ALTER TABLE owner_memories ADD COLUMN memory JSON"))


def vault_session() -> Session:
    return _sessionmaker()()


# ------------------------------------------------------------------------------------------- crypto
def _kek() -> bytes:
    env = os.environ.get("OVERSEER_VAULT_KEK", "").strip()
    if env:
        return base64.urlsafe_b64decode(env + "=" * (-len(env) % 4))
    p = data_dir() / "vault.kek"
    if not p.exists():
        if _in_use():                                      # a new key would lock everything out that is there: this program simply does not have the right one
            raise VaultLocked("this program has no access to the vault's key (data/overseer/vault.kek)")
        p.write_text(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(), encoding="utf-8")
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
    return base64.urlsafe_b64decode(p.read_text(encoding="utf-8").strip())


def _in_use() -> bool:
    try:
        with _sessionmaker()() as db:
            return db.get(VaultKey, 1) is not None
    except Exception as exc:  # noqa: BLE001 - whoever cannot even ask makes no key
        raise VaultLocked(f"the vault could not be asked: {type(exc).__name__}") from exc


def recovery_key() -> str:
    return base64.urlsafe_b64encode(_kek()).decode()


class VaultLocked(RuntimeError):
    pass


def _dek(db: Session) -> bytes:
    row = db.get(VaultKey, 1)
    kek = AESGCM(_kek())
    if row is None:
        dek = secrets.token_bytes(32)
        nonce = secrets.token_bytes(12)
        db.add(VaultKey(id=1, wrapped_dek=nonce + kek.encrypt(nonce, dek, b"owner-vault-dek")))
        db.commit()
        return dek
    if row.destroyed:
        raise VaultLocked("the vault key was destroyed (delete-all); old data is unreadable")
    try:
        return kek.decrypt(row.wrapped_dek[:12], row.wrapped_dek[12:], b"owner-vault-dek")
    except Exception as exc:  # noqa: BLE001
        raise VaultLocked("wrong key-encryption key (OVERSEER_VAULT_KEK / vault.kek)") from exc


def encrypt(db: Session, value: Any) -> bytes:
    raw = json.dumps(value, default=str).encode()
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(_dek(db)).encrypt(nonce, raw, None)


def decrypt(db: Session, blob: bytes | None) -> Any:
    if not blob:
        return None
    return json.loads(AESGCM(_dek(db)).decrypt(blob[:12], blob[12:], None))


def blind_key(db: Session, value: str) -> str:
    """Keyed hash of a normalised string (entity names): equality matching without storing or decrypting plaintext."""
    import hashlib
    import hmac
    norm = " ".join(value.lower().split())
    return hmac.new(_dek(db), norm.encode(), hashlib.sha256).hexdigest()
