"""Memory Intelligence Engine — an open-ended, self-organising, continuously evolving memory.

    INFORMATION ANALYSIS → ENTITY DISCOVERY → PATTERN DETECTION → DOMAIN DISCOVERY → DYNAMIC DOMAIN CREATION
    → MEMORY ORGANIZATION → RELATIONSHIP DISCOVERY → MEMORY CONSOLIDATION → CONTINUOUS EVOLUTION

Rule: the engine never depends on a predefined picture of the owner's world. There are no fixed categories;
domains are discovered from incoming information and treated as an evolving HYPOTHESIS (each carries a confidence,
a version and a full history), never as permanent truth.

Concepts kept separate:  Memory Domain (logical organisation) · Memory Type (nature of the information) ·
Storage Backend (memory_storage.py — where it lives; a new domain never creates a database).

Domain Evolution Engine (evolve): discover · create · update · merge · split · connect · archive · reclassify.
Every structural change writes a DomainEvent with provenance (domains, memories, reason, confidence).

Sensitive domains (health, faith, politics, sexuality, finances, credentials, personal safety) are held: the triggering items are kept encrypted
with status `held`, never searched, shown to agents or used — until the owner authorizes the domain. Declining deletes them."""
from __future__ import annotations

import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from agentoodle.overseer.vault.memory_storage import backend, cosine, embed
from agentoodle.overseer.vault.store import (DOMAIN_CATEGORY, PERMISSIONS, DomainEvent, DomainLink, MemoryDomain, MemoryEntity,
                                             MemoryMention, MemoryRelation, OwnerConsent, OwnerMemory, blind_key, decrypt, encrypt)

logger = logging.getLogger("agentoodle.overseer.memory")
SENSITIVE_HINT = re.compile(r"\b(depress|anxi|adhd|autis|bipolar|diagnos|disorder|illness|disease|medicat|therap|mental|"
                            r"religio|caste|politic|vote[sd]?|sexual|pregnan|addict|trauma|salary|debt|loan|password|bank account|"
                            # personal safety (not software/business security): where they live, ways in, who to call, threats
                            r"home address|alarm code|door code|gate code|lock code|safe code|pin code|security question|"
                            r"emergency contact|in case of (?:an )?emergenc|if (?:any|some)thing happens to|restraining order|stalk|harass|"
                            r"following (?:the owner|me|him|her)|lives alone|break-in|burglar|passport number|social security)\w*", re.I)
NEW_DOMAIN_POLICY = "__new_domain__"   # OwnerConsent row: the owner's default permissions for domains not discovered yet


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass
class Tuning:
    """All thresholds are tunable (env OVERSEER_MEM_*); defaults suit 0.6B–1B embedding models."""
    assign: float = field(default_factory=lambda: _f("OVERSEER_MEM_ASSIGN", 0.55))          # fact → existing domain
    entity_boost: float = field(default_factory=lambda: _f("OVERSEER_MEM_ENTITY_BOOST", 0.25))
    duplicate: float = field(default_factory=lambda: _f("OVERSEER_MEM_DUPLICATE", 0.93))    # same fact → reinforce
    related: float = field(default_factory=lambda: _f("OVERSEER_MEM_RELATED", 0.6))   # candidate → the model judges        # maybe an update → ask the model
    merge: float = field(default_factory=lambda: _f("OVERSEER_MEM_MERGE", 0.86))            # domain centroids
    merge_entities: float = field(default_factory=lambda: _f("OVERSEER_MEM_MERGE_ENTITIES", 0.6))
    split_min: int = field(default_factory=lambda: int(_f("OVERSEER_MEM_SPLIT_MIN", 6)))
    split_gap: float = field(default_factory=lambda: _f("OVERSEER_MEM_SPLIT_GAP", 0.55))    # cluster centroids less similar than this
    reclassify_margin: float = field(default_factory=lambda: _f("OVERSEER_MEM_RECLASSIFY", 0.12))
    archive_days: int = field(default_factory=lambda: int(_f("OVERSEER_MEM_ARCHIVE_DAYS", 90)))
    pattern_min: int = field(default_factory=lambda: int(_f("OVERSEER_MEM_PATTERN_MIN", 3)))
    same_input_boost: float = field(default_factory=lambda: _f("OVERSEER_MEM_SAME_INPUT", 0.15))


T = Tuning()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ================================================================================================ LLM
async def _llm(system: str, user: str, max_tokens: int = 900, think: bool = False) -> dict[str, Any] | None:
    from agentoodle.llm.ollama import OllamaClient
    from agentoodle.overseer.settings import get_overseer_settings
    try:
        msg = await OllamaClient().chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                                        model=get_overseer_settings().model, response_format="json", max_tokens=max_tokens, temperature=0.1,
                                        think=think)   # off for extraction; on where judgment matters (placement)
        return json.loads(msg.get("content") or "{}")
    except Exception as exc:  # noqa: BLE001
        logger.warning("memory engine LLM call failed: %s", exc)
        return None


ANALYSE = """You analyse information the OWNER gives to their private memory. Do not use any predefined categories.
Extract what is actually there. Reply with JSON only:
{"facts": [{"statement": "one self-contained fact, third person about the owner where relevant",
            "memory_type": "explicit|observation|inference|temporary",
            "valid_days": null or number of days it stays true (temporary only),
            "entities": ["names of entities this fact mentions"],
            "sensitive": true only for health, faith, politics, sexuality, personal finances, credentials, or the
                         owner's personal_safety (home address, door/alarm codes, emergency contacts, threats against
                         them as a person). Software, product, server or company security is NOT sensitive,
            "sensitive_reason": "health|faith|politics|sexuality|finances|credentials|personal_safety" or ""}],
 "entities": [{"name": "canonical name", "kind": "free-text kind you discover (e.g. company, person, technology, skill)"}],
 "relations": [{"src": "entity", "relation": "short verb phrase", "dst": "entity"}]}
explicit = the owner states it directly; inference = you are concluding it (will need confirmation).
Split compound sentences into separate facts and keep EVERY clause — never drop part of a sentence.
A change ("I no longer X; now I prefer Y") becomes facts about the NEW state, e.g. "The owner prefers Y instead of X".
Keep names exactly as written."""

