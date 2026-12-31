"""Personal memory: what is about the person lies encrypted in the vault, a database of its own, and this is the one way to it (docs/evomind-unified-memory-plan.md, part 3 A and 10.2).

Each record has a key of its own, and that key is locked with the master key, which is not in the database. Every version stays. A record is a whole thing the platform keeps by name
(the profile, what was learned about the person, a memory document, their position); the single facts are the vault's own rows (overseer/vault). `entries` shows all of it in the one form.

`held` gives a record to change together with the work of a session: it is kept when that session commits, and forgotten when it rolls back."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Integer, LargeBinary, String, event, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from agentoodle.evomind.seal import opened, sealed
from agentoodle.overseer.vault.store import VaultBase, vault_session
from agentoodle.timeutil import aware, now

logger = logging.getLogger("agentoodle.memory")
PROFILE, LEARNED, POSITION, TASTE, DOCUMENT = "user_profile", "owner_learned", "owner_position", "app_watch_taste", "document:"


class PersonalRecord(VaultBase):
    __tablename__ = "personal_records"

    name: Mapped[str] = mapped_column(String(200), primary_key=True)
    privacy: Mapped[str] = mapped_column(String(20), default="personal")
    body: Mapped[bytes] = mapped_column(LargeBinary)
    version: Mapped[int] = mapped_column(Integer, default=1)
    made_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    gone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)      # forgotten; its history stays until it is erased


class PersonalVersion(VaultBase):
    """What stood there before."""
    __tablename__ = "personal_versions"

    name: Mapped[str] = mapped_column(String(200), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    body: Mapped[bytes] = mapped_column(LargeBinary)
    until: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


def _tied(db: Session) -> Session:
    """The session of the vault that lives and ends with this transaction of the other database."""
    if (vault := db.info.get("vault")) is None:
        db.connection()                                    # a transaction there has to be, else nothing would end this one
        vault = db.info["vault"] = vault_session()
    return vault


@event.listens_for(Session, "after_commit")
def _kept(db: Session) -> None:
    if not db.in_nested_transaction() and (vault := db.info.pop("vault", None)) is not None:
        with vault:
            vault.commit()


@event.listens_for(Session, "after_transaction_end")
def _lost(db: Session, transaction: Any) -> None:
    """Rolled back, or closed without a word."""
    if transaction.parent is None and (vault := db.info.pop("vault", None)) is not None:
        vault.close()


class Held:
    """One record, locked until the session it was asked with is over."""

    def __init__(self, vault: Session, name: str, privacy: str) -> None:
        self._vault, self._name, self._privacy = vault, name, privacy
        self._row = vault.get(PersonalRecord, name, with_for_update=True, populate_existing=True)

    @property
    def value(self) -> Any:
        return opened(self._row.body) if self._row is not None and self._row.gone_at is None else {}

    @value.setter
    def value(self, value: Any) -> None:
        if self._row is None:
            self._row = PersonalRecord(name=self._name, privacy=self._privacy, body=sealed(value))
            self._vault.add(self._row)
        else:
            self._vault.merge(PersonalVersion(name=self._name, version=self._row.version, body=self._row.body, until=now()))
            self._row.body, self._row.version, self._row.changed_at, self._row.gone_at = sealed(value), self._row.version + 1, now(), None
        self._vault.flush()

    @property
    def version(self) -> int:
        return self._row.version if self._row is not None else 0

    def forget(self) -> None:
        if self._row is not None:
            self._row.gone_at = now()
            self._vault.flush()


def held(db: Session, name: str, privacy: str = "personal") -> Held:
    return Held(_tied(db), name, privacy)


def get(name: str, db: Session | None = None) -> Any:
    """A record as it stands; {} when there is none. With `db` also what this session changed and has not kept yet."""
    if db is not None and db.info.get("vault") is not None:
        row = db.info["vault"].get(PersonalRecord, name)
        return opened(row.body) if row is not None and row.gone_at is None else {}
    with vault_session() as vault:
        row = vault.get(PersonalRecord, name)
        return opened(row.body) if row is not None and row.gone_at is None else {}


def read(name: str, db: Session | None = None) -> dict[str, Any]:
    """As `get`, for what is only good to know: when the vault is locked or away the work goes on without it, and it is said."""
    try:
        got = get(name, db)
        return got if isinstance(got, dict) else {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("%s could not be read from the vault: %s: %s", name, type(exc).__name__, str(exc)[:200])
        return {}


def only_the_last(name: str) -> None:
    with vault_session() as vault:
        for row in vault.scalars(select(PersonalVersion).where(PersonalVersion.name == name)):
            vault.delete(row)
        vault.commit()


def documents() -> dict[str, dict[str, Any]]:
    """The memory documents, whole, by name."""
    with vault_session() as vault:
        rows = list(vault.scalars(select(PersonalRecord).where(PersonalRecord.name.like(f"{DOCUMENT}%"), PersonalRecord.gone_at.is_(None)).order_by(PersonalRecord.name)))
        return {r.name.removeprefix(DOCUMENT): {**opened(r.body), "version": r.version} for r in rows}


def erase(name: str) -> None:
    """For good, with every version of it."""
    with vault_session() as vault:
        for row in [*vault.scalars(select(PersonalVersion).where(PersonalVersion.name == name)), *vault.scalars(select(PersonalRecord).where(PersonalRecord.name == name))]:
            vault.delete(row)
        vault.commit()


def entries(who: str = "owner", private: bool = True) -> list[dict[str, Any]]:
    """Everything personal in the one form: the profile, what was learned, the facts of the vault and the documents. For the person's own page and for whoever may read it.
    Without `private` the vault's facts, the documents and what is highly sensitive are not even opened."""
    from agentoodle.agents.owner_model import note_status
    from agentoodle.overseer.vault import service
    from agentoodle.overseer.vault.store import OwnerMemory, decrypt

    out: list[dict[str, Any]] = []

    def add(ident: str, text: str, memory: list[str], origin: str, told_by: str, at: Any, status: str = "active", confidence: float = 1.0, privacy: str = "personal", **more: Any) -> None:
        out.append({"id": ident, "text": text, "domain": "personal", "memory": memory, "origin": origin, "told_by": told_by, "at": at if isinstance(at, str) else aware(at).isoformat() if at else None,
                    "status": status, "confidence": confidence, "privacy": privacy, **more})

    with vault_session() as vault:
        kept = {r.name: r for r in vault.scalars(select(PersonalRecord).where(PersonalRecord.gone_at.is_(None)))}
        if row := kept.get(PROFILE):
            for field, value in opened(row.body).items():
                for n, one in enumerate(value if isinstance(value, list) else [value]):
                    if str(one or "").strip():
                        drawer = {"preferences": "personal.preferences", "working_style": "personal.preferences", "goals": "personal.goals", "people": "personal.people"}.get(field, "personal.identity")
                        add(f"profile:{field}:{n}", f"{field.replace('_', ' ')}: {one}" if field != "facts" else str(one), [drawer], "known", "owner", row.changed_at, source="Profile")
        if row := kept.get(LEARNED):
            for note in opened(row.body).get("notes") or []:
                add(f"learned:{note['id']}", note["text"], ["personal.preferences"], "told" if note.get("told") else "inferred", "owner" if note.get("told") else "", note.get("last"),
                    {"active": "active", "conflict": "disputed"}.get(note_status(note), "pending confirmation"), 0.95 if note.get("confirmed") else 0.8 if note.get("told") else 0.5,
                    source="learned from working together", quote=note.get("quote"), seen=note.get("seen"))
        if row := kept.get("owner_intentions"):
            for i in opened(row.body).get("items") or []:
                if i.get("private") and not private:
                    continue
                add(f"intention:{i['id']}", i["what"], ["personal.goals"], "told", "owner", i["at"], {"open": "active"}.get(i["state"], "over"), 0.9, "highly_sensitive" if i.get("private") else "personal", source="said in passing",
                    quote=i.get("sentence"), due=i.get("due"), upon=i.get("upon"))
        for name, row in kept.items():
            if name.startswith(DOCUMENT) and private:
                add(name, str(opened(row.body).get("text") or ""), ["personal.knowledge"], "told", "owner", row.changed_at, source="memory document", title=name.removeprefix(DOCUMENT), version=row.version)
        rows = list(vault.scalars(select(OwnerMemory).where(OwnerMemory.status.not_in(("revoked", "superseded"))).order_by(OwnerMemory.first_observed.desc()))) if private else []
        for m in rows:
            add(f"vault:{m.id}", str(decrypt(vault, m.statement_enc)), m.memory or ["personal.knowledge"], {"explicit": "told", "observation": "experienced", "inference": "inferred"}.get(m.memory_type, "known"),
                "owner" if m.source in {"owner", "conversation"} else m.source, m.last_confirmed or m.first_observed, {"needs_confirmation": "pending confirmation", "held": "quarantined"}.get(m.status, m.status), round(m.confidence, 2),
                "highly_sensitive" if service.SENSITIVE.search(str(decrypt(vault, m.statement_enc))) else "personal", source="vault", at_hand=m.at_hand)
        if private:
            service._log(vault, who, "read_all_personal", None, [str(m.id) for m in rows][:50])
            vault.commit()
    return out


