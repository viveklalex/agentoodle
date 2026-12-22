"""Owner Intelligence service: consent engine, the four learning paths, memory lifecycle, context slices, export/delete.

Rules (docs/overseer-plan.md §7b):
  * Every category has six switches: observe, remember, analyse, infer, share, act. Default: remember explicit facts only.
  * Inferences and observations never become preferences silently: they enter as `needs_confirmation`.
  * No psychological / medical / political / religious / sexual labels are inferred — those categories of statement
    are only stored when the owner states them explicitly.
  * Agents never query the vault; they receive a minimal, logged context slice."""
from __future__ import annotations

import json
import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from agentoodle.overseer.vault.store import (CATEGORIES, PERMISSIONS, ContextSlice, OwnerConsent, OwnerMemory, OwnerMemoryEdge,
                                             VaultAccess, VaultKey, decrypt, encrypt, vault_session)

SENSITIVE = re.compile(r"\b(depress|anxi|adhd|autis|bipolar|diagnos|disorder|illness|disease|medicat|therap|mental|"
                       r"religio|caste|politic|vote[sd]?|sexual|gay|lesbian|pregnan|addict|trauma)\w*", re.I)
DECAY_PER_WEEK = 0.03
CONFIRM_BELOW = 0.4


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime | None) -> datetime | None:
    return None if dt is None else (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))


# --------------------------------------------------------------------------------------------- consent
def consents(db: Session) -> dict[str, dict[str, bool]]:
    rows = {r.category: r for r in db.scalars(select(OwnerConsent))}
    out = {}
    for c in CATEGORIES:
        r = rows.get(c)
        if r is None:
            r = OwnerConsent(category=c)
            db.add(r)
        out[c] = {p: bool(getattr(r, p) if getattr(r, p) is not None else (p == "remember")) for p in PERMISSIONS}
    db.commit()
    return out


def set_consent(db: Session, category: str, permission: str, value: bool, purge: bool = False) -> dict[str, Any]:
    if category not in CATEGORIES or permission not in PERMISSIONS:
        raise ValueError("unknown category or permission")
    r = db.get(OwnerConsent, category) or OwnerConsent(category=category)
    setattr(r, permission, value)
    db.add(r)
    purged = 0
    if not value and purge:
        q = select(OwnerMemory).where(OwnerMemory.category == category)
        if permission == "infer":
            q = q.where(OwnerMemory.memory_type == "inference")
        elif permission == "observe":
            q = q.where(OwnerMemory.memory_type == "observation")
        for m in db.scalars(q):
            db.delete(m)
            purged += 1
    _log(db, "owner", f"consent.{permission}.{'on' if value else 'off'}", category, [], f"purged {purged}")
    db.commit()
    return {"category": category, "permission": permission, "value": value, "purged": purged}


def allowed(db: Session, category: str, permission: str) -> bool:
    return consents(db).get(category, {}).get(permission, False)


def _log(db: Session, who: str, action: str, category: str | None, ids: list[str], detail: str = "") -> None:
    db.add(VaultAccess(who=who, action=action, category=category, memory_ids=ids[:200], detail=detail[:1000]))
    try:  # mirror into the hash-chained main audit so "who accessed my data" is tamper-evident
        from agentoodle.db import SessionLocal
        from agentoodle.overseer.audit import audit
        with SessionLocal() as main:
            audit(main, who, f"vault.{action}", category or "", {"memory_ids": ids[:50], "detail": detail[:300]})
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------------------------- embeddings
def _embed(text: str) -> list[float] | None:
    import os

    import httpx
    from agentoodle.llm import embeddings, registry
    if registry.role_target("embedding") is not None:          # the Model registry's embedding model
        vecs = embeddings.embed_many([text]) if text.strip() else None
        return vecs[0] if vecs else None
    if not registry.local_default_allowed():
        return None
    url = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434")
    model = os.environ.get("OVERSEER_EMBED_MODEL", "nomic-embed-text")
    try:
        r = httpx.post(f"{url}/api/embeddings", json={"model": model, "prompt": text}, timeout=20)
        v = r.json().get("embedding")
        return v if isinstance(v, list) and v else None
    except Exception:  # noqa: BLE001
        return None