NAME_DOMAIN = """You organise a private memory. Given facts (and the sentence they were said in), propose ONE knowledge domain that
describes what they are really about — the area of the owner's life or work, e.g. a specific company, project, person,
skill or interest. Be concrete and literal; never guess from single words. Do not pick from any fixed list — describe what these facts are actually about. Reply JSON only:
{"name": "2-5 word domain name", "description": "one sentence"}"""

PLACE = """You organise the owner's private memory into knowledge DOMAINS. There are no fixed categories: domains were
discovered earlier from the owner's own information. For each new fact decide: does an EXISTING domain already represent
this knowledge, or should a NEW domain be created? A domain is one coherent area of the owner's life or work (one company
or product, one person/relationship, one skill being learned, one deal/opportunity, one interest, personal habits...).
Granularity: ONE domain per company/product/project — its architecture, tech stack, components and decisions all belong
INSIDE it (never separate "X Tech Stack" / "X Architecture" domains). One per person or relationship, one per skill being
learned, one per deal/opportunity, and ONE shared domain for the owner's personal preferences, habits and working style
(report format, working hours, food and drink, communication style — all together).
Decide by the fact's SUBJECT — what it is ABOUT — not by words it mentions: "Priya handles sales" is about Priya (a
person domain) even though she works on the product; "the owner drinks coffee" is about the owner's habits. Use an
existing domain only when the fact is about that same subject; otherwise create the new domain.
Do not lump different areas together just because they mention the same product; e.g. learning a language and a sales
deal are different domains even if both mention the product. Facts from the same input may go to different domains.
Reply JSON only: {"placements": [{"fact": 1, "domain": "D2" or null, "new_domain": "2-5 word name if domain is null",
 "new_description": "one sentence", "why": "short"}]}
Reuse the same new_domain name for facts that belong to the same new area."""

CONSOLIDATE_DOMAINS = """You review how the owner's private memory is organised. Each domain should be ONE coherent area
(one company/product incl. its architecture and stack, one person, one skill, one deal, personal habits...).
Given the domains with sample facts, list groups that are really the SAME area and should be merged.
Reply JSON only: {"merge": [{"keep": "D1", "into_it": ["D3", "D4"], "why": "short"}]}  — empty list if the structure is fine.
Never merge different areas just because they mention the same product or person. Be conservative: a person, a deal,
a skill or personal habits are NEVER the same area as a product/company, even when they mention it. When unsure, do not merge."""

JUDGE = """Two memories about the owner. Decide their relation. Reply JSON only:
{"relation": "same|update|contradicts|different", "why": "short"}
same = says the same thing. update = the NEW one makes the OLD one no longer true (a change over time, e.g. a preference
that changed). contradicts = both cannot be true at once. different = both can be true together — this includes two
different facts about the same person or thing. When unsure, answer different."""


# ================================================================================================ helpers
def _domain_dict(db: Session, d: MemoryDomain, counts: dict | None = None) -> dict[str, Any]:
    return {"id": str(d.id), "name": decrypt(db, d.name_enc), "description": decrypt(db, d.description_enc) or "",
            "status": d.status, "sensitive": d.sensitive, "authorized": d.authorized, "permissions": d.permissions or {},
            "confidence": round(d.confidence, 2), "version": d.version, "parent_id": str(d.parent_id) if d.parent_id else None,
            "created_at": d.created_at.isoformat(), "last_activity": d.last_activity.isoformat() if d.last_activity else None,
            **(counts or {})}


def _event(db: Session, action: str, domains: list[Any], memories: list[Any] = (), detail: dict | None = None,
           confidence: float = 0.5, actor: str = "engine") -> None:
    db.add(DomainEvent(action=action, domain_ids=[str(x) for x in domains], memory_ids=[str(x) for x in memories][:200],
                       actor=actor, detail_enc=encrypt(db, detail or {}), confidence=confidence))


def default_permissions(db: Session) -> dict[str, bool]:
    row = db.get(OwnerConsent, NEW_DOMAIN_POLICY)
    if row is None:   # the owner's starting point: remember what they tell me, nothing else until they say so
        row = OwnerConsent(category=NEW_DOMAIN_POLICY, observe=False, remember=True, analyse=False, infer=False, share=False, act=False)
        db.add(row)
        db.flush()
    return {p: bool(getattr(row, p)) for p in PERMISSIONS}


def _members(db: Session, d: MemoryDomain) -> list[OwnerMemory]:
    return list(db.scalars(select(OwnerMemory).where(OwnerMemory.domain_id == d.id, OwnerMemory.status.in_(["active", "needs_confirmation", "held"]))))


def _recentre(db: Session, d: MemoryDomain) -> None:
    vecs = [m.embedding for m in _members(db, d) if m.embedding]
    if vecs:
        d.centroid = [sum(c) / len(vecs) for c in zip(*vecs)]
        coh = sum(cosine(v, d.centroid) for v in vecs) / len(vecs)
        d.confidence = round(min(0.95, 0.3 + 0.1 * min(len(vecs), 5) + 0.2 * coh), 2)   # bigger + tighter → surer hypothesis


def _domain_entities(db: Session, domain_id: uuid.UUID) -> set[uuid.UUID]:
    return set(db.scalars(select(MemoryMention.entity_id).join(OwnerMemory, OwnerMemory.id == MemoryMention.memory_id)
                          .where(OwnerMemory.domain_id == domain_id)))