def locked() -> int:
    """How many private entries there are, without opening one."""
    from sqlalchemy import func

    from agentoodle.overseer.vault.store import OwnerMemory

    with vault_session() as vault:
        return int(vault.scalar(select(func.count()).select_from(OwnerMemory).where(OwnerMemory.status.not_in(("revoked", "superseded")))) or 0) \
            + int(vault.scalar(select(func.count()).select_from(PersonalRecord).where(PersonalRecord.name.like(f"{DOCUMENT}%"), PersonalRecord.gone_at.is_(None))) or 0)


def change(db: Session, ident: str, what: str, text: str = "") -> bool:
    """The person's word on one entry, whatever store it lies in: confirm, edit (with `text`) or delete. False: it is no longer there. ValueError: this cannot be done with it."""
    import uuid

    from agentoodle import ahead
    from agentoodle.agents import owner_model
    from agentoodle.agents.fundamentals import load_profile, save_profile
    from agentoodle.overseer.vault import service

    kind, _, key = ident.partition(":")
    text = text.strip()
    if what not in ("confirm", "edit", "delete") or what == "edit" and not text:
        raise ValueError("Say confirm, edit with the new text, or delete.")
    if kind == "profile":
        field, _, n = key.rpartition(":")
        profile = load_profile(db)
        if not (had := profile.get(field)):
            return False
        if isinstance(had, list):
            if not n.isdigit() or int(n) >= len(had):
                return False
            new: Any = [x for x in [*had[:int(n)], text if what == "edit" else "", *had[int(n) + 1:]] if x]
        else:
            new = text if what == "edit" else ""
        if what != "confirm":                                  # what the person wrote there needs no confirming
            save_profile(db, {"facts_replace" if field == "facts" else field: new})
            db.commit()
        return True
    if kind == "learned":
        return bool(owner_model.confirm(db, key) if what == "confirm" else owner_model.edit(db, key, text) if what == "edit" else owner_model.strike(db, key))
    if kind == "intention":
        return ahead.change(db, key, what, text)
    if kind == "document":
        if what == "delete":
            erase(ident)
        elif what == "edit":
            row = held(db, ident)
            row.value = {**(row.value or {}), "text": text}
            db.commit()
        return True
    if kind == "vault":
        with vault_session() as vault:
            try:
                service.confirm(vault, uuid.UUID(key), True) if what == "confirm" else service.correct(vault, uuid.UUID(key), text) if what == "edit" else service.forget(vault, uuid.UUID(key))
            except LookupError:
                return False
        return True
    raise ValueError("There is no such entry.")