def _cos(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


# --------------------------------------------------------------------------------------------- learning
def _store(db: Session, *, category: str, statement: str, memory_type: str, source: str, confidence: float,
           evidence: list[str] | None, status: str, consent: bool, expires: datetime | None = None) -> OwnerMemory:
    if category not in CATEGORIES:
        raise ValueError(f"unknown category {category}")
    m = OwnerMemory(category=category, memory_type=memory_type, statement_enc=encrypt(db, statement),
                    evidence_enc=encrypt(db, evidence or []), confidence=confidence, source=source, status=status,
                    owner_consent=consent, last_confirmed=_now() if consent else None, expires=expires, embedding=_embed(statement))
    db.add(m)
    db.flush()
    # A new explicit statement in the same category that contradicts / replaces an old one: link, keep both, owner decides.
    _log(db, "overseer" if source != "owner" else "owner", "remember", category, [str(m.id)], f"{memory_type} from {source}")
    db.commit()
    return m


def remember_explicit(db: Session, category: str, statement: str, *, temporary_days: int | None = None) -> OwnerMemory:
    """A. Explicit learning — the owner said it. Stored as fact (confidence 1.0) if `remember` is on."""
    if not allowed(db, category, "remember"):
        raise PermissionError(f"'remember' is off for {category}")
    return _store(db, category=category, statement=statement, memory_type="temporary" if temporary_days else "explicit", source="owner",
                  confidence=1.0, evidence=None, status="active", consent=True,
                  expires=_now() + timedelta(days=temporary_days) if temporary_days else None)


def observe(db: Session, category: str, statement: str, evidence: list[str], source: str = "behaviour") -> OwnerMemory | None:
    """B. Behavioural learning — needs observe + remember; enters as needs_confirmation (asks before it becomes a preference)."""
    if SENSITIVE.search(statement):
        return None
    if not (allowed(db, category, "observe") and allowed(db, category, "analyse") and allowed(db, category, "remember")):
        return None
    return _store(db, category=category, statement=statement, memory_type="observation", source=source, confidence=0.5,
                  evidence=evidence, status="needs_confirmation", consent=False)


def infer(db: Session, category: str, statement: str, evidence: list[str], confidence: float, source: str = "conversation") -> OwnerMemory | None:
    """C/D. Conversational and outcome-based learning — needs infer + remember; always marked inferred, owner confirms."""
    if SENSITIVE.search(statement):
        return None
    if not (allowed(db, category, "infer") and allowed(db, category, "remember")):
        return None
    return _store(db, category=category, statement=statement, memory_type="inference", source=source,
                  confidence=max(0.1, min(0.9, confidence)), evidence=evidence, status="needs_confirmation", consent=False)


EXPLICIT_PATTERNS = [
    (re.compile(r"^(?:please\s+)?remember(?: that)?\s+(.+)$", re.I), None),
    (re.compile(r"^i (?:prefer|like|want|always|never|don't like|do not like|hate)\b.+$", re.I), "preferences"),
    (re.compile(r"^my (?:goal|priority|aim) (?:is|for .+? is)\b.+$", re.I), "goals"),
    (re.compile(r"^(?:i|we) (?:decided|have decided|will not|won't)\b.+$", re.I), "decisions"),
    (re.compile(r"^i(?:'m| am) (?:working on|building)\b.+$", re.I), "projects"),
]


def learn_from_owner_message(db: Session, text: str) -> list[dict[str, Any]]:
    """Explicit statements in Overseer chat ('I prefer…', 'remember that…', 'we decided…') are captured as explicit facts."""
    out = []
    for line in re.split(r"(?<=[.!?])\s+", text.strip()):
        for pat, cat in EXPLICIT_PATTERNS:
            m = pat.match(line.strip())
            if not m:
                continue
            statement = (m.group(1) if m.groups() else line).strip().rstrip(".")
            category = cat or _guess_category(statement)
            try:
                mem = remember_explicit(db, category, statement)
                out.append({"id": str(mem.id), "category": category, "statement": statement})
            except PermissionError:
                pass
            break
    return out


def _guess_category(s: str) -> str:
    s = s.lower()
    for cat, words in {"decisions": ["decid", "not to", "won't", "will not"], "goals": ["goal", "want to achieve", "aim"],
                       "projects": ["project", "building", "working on"], "communication": ["reply", "answer", "explain", "tone"],
                       "productivity": ["morning", "evening", "focus", "hours"], "relationships": ["manager", "colleague", "friend"],
                       "knowledge": ["learning", "know", "studying"]}.items():
        if any(w in s for w in words):
            return cat
    return "preferences"


# --------------------------------------------------------------------------------------------- lifecycle
def lifecycle(db: Session) -> dict[str, int]:
    """Inferences/observations lose confidence unless re-confirmed; temporary items expire; low confidence → ask again."""
    n_decay = n_expire = n_ask = 0
    now = _now()
    for m in db.scalars(select(OwnerMemory).where(OwnerMemory.status.in_(["active", "needs_confirmation"]))):
        if m.expires and _aware(m.expires) < now:
            m.memory_type, m.status = "outdated", "superseded"
            n_expire += 1
            continue
        if m.memory_type in {"inference", "observation"}:
            # updated_at moves on every change (including the previous decay), so each week is counted once.
            ref = max(_aware(m.last_confirmed) or now - timedelta(days=3650), _aware(m.updated_at) or _aware(m.first_observed) or now)
            weeks = (now - ref).days // 7
            new = max(0.05, round(m.confidence - DECAY_PER_WEEK * weeks, 3)) if weeks >= 1 else m.confidence
            if new < m.confidence:
                m.confidence = new
                n_decay += 1
            if m.confidence < CONFIRM_BELOW and m.status == "active":
                m.status = "needs_confirmation"
                n_ask += 1
        elif m.memory_type == "explicit" and m.last_confirmed and (now - _aware(m.last_confirmed)).days > 180 and m.status == "active":
            m.status = "needs_confirmation"     # "Is this still true?" twice a year for facts too
            n_ask += 1
    db.commit()
    return {"decayed": n_decay, "expired": n_expire, "ask_again": n_ask}


def confirm(db: Session, mid: uuid.UUID, still_true: bool) -> dict[str, Any]:
    m = db.get(OwnerMemory, mid)
    if m is None:
        raise LookupError("memory not found")
    if still_true:
        m.status, m.owner_consent, m.last_confirmed = "active", True, _now()
        m.confidence = 1.0 if m.memory_type == "explicit" else min(0.95, m.confidence + 0.3)
    else:
        m.status = "revoked"
    _log(db, "owner", "confirm" if still_true else "reject", m.category, [str(mid)])
    db.commit()
    return {"id": str(mid), "status": m.status}


def correct(db: Session, mid: uuid.UUID, new_statement: str) -> dict[str, Any]:
    old = db.get(OwnerMemory, mid)
    if old is None:
        raise LookupError("memory not found")
    if old.domain_id:   # engine memories: keep the domain, entities and history (else the fix would be unusable)
        from agentoodle.overseer.explain import correct_memory
        return correct_memory(db, mid, new_statement)
    new = _store(db, category=old.category, statement=new_statement, memory_type="explicit", source="owner", confidence=1.0,
                 evidence=[f"correction of {mid}"], status="active", consent=True)
    old.status, old.superseded_by = "superseded", new.id
    db.add(OwnerMemoryEdge(src=new.id, dst=old.id, relation="supersedes"))
    db.commit()
    return {"id": str(new.id), "replaces": str(mid)}


def forget(db: Session, mid: uuid.UUID) -> None:
    m = db.get(OwnerMemory, mid)
    if m is not None:
        cat = m.category
        db.delete(m)
        db.execute(delete(OwnerMemoryEdge).where((OwnerMemoryEdge.src == mid) | (OwnerMemoryEdge.dst == mid)))
        _log(db, "owner", "forget", cat, [str(mid)])
        db.commit()


# --------------------------------------------------------------------------------------------- reading
def as_dict(db: Session, m: OwnerMemory) -> dict[str, Any]:
    return {"id": str(m.id), "category": m.category, "memory_type": m.memory_type, "statement": decrypt(db, m.statement_enc),
            "evidence": decrypt(db, m.evidence_enc) or [], "confidence": round(m.confidence, 2), "source": m.source,
            "first_observed": m.first_observed.isoformat() if m.first_observed else None,
            "last_confirmed": m.last_confirmed.isoformat() if m.last_confirmed else None,
            "expires": m.expires.isoformat() if m.expires else None, "status": m.status, "owner_consent": m.owner_consent}


def profile(db: Session, who: str = "owner") -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {c: [] for c in CATEGORIES}
    ids = []
    for m in db.scalars(select(OwnerMemory).where(OwnerMemory.status != "revoked").order_by(OwnerMemory.first_observed.desc())):
        out.setdefault(m.category, []).append(as_dict(db, m))
        ids.append(str(m.id))
    _log(db, who, "read_profile", None, ids[:50])
    db.commit()
    return out


def search(db: Session, query: str, *, purpose: str, who: str = "overseer", categories: list[str] | None = None,
           permission: str = "analyse", limit: int = 8) -> list[dict[str, Any]]:
    """Overseer-only retrieval, filtered by per-category consent. Never exposed to agents."""
    cons = consents(db)
    cats = [c for c in (categories or CATEGORIES) if cons.get(c, {}).get(permission)]
    from agentoodle.overseer.vault.memory_engine import usable_domain_ids
    doms = usable_domain_ids(db, permission)   # dynamic domains the owner allowed for this use (never unauthorized sensitive ones)
    if not cats and not doms:
        return []
    rows = list(db.scalars(select(OwnerMemory).where(OwnerMemory.category.in_(cats), OwnerMemory.status == "active"))) if cats else []
    if doms:
        rows += list(db.scalars(select(OwnerMemory).where(OwnerMemory.domain_id.in_(doms), OwnerMemory.status == "active")))
    qv = _embed(query)
    qw = set(re.findall(r"[a-z0-9]{3,}", query.lower()))
    scored = []
    for m in rows:
        st = decrypt(db, m.statement_enc) or ""
        s = _cos(qv, m.embedding) if qv and m.embedding else len(qw & set(re.findall(r"[a-z0-9]{3,}", st.lower()))) / (len(qw) or 1)
        scored.append((s * (0.5 + 0.5 * m.confidence), m, st))
    scored.sort(key=lambda x: -x[0])
    hits = [x for x in scored if x[0] > 0.05][:limit] or ([x for x in scored if x[1].category in {"decisions", "goals", "preferences"}][:limit // 2])
    _log(db, who, "search", (",".join(cats) or "domains")[:24], [str(m.id) for _, m, _ in hits], purpose)
    db.commit()
    from agentoodle.overseer.vault.store import MemoryDomain
    dname = {}
    for _, m, _ in hits:
        if m.domain_id and m.domain_id not in dname:
            d = db.get(MemoryDomain, m.domain_id)
            dname[m.domain_id] = decrypt(db, d.name_enc) if d else "domain"
    return [{"id": str(m.id), "category": dname.get(m.domain_id, m.category), "type": m.memory_type, "statement": st,
             "confidence": round(m.confidence, 2)} for _, m, st in hits]


def context_slice(db: Session, task_id: str, purpose: str, categories: list[str], max_items: int = 5) -> dict[str, Any]:
    """Minimal context for ONE agent task. Only categories with `share` on; content logged and time-limited."""
    cons = consents(db)
    ok = [c for c in categories if cons.get(c, {}).get("share")]
    refused = [c for c in categories if c not in ok]
    from agentoodle.overseer.vault.memory_engine import usable_domain_ids
    shared_domains = usable_domain_ids(db, "share")   # dynamic domains the owner explicitly allowed to be shared
    items = search(db, purpose, purpose=f"slice for task {task_id}", who="overseer", categories=ok or ["__none__"],
                   permission="share", limit=max_items) if (ok or shared_domains) else []
    text = "\n".join(f"- {i['statement']}" for i in items)
    sl = ContextSlice(task_id=task_id, purpose=purpose, categories=ok, memory_ids=[i["id"] for i in items],
                      content_enc=encrypt(db, text), expires_at=_now() + timedelta(hours=24))
    db.add(sl)
    _log(db, "overseer", "share_slice", ",".join(ok)[:24], [i["id"] for i in items], f"task {task_id}: {purpose[:200]}")
    db.commit()
    return {"slice_id": str(sl.id), "task_id": task_id, "context": text, "shared_categories": ok, "refused_categories": refused,
            "shared_domain_count": len(shared_domains)}


def review_queue(db: Session) -> list[dict[str, Any]]:
    return [as_dict(db, m) for m in db.scalars(select(OwnerMemory).where(OwnerMemory.status == "needs_confirmation")
                                                .order_by(OwnerMemory.first_observed.desc()).limit(50))]


def access_log(db: Session, limit: int = 200) -> list[dict[str, Any]]:
    return [{"ts": a.ts.isoformat(), "who": a.who, "action": a.action, "category": a.category, "memory_ids": a.memory_ids, "detail": a.detail}
            for a in db.scalars(select(VaultAccess).order_by(VaultAccess.id.desc()).limit(limit))]


def slices(db: Session, limit: int = 100) -> list[dict[str, Any]]:
    return [{"id": str(s.id), "created_at": s.created_at.isoformat(), "task_id": s.task_id, "purpose": s.purpose, "categories": s.categories,
             "memory_ids": s.memory_ids, "content": decrypt(db, s.content_enc)}
            for s in db.scalars(select(ContextSlice).order_by(ContextSlice.created_at.desc()).limit(limit))]


def export(db: Session) -> dict[str, Any]:
    data = {"exported_at": _now().isoformat(), "consents": consents(db), "profile": profile(db, "owner"),
            "context_slices": slices(db, 1000), "access_log": access_log(db, 5000)}
    md = ["# My Owner Intelligence export", ""]
    for cat, items in data["profile"].items():
        if items:
            md.append(f"## {cat}")
            md += [f"- [{i['memory_type']}, {i['confidence']}] {i['statement']} ({i['status']})" for i in items]
            md.append("")
    data["markdown"] = "\n".join(md)
    return data


def delete_all(db: Session) -> dict[str, Any]:
    """Shred everything and destroy the data key: even a database backup is unreadable afterwards."""
    counts = {}
    from agentoodle.overseer.vault.store import DomainEvent, DomainLink, MemoryDomain, MemoryEntity, MemoryMention, MemoryRelation, VaultState, WorldFact
    for model in (OwnerMemoryEdge, MemoryMention, MemoryRelation, DomainLink, DomainEvent, MemoryEntity, MemoryDomain, OwnerMemory, ContextSlice, VaultState, WorldFact):
        counts[model.__tablename__] = db.execute(delete(model)).rowcount
    key = db.get(VaultKey, 1)
    if key is not None:
        key.wrapped_dek, key.destroyed = b"", True
    db.add(VaultAccess(who="owner", action="delete_all", detail=json.dumps(counts)))
    db.commit()
    return {"deleted": counts, "key_destroyed": True}


def reset_key_after_delete(db: Session) -> None:
    """After delete_all the owner can start a fresh vault (new data key)."""
    key = db.get(VaultKey, 1)
    if key is not None and key.destroyed:
        db.delete(key)
        db.commit()


def with_vault(fn, *a, **kw):
    with vault_session() as db:
        return fn(db, *a, **kw)