def _active_domains(db: Session) -> list[MemoryDomain]:
    return list(db.scalars(select(MemoryDomain).where(MemoryDomain.status.in_(["active", "pending_authorization"]))))


# ================================================================================================ pipeline
async def ingest(db: Session, text: str, *, source: str = "owner", actor: str = "owner") -> dict[str, Any]:
    """Run the whole pipeline on one piece of information. Returns a trace of every decision."""
    trace: dict[str, Any] = {"facts": [], "entities": [], "patterns": [], "domains_created": [], "relations": [],
                             "consolidated": [], "held_for_authorization": [], "discarded": []}
    # 1. INFORMATION ANALYSIS
    a = {} if source == "behaviour" else (await _llm(ANALYSE, text[:6000]) or {})
    facts = [f for f in (a.get("facts") or []) if isinstance(f, dict) and str(f.get("statement") or "").strip()]
    if not facts:   # model unavailable / nothing parsed: keep the owner's words as one explicit fact
        facts = [{"statement": text.strip()[:1000], "memory_type": "explicit", "entities": [], "sensitive": bool(SENSITIVE_HINT.search(text))}]
    if source != "owner":   # observed, not stated: never becomes 'truth' without the owner's confirmation
        for f in facts:
            if f.get("memory_type") != "temporary":
                f["memory_type"] = "observation"
    # 2. ENTITY DISCOVERY
    ent_ids: dict[str, uuid.UUID] = {}
    kinds = {str(e.get("name", "")).strip().lower(): str(e.get("kind") or "")[:60] for e in a.get("entities") or [] if isinstance(e, dict)}
    names = {str(n).strip() for f in facts for n in (f.get("entities") or []) if str(n).strip()} | \
            {str(e.get("name")).strip() for e in a.get("entities") or [] if isinstance(e, dict) and e.get("name")}
    for name in sorted(names):
        ent, created = _discover_entity(db, name, kinds.get(name.lower(), ""))
        ent_ids[name.lower()] = ent.id
        trace["entities"].append({"name": name, "kind": ent.kind, "new": created, "mentions": ent.mentions})
    # 3–8 per fact
    touched: set[uuid.UUID] = set()
    ctx = {"input_vec": embed(text[:2000]), "chosen": {}, "new_ids": set(), "text": text[:1500], "new_by_name": {}}
    await _plan_placements(db, facts)
    for f in facts:
        res = await _place_fact(db, f, ent_ids, source, actor, trace, ctx)
        if res:
            touched.add(res)
    # 7. RELATIONSHIP DISCOVERY (entity graph + cross-domain connections)
    for r in a.get("relations") or []:
        if not isinstance(r, dict):
            continue
        s, d = ent_ids.get(str(r.get("src", "")).strip().lower()), ent_ids.get(str(r.get("dst", "")).strip().lower())
        if s and d and s != d:
            trace["relations"].append(_relate(db, s, d, str(r.get("relation") or "related to")[:80], touched))
    # 3. PATTERN DETECTION (recurring entities / co-occurrence across separate inputs)
    trace["patterns"] = _patterns(db, list(ent_ids.values()))
    for did in touched:
        d = db.get(MemoryDomain, did)
        if d:
            _recentre(db, d)
            d.last_activity = _now()
    db.commit()
    return trace


async def _plan_placements(db: Session, facts: list[dict[str, Any]]) -> None:
    """One model call for the whole input: existing domain or new domain, per fact. Sensitive domains are never listed
    (their names can reveal private things and they only take sensitive facts)."""
    doms = [d for d in _active_domains(db) if not d.sensitive][:40]
    ref = {f"D{i + 1}": d for i, d in enumerate(doms)}
    payload = {"existing_domains": [{"id": k, "name": decrypt(db, d.name_enc), "description": decrypt(db, d.description_enc) or ""}
                                    for k, d in ref.items()],
               "facts": [{"fact": i + 1, "statement": str(f["statement"])[:300]} for i, f in enumerate(facts)]}
    r = await _llm(PLACE, json.dumps(payload), max_tokens=2500, think=True) or {}
    for pl in r.get("placements") or []:
        if not isinstance(pl, dict):
            continue
        try:
            f = facts[int(pl.get("fact")) - 1]
        except (TypeError, ValueError, IndexError):
            continue
        d = ref.get(str(pl.get("domain") or ""))
        f["_place"] = {"domain_id": d.id if d else None, "new_domain": None if d else str(pl.get("new_domain") or "").strip()[:80] or None,
                       "new_description": str(pl.get("new_description") or "")[:300], "why": str(pl.get("why") or "")[:200]}


def _discover_entity(db: Session, name: str, kind: str) -> tuple[MemoryEntity, bool]:
    key = blind_key(db, name)
    ent = db.scalar(select(MemoryEntity).where(MemoryEntity.name_key == key))
    if ent is None:
        vec = embed(name)
        if vec:   # same thing, different spelling ("Agentoodle" / "agentoodle platform")
            best = max(((cosine(vec, e.embedding), e) for e in db.scalars(select(MemoryEntity).where(MemoryEntity.embedding.is_not(None)))),
                       default=(0.0, None), key=lambda x: x[0])
            if best[1] is not None and best[0] >= 0.92:
                ent = best[1]
        if ent is None:
            ent = MemoryEntity(name_enc=encrypt(db, name), name_key=key, kind=kind, embedding=vec)
            db.add(ent)
            db.flush()
            return ent, True
    ent.mentions += 1
    ent.last_seen = _now()
    if kind and not ent.kind:
        ent.kind = kind
    return ent, False


async def _place_fact(db: Session, f: dict[str, Any], ent_ids: dict[str, uuid.UUID], source: str, actor: str,
                      trace: dict[str, Any], ctx: dict[str, Any] | None = None) -> uuid.UUID | None:
    ctx = ctx or {"input_vec": None, "chosen": {}, "new_ids": set(), "text": ""}
    statement = str(f["statement"]).strip()[:1000]
    mtype = f.get("memory_type") if f.get("memory_type") in {"explicit", "observation", "inference", "temporary"} else "explicit"
    vec = embed(statement)
    ents = {ent_ids[n.lower()] for n in (str(x).strip() for x in f.get("entities") or []) if n.lower() in ent_ids}
    sensitive = _is_sensitive(f, statement)
    # 4. DOMAIN DISCOVERY — does an existing domain already represent this knowledge?
    # 4. DOMAIN DISCOVERY — the model's judgment first (planned for the whole input), embeddings as fallback
    plan = f.get("_place") or {}
    planned = None
    if plan.get("domain_id"):
        d0 = db.get(MemoryDomain, plan["domain_id"])
        if d0 is not None and d0.status in {"active", "pending_authorization"} and d0.sensitive == sensitive:
            # guard: the domain must actually overlap with the fact — shared entities or similar meaning
            iv0 = ctx.get("input_vec")
            mv = [(a_ + b_) / 2 for a_, b_ in zip(vec, iv0)] if vec and iv0 and len(vec) == len(iv0) else vec
            if (ents & _domain_entities(db, d0.id)) or cosine(mv, d0.centroid) >= T.assign or not d0.centroid:
                planned = d0
            else:
                key = f"guard:{d0.id}"
                if key in ctx["new_by_name"]:
                    planned = db.get(MemoryDomain, ctx["new_by_name"][key])
                else:
                    planned = await _create_domain(db, [statement], False, "", trace, context=ctx.get("text", ""),
                                                   why="the suggested domain did not overlap with this knowledge")
                    ctx["new_by_name"][key] = planned.id
    if planned is None and plan.get("new_domain") and not sensitive:
        key = plan["new_domain"].strip().lower()
        if key in ctx["new_by_name"]:
            planned = db.get(MemoryDomain, ctx["new_by_name"][key])
        else:
            planned = await _create_domain(db, [statement], False, "", trace, name=plan["new_domain"],
                                           description=plan.get("new_description") or "", why=plan.get("why") or "")
            ctx["new_by_name"][key] = planned.id
    # Match on the fact IN ITS CONTEXT: short facts ("The Brain proposes actions") mean little alone.
    iv = ctx.get("input_vec")
    mvec = [(a + b) / 2 for a, b in zip(vec, iv)] if vec and iv and len(vec) == len(iv) else vec
    best, best_score = None, 0.0
    for d in _active_domains(db):
        score = cosine(mvec, d.centroid) if mvec and d.centroid else 0.0
        if d.id in ctx["chosen"]:
            score += T.same_input_boost   # facts from one input usually belong together

        shared = ents & _domain_entities(db, d.id)
        if ents:
            score += T.entity_boost * len(shared) / len(ents)
        if score > best_score:
            best, best_score = d, score
    if planned is not None:
        domain = planned
        _event(db, "discover", [domain.id], [], {"matched": statement[:200], "why": plan.get("why") or "model placement"}, confidence=0.7)
    elif best is not None and best_score >= T.assign and best.sensitive == sensitive:
        domain = best
        _event(db, "discover", [domain.id], [], {"matched": statement[:200], "score": round(best_score, 3)}, confidence=min(1.0, best_score))
    else:
        # 5. DYNAMIC DOMAIN CREATION — nothing represents this yet
        domain = await _create_domain(db, [statement], sensitive, f.get("sensitive_reason") or "", trace, context=ctx.get("text", ""))
    ctx["chosen"][domain.id] = ctx["chosen"].get(domain.id, 0) + 1
    # permissions: remember must be on for this domain (sensitive & unauthorized → held, not collected for use)
    perms = domain.permissions or {}
    held = domain.sensitive and not domain.authorized
    if not held and not perms.get("remember"):
        trace["discarded"].append({"domain": decrypt(db, domain.name_enc), "why": "remember is off for this domain"})
        _event(db, "update", [domain.id], [], {"discarded": "remember off"}, actor=actor)
        return None
    # 8. MEMORY CONSOLIDATION — same fact? an update? a contradiction?
    if vec and not held:
        same_kind = [d.id for d in _active_domains(db) if d.sensitive == domain.sensitive]
        for score, old in backend().vector_search(db, vec, domain_ids=same_kind, limit=4):   # a change can live in another domain
            if old.id in ctx["new_ids"]:
                continue   # never consolidate against a fact from the same input: they are parts of one statement
            if score >= T.duplicate:
                old.confidence = min(1.0, old.confidence + 0.1)
                old.last_confirmed = _now()
                _event(db, "update", [domain.id], [old.id], {"reinforced": True, "score": round(score, 3)})
                trace["consolidated"].append({"action": "reinforced", "memory": str(old.id), "score": round(score, 3)})
                return domain.id
            if score >= T.related:
                j = await _llm(JUDGE, json.dumps({"OLD": decrypt(db, old.statement_enc), "NEW": statement})) or {}
                rel = j.get("relation")
                if rel == "same":
                    old.confidence = min(1.0, old.confidence + 0.1)
                    old.last_confirmed = _now()
                    trace["consolidated"].append({"action": "reinforced", "memory": str(old.id), "score": round(score, 3)})
                    _event(db, "update", [domain.id], [old.id], {"reinforced": True, "why": j.get("why")})
                    return domain.id
                if rel in {"update", "contradicts"}:
                    new = _store(db, statement, mtype, f, vec, domain, source, ents, held)
                    ctx["new_ids"].add(new.id)
                    old.status, old.superseded_by = "superseded", new.id
                    _event(db, "update", [domain.id], [old.id, new.id], {"superseded": str(old.id), "by": str(new.id), "why": j.get("why"), "relation": rel})
                    trace["consolidated"].append({"action": f"superseded ({rel})", "old": str(old.id), "new": str(new.id)})
                    trace["facts"].append(_fact_trace(db, new, domain, held))
                    return domain.id
    # 6. MEMORY ORGANIZATION
    m = _store(db, statement, mtype, f, vec, domain, source, ents, held)
    ctx["new_ids"].add(m.id)
    trace["facts"].append(_fact_trace(db, m, domain, held))
    if held:
        trace["held_for_authorization"].append({"domain": str(domain.id), "memory": str(m.id)})
    return domain.id


SENSITIVE_REASONS = {"health", "faith", "politics", "sexuality", "finances", "credentials", "personal_safety"}
# "personal_safety" is about the owner as a person; facts about software or a business are never that.
NOT_PERSONAL = re.compile(r"\b(api|endpoint|server|software|database|app|application|platform|product|customer|repo|"
                          r"deploy\w*|cve|patch\w*|bug|firewall|cloud|codebase|login endpoint|website)\b", re.I)


def _is_sensitive(f: dict[str, Any], statement: str) -> bool:
    """Sensitive = a special category of personal data. The model must name WHICH one; a bare 'true' is not enough."""
    reason = str(f.get("sensitive_reason") or "").strip().lower()
    if reason in {"security", "safety"}:
        reason = "personal_safety"
    # software / business security is not the owner's personal safety or credentials
    if reason in {"personal_safety", "credentials"} and NOT_PERSONAL.search(statement) and not SENSITIVE_HINT.search(statement):
        return False
    return bool(SENSITIVE_HINT.search(statement)) or (bool(f.get("sensitive")) and reason in SENSITIVE_REASONS)


def _fact_trace(db: Session, m: OwnerMemory, d: MemoryDomain, held: bool) -> dict[str, Any]:
    return {"memory": str(m.id), "statement": decrypt(db, m.statement_enc), "type": m.memory_type, "status": m.status,
            "domain": decrypt(db, d.name_enc), "domain_id": str(d.id), "held": held}


def _store(db: Session, statement: str, mtype: str, f: dict, vec, domain: MemoryDomain, source: str, ents: set, held: bool) -> OwnerMemory:
    days = f.get("valid_days")
    status = "held" if held else ("needs_confirmation" if mtype in {"inference", "observation"} else "active")
    m = OwnerMemory(category=DOMAIN_CATEGORY, domain_id=domain.id, memory_type=mtype, statement_enc=encrypt(db, statement),
                    evidence_enc=encrypt(db, []), confidence=1.0 if mtype == "explicit" else 0.6, source=source, status=status,
                    owner_consent=source == "owner", last_confirmed=_now() if source == "owner" else None, embedding=vec,
                    expires=_now() + timedelta(days=float(days)) if mtype == "temporary" and isinstance(days, (int, float)) and days > 0 else None)
    db.add(m)
    db.flush()
    for e in ents:
        db.merge(MemoryMention(memory_id=m.id, entity_id=e))
    if domain.centroid is None and vec:
        domain.centroid = vec
    return m


async def _create_domain(db: Session, statements: list[str], sensitive: bool, reason: str, trace: dict, actor: str = "engine",
                         context: str = "", name: str = "", description: str = "", why: str = "") -> MemoryDomain:
    n = {"name": name, "description": description} if name else \
        (await _llm(NAME_DOMAIN, json.dumps({"facts": statements[:12], "said_in_context": context[:1200]})) or {})
    name = str(n.get("name") or "").strip()[:80] or " ".join(statements[0].split()[:4])
    perms = default_permissions(db)
    d = MemoryDomain(name_enc=encrypt(db, name), description_enc=encrypt(db, str(n.get("description") or "")[:300]),
                     sensitive=sensitive, authorized=not sensitive,
                     status="pending_authorization" if sensitive else "active",
                     permissions={p: False for p in PERMISSIONS} if sensitive else perms, confidence=0.4)
    db.add(d)
    db.flush()
    _event(db, "create", [d.id], [], {"name": name, "why": why or "no existing domain represented this information",
                                      "sensitive": sensitive, "sensitive_reason": reason}, confidence=0.4, actor=actor)
    trace["domains_created"].append({"id": str(d.id), "name": name, "sensitive": sensitive, "status": d.status})
    return d


def _relate(db: Session, s: uuid.UUID, d: uuid.UUID, relation: str, touched: set[uuid.UUID]) -> dict[str, Any]:
    # domain of the relation = the domain where both entities appear most (else none: it bridges domains)
    ds = [x for x in touched if s in _domain_entities(db, x) and d in _domain_entities(db, x)]
    rel = MemoryRelation(src_entity=s, dst_entity=d, relation_enc=encrypt(db, relation), domain_id=ds[0] if ds else None)
    db.add(rel)
    db.flush()
    # cross-domain bridge → connect the domains
    sd = {x for x in db.scalars(select(OwnerMemory.domain_id).join(MemoryMention, MemoryMention.memory_id == OwnerMemory.id)
                                 .where(MemoryMention.entity_id == s)) if x}
    dd = {x for x in db.scalars(select(OwnerMemory.domain_id).join(MemoryMention, MemoryMention.memory_id == OwnerMemory.id)
                                 .where(MemoryMention.entity_id == d)) if x}
    for a_ in sd:
        for b_ in dd:
            if a_ != b_:
                _connect(db, a_, b_, f"entities related: {relation}")
    return {"relation": relation, "bridges_domains": bool(sd and dd and sd != dd)}


def _connect(db: Session, a: uuid.UUID, b: uuid.UUID, reason: str, strength: float = 0.3) -> bool:
    a, b = sorted([a, b], key=str)
    link = db.scalar(select(DomainLink).where(DomainLink.domain_a == a, DomainLink.domain_b == b))
    if link is None:
        db.add(DomainLink(domain_a=a, domain_b=b, strength=strength, reason=reason[:300]))
        _event(db, "connect", [a, b], [], {"reason": reason})
        return True
    link.strength = min(1.0, link.strength + 0.1)
    return False


def _patterns(db: Session, ids: list[uuid.UUID]) -> list[dict[str, Any]]:
    out = []
    for eid in ids:
        e = db.get(MemoryEntity, eid)
        if e and e.mentions >= T.pattern_min:
            doms = {x for x in db.scalars(select(OwnerMemory.domain_id).join(MemoryMention, MemoryMention.memory_id == OwnerMemory.id)
                                          .where(MemoryMention.entity_id == eid)) if x}
            out.append({"entity": decrypt(db, e.name_enc), "mentions": e.mentions, "domains": len(doms),
                        "pattern": "recurring across domains" if len(doms) > 1 else "recurring"})
    return out


# ================================================================================================ Domain Evolution Engine
async def evolve(db: Session, actor: str = "engine") -> dict[str, Any]:
    """Re-examine the structure: merge, split, reclassify, connect, archive. Safe to run repeatedly."""
    report: dict[str, list] = {"merged": [], "split": [], "reclassified": [], "connected": [], "archived": []}
    doms = [d for d in _active_domains(db) if d.status == "active"]
    # MERGE — two hypotheses that turned out to be one
    for i, a in enumerate(doms):
        for b in doms[i + 1:]:
            if a.status != "active" or b.status != "active" or a.sensitive != b.sensitive:
                continue
            ea, eb = _domain_entities(db, a.id), _domain_entities(db, b.id)
            jac = len(ea & eb) / len(ea | eb) if (ea | eb) else 0.0
            sim = cosine(a.centroid, b.centroid)
            if sim >= T.merge or (jac >= T.merge_entities and sim >= T.assign):
                keep, gone = (a, b) if len(_members(db, a)) >= len(_members(db, b)) else (b, a)
                report["merged"].append(merge(db, keep.id, gone.id, reason=f"similarity {sim:.2f}, shared entities {jac:.2f}", actor=actor))
    # MERGE (judgment) — the model reviews the whole structure; catches over-split domains embeddings miss
    for g in await _judge_merges(db):
        keep = db.get(MemoryDomain, g["keep"])
        for gid in g["into"]:
            gone = db.get(MemoryDomain, gid)
            if not (keep and gone and keep.status == "active" and gone.status == "active" and keep.sensitive == gone.sensitive):
                continue
            # the model's opinion is not enough on its own: the knowledge must also overlap (meaning or shared entities)
            ea, eb = _domain_entities(db, keep.id), _domain_entities(db, gone.id)
            jac = len(ea & eb) / len(ea | eb) if (ea | eb) else 0.0
            sim = cosine(keep.centroid, gone.centroid)
            if sim < T.merge and jac < 0.3:   # model opinion + strong overlap (near-identical meaning or many shared entities)
                _event(db, "update", [keep.id, gone.id], [], {"merge_rejected": g["why"], "similarity": round(sim, 3), "shared_entities": round(jac, 3)}, actor=actor)
                continue
            big, small = (keep, gone) if len(_members(db, keep)) >= len(_members(db, gone)) else (gone, keep)
            report["merged"].append(merge(db, big.id, small.id, reason=g["why"] or "same area (model review)", actor=actor))
    # SPLIT — one domain that is really two
    for d in [x for x in _active_domains(db) if x.status == "active"]:
        res = await _try_split(db, d, actor)
        if res:
            report["split"].append(res)
    # RECLASSIFY — knowledge that sits closer to another domain
    doms = [d for d in _active_domains(db) if d.status == "active" and d.centroid]
    for d in doms:
        for m in _members(db, d):
            if not m.embedding:
                continue
            own = cosine(m.embedding, d.centroid)
            other = max(((cosine(m.embedding, o.centroid), o) for o in doms if o.id != d.id and not o.sensitive), default=(0.0, None), key=lambda x: x[0])
            if other[1] is not None and other[0] - own >= T.reclassify_margin and len(_members(db, d)) > 1:
                reclassify(db, m.id, other[1].id, reason=f"closer to another domain ({other[0]:.2f} vs {own:.2f})", actor=actor)
                report["reclassified"].append(str(m.id))
    # CONNECT — domains sharing entities
    doms = [d for d in _active_domains(db) if d.status == "active"]
    for i, a in enumerate(doms):
        ea = _domain_entities(db, a.id)
        for b in doms[i + 1:]:
            shared = ea & _domain_entities(db, b.id)
            if shared and _connect(db, a.id, b.id, f"{len(shared)} shared entit(y/ies)", strength=min(1.0, 0.2 * len(shared))):
                report["connected"].append([str(a.id), str(b.id)])
    # ARCHIVE — knowledge that stopped being active
    cutoff = _now() - timedelta(days=T.archive_days)
    for d in [x for x in _active_domains(db) if x.status == "active"]:
        if _aware(d.last_activity) and _aware(d.last_activity) < cutoff:
            archive(db, d.id, reason=f"no activity for {T.archive_days} days", actor=actor)
            report["archived"].append(str(d.id))
    db.commit()
    return report


def merge(db: Session, keep_id: uuid.UUID, gone_id: uuid.UUID, reason: str = "", actor: str = "owner") -> dict[str, Any]:
    keep, gone = db.get(MemoryDomain, keep_id), db.get(MemoryDomain, gone_id)
    if not keep or not gone or keep.id == gone.id:
        raise LookupError("domain not found")
    moved = [m.id for m in _members(db, gone)]
    for m in _members(db, gone):
        m.domain_id = keep.id
    for r in db.scalars(select(MemoryRelation).where(MemoryRelation.domain_id == gone.id)):
        r.domain_id = keep.id
    for l in list(db.scalars(select(DomainLink).where((DomainLink.domain_a == gone.id) | (DomainLink.domain_b == gone.id)))):
        other = l.domain_b if l.domain_a == gone.id else l.domain_a
        db.delete(l)
        if other != keep.id:
            _connect(db, keep.id, other, l.reason, l.strength)
    gone.status, gone.parent_id = "merged", keep.id
    keep.version += 1
    keep.last_activity = _now()
    _recentre(db, keep)
    _event(db, "merge", [keep.id, gone.id], moved, {"into": decrypt(db, keep.name_enc), "from": decrypt(db, gone.name_enc), "reason": reason}, actor=actor)
    db.flush()
    return {"kept": str(keep.id), "merged": str(gone.id), "memories_moved": len(moved)}


async def _judge_merges(db: Session) -> list[dict[str, Any]]:
    doms = [d for d in _active_domains(db) if d.status == "active" and not d.sensitive][:40]
    if len(doms) < 2:
        return []
    ref = {f"D{i + 1}": d for i, d in enumerate(doms)}
    payload = [{"id": k, "name": decrypt(db, d.name_enc), "description": decrypt(db, d.description_enc) or "",
                "sample_facts": [decrypt(db, m.statement_enc)[:160] for m in _members(db, d)[:4]]} for k, d in ref.items()]
    r = await _llm(CONSOLIDATE_DOMAINS, json.dumps({"domains": payload}), max_tokens=700) or {}
    out = []
    for g in r.get("merge") or []:
        if not isinstance(g, dict) or g.get("keep") not in ref:
            continue
        into = [ref[x].id for x in g.get("into_it") or [] if x in ref and x != g["keep"]]
        if into:
            out.append({"keep": ref[g["keep"]].id, "into": into, "why": str(g.get("why") or "")[:200]})
    return out


async def _try_split(db: Session, d: MemoryDomain, actor: str) -> dict[str, Any] | None:
    mems = [m for m in _members(db, d) if m.embedding]
    if len(mems) < T.split_min:
        return None
    # 2-means seeded with the two most distant memories
    a, b = min(((x, y) for i, x in enumerate(mems) for y in mems[i + 1:]), key=lambda p: cosine(p[0].embedding, p[1].embedding))
    ca, cb = a.embedding, b.embedding
    for _ in range(8):
        ga = [m for m in mems if cosine(m.embedding, ca) >= cosine(m.embedding, cb)]
        gb = [m for m in mems if m not in ga]
        if not ga or not gb:
            return None
        ca = [sum(c) / len(ga) for c in zip(*[m.embedding for m in ga])]
        cb = [sum(c) / len(gb) for c in zip(*[m.embedding for m in gb])]
    if min(len(ga), len(gb)) < 2 or cosine(ca, cb) >= T.split_gap:
        return None
    return await split(db, d.id, [m.id for m in gb], reason=f"two distinct clusters (similarity {cosine(ca, cb):.2f})", actor=actor)


async def split(db: Session, domain_id: uuid.UUID, memory_ids: list[uuid.UUID], reason: str = "", actor: str = "owner") -> dict[str, Any]:
    d = db.get(MemoryDomain, domain_id)
    if d is None:
        raise LookupError("domain not found")
    mems = [m for m in _members(db, d) if m.id in set(memory_ids)]
    if not mems or len(mems) == len(_members(db, d)):
        raise ValueError("a split must move some, but not all, memories")
    trace: dict[str, Any] = {"domains_created": []}
    new = await _create_domain(db, [decrypt(db, m.statement_enc) for m in mems], d.sensitive, "", trace, actor=actor)
    new.parent_id, new.permissions, new.authorized = d.id, dict(d.permissions or {}), d.authorized
    new.status = d.status
    for m in mems:
        m.domain_id = new.id
    _recentre(db, d)
    _recentre(db, new)
    d.version += 1
    _event(db, "split", [d.id, new.id], [m.id for m in mems], {"from": decrypt(db, d.name_enc), "new": decrypt(db, new.name_enc), "reason": reason}, actor=actor)
    db.flush()
    return {"from": str(d.id), "new": str(new.id), "new_name": decrypt(db, new.name_enc), "memories_moved": len(mems)}


def reclassify(db: Session, memory_id: uuid.UUID, domain_id: uuid.UUID, reason: str = "", actor: str = "owner") -> dict[str, Any]:
    m, d = db.get(OwnerMemory, memory_id), db.get(MemoryDomain, domain_id)
    if m is None or d is None:
        raise LookupError("memory or domain not found")
    old = m.domain_id
    m.domain_id = d.id
    for x in (db.get(MemoryDomain, old) if old else None, d):
        if x:
            _recentre(db, x)
    _event(db, "reclassify", [old, d.id] if old else [d.id], [m.id], {"reason": reason}, actor=actor)
    db.flush()
    return {"memory": str(m.id), "from": str(old) if old else None, "to": str(d.id)}


def archive(db: Session, domain_id: uuid.UUID, reason: str = "", actor: str = "owner") -> dict[str, Any]:
    d = db.get(MemoryDomain, domain_id)
    if d is None:
        raise LookupError("domain not found")
    d.status = "archived"
    _event(db, "archive", [d.id], [], {"reason": reason}, actor=actor)
    db.flush()
    return {"archived": str(d.id)}


def update_domain(db: Session, domain_id: uuid.UUID, *, name: str | None = None, description: str | None = None,
                  permissions: dict[str, bool] | None = None, status: str | None = None, actor: str = "owner") -> dict[str, Any]:
    d = db.get(MemoryDomain, domain_id)
    if d is None:
        raise LookupError("domain not found")
    before = _domain_dict(db, d)
    if name:
        d.name_enc = encrypt(db, name[:80])
    if description is not None:
        d.description_enc = encrypt(db, description[:300])
    if permissions:
        if d.sensitive and not d.authorized and any(permissions.values()):
            raise PermissionError("authorize this sensitive domain first")
        d.permissions = {**(d.permissions or {}), **{k: bool(v) for k, v in permissions.items() if k in PERMISSIONS}}
    if status in {"active", "archived"}:
        d.status = status if not (d.sensitive and not d.authorized) else d.status
    d.version += 1
    _event(db, "update", [d.id], [], {"before": {k: before[k] for k in ("name", "permissions", "status")},
                                      "after": {"name": name, "permissions": permissions, "status": status}}, actor=actor)
    db.commit()
    return _domain_dict(db, d)


def authorize(db: Session, domain_id: uuid.UUID, allow: bool, actor: str = "owner") -> dict[str, Any]:
    """Owner decision on a sensitive domain. Allow → held items become usable; deny → held items are deleted."""
    d = db.get(MemoryDomain, domain_id)
    if d is None:
        raise LookupError("domain not found")
    held = list(db.scalars(select(OwnerMemory).where(OwnerMemory.domain_id == d.id, OwnerMemory.status == "held")))
    if allow:
        d.authorized, d.status = True, "active"
        d.permissions = {**default_permissions(db)}
        for m in held:
            m.status = "active"
        _event(db, "authorize", [d.id], [m.id for m in held], {"allowed": True}, actor=actor)
    else:
        for m in held:
            db.execute(delete(MemoryMention).where(MemoryMention.memory_id == m.id))
            db.delete(m)
        d.status, d.permissions = "archived", {p: False for p in PERMISSIONS}
        _event(db, "authorize", [d.id], [], {"allowed": False, "deleted_items": len(held)}, actor=actor)
    db.commit()
    return {"domain": str(d.id), "allowed": allow, "items": len(held)}


# ================================================================================================ reading
def domains(db: Session, include_inactive: bool = False) -> list[dict[str, Any]]:
    stmt = select(MemoryDomain)
    if not include_inactive:
        stmt = stmt.where(MemoryDomain.status.in_(["active", "pending_authorization"]))
    counts = dict(db.execute(select(OwnerMemory.domain_id, func.count()).where(OwnerMemory.status.in_(["active", "needs_confirmation", "held"]))
                             .group_by(OwnerMemory.domain_id)).all())
    out = []
    for d in db.scalars(stmt.order_by(MemoryDomain.created_at)):
        row = _domain_dict(db, d, {"memories": counts.get(d.id, 0), "entities": len(_domain_entities(db, d.id))})
        if d.sensitive and not d.authorized:
            row["description"] = "Sensitive information was noticed. Nothing is used until you decide."
        out.append(row)
    links = [{"a": str(l.domain_a), "b": str(l.domain_b), "strength": round(l.strength, 2), "reason": l.reason}
             for l in db.scalars(select(DomainLink))]
    return out if not links else out + [{"_links": links}]


def domain_detail(db: Session, domain_id: uuid.UUID) -> dict[str, Any]:
    d = db.get(MemoryDomain, domain_id)
    if d is None:
        raise LookupError("domain not found")
    mems = list(db.scalars(select(OwnerMemory).where(OwnerMemory.domain_id == d.id).order_by(OwnerMemory.first_observed.desc())))
    ent_ids = _domain_entities(db, d.id)
    ents = [db.get(MemoryEntity, e) for e in ent_ids]
    rels = list(db.scalars(select(MemoryRelation).where((MemoryRelation.src_entity.in_(ent_ids)) | (MemoryRelation.domain_id == d.id)))) if ent_ids else []
    name = {e.id: decrypt(db, e.name_enc) for e in ents if e}
    for r in rels:
        for x in (r.src_entity, r.dst_entity):
            if x not in name:
                e = db.get(MemoryEntity, x)
                name[x] = decrypt(db, e.name_enc) if e else "?"
    hist = [e for e in db.scalars(select(DomainEvent).order_by(DomainEvent.id.desc()).limit(500)) if str(d.id) in (e.domain_ids or [])]
    return {**_domain_dict(db, d),
            "memories": [{"id": str(m.id), "statement": decrypt(db, m.statement_enc), "type": m.memory_type, "status": m.status,
                          "confidence": round(m.confidence, 2), "first_observed": m.first_observed.isoformat(),
                          "superseded_by": str(m.superseded_by) if m.superseded_by else None} for m in mems],
            "entities": [{"id": str(e.id), "name": decrypt(db, e.name_enc), "kind": e.kind, "mentions": e.mentions} for e in ents if e],
            "relations": [{"src": name.get(r.src_entity), "relation": decrypt(db, r.relation_enc), "dst": name.get(r.dst_entity),
                           "valid_from": r.valid_from.isoformat(), "valid_to": r.valid_to.isoformat() if r.valid_to else None} for r in rels],
            "history": [event_dict(db, e) for e in hist]}


def event_dict(db: Session, e: DomainEvent) -> dict[str, Any]:
    return {"id": e.id, "ts": e.ts.isoformat(), "action": e.action, "domains": e.domain_ids, "memories": e.memory_ids,
            "actor": e.actor, "confidence": round(e.confidence, 2), "detail": decrypt(db, e.detail_enc) or {}}


def history(db: Session, limit: int = 200) -> list[dict[str, Any]]:
    return [event_dict(db, e) for e in db.scalars(select(DomainEvent).order_by(DomainEvent.id.desc()).limit(limit))]


def usable_domain_ids(db: Session, permission: str) -> list[uuid.UUID]:
    """Domains whose owner permissions allow `permission` — never unauthorized sensitive ones."""
    return [d.id for d in db.scalars(select(MemoryDomain).where(MemoryDomain.status == "active", MemoryDomain.authorized.is_(True)))
            if (d.permissions or {}).get(permission)]
