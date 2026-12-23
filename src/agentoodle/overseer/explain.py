"""Explanations on demand ("why do you think that?") and one-click corrections.

why(kind, id) traces any piece of the Overseer's knowledge back to where it came from:
  memory      who said it / where it was observed, when, how sure, the domain it was filed in and why, the facts it
              replaced, the areas and level it was mapped to, links (news, contradictions, causes), its shelf life
  world       the news/market items it was built from (with links), its history on the same subject
  impact      the world fact and the owner fact it connects, severity, the second opinion
  link        both sides, how it was found, the second opinion
  prediction  its basis, the rule or evidence that settles it, raw vs calibrated probability, the outcome
  decision    the situation, the options, the playbook, the devil's advocate, the proposals and their verdicts
Each answer has "because": plain sentences, and "sources": what they rest on.

Corrections are one call each: fix a fact's wording (keeps its domain, entities and history), say it is wrong
(revoked), move it to other areas / another level, or fix a world fact.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from agentoodle.overseer.vault.store import (DomainEvent, KnowledgeLink, MemoryDomain, MemoryEntity, MemoryMention,
                                             OwnerMemory, OwnerMemoryEdge, Prediction, WorldFact, decrypt, encrypt,
                                             state_get, state_put)

SOURCE_WORDS = {"owner": "you told me", "conversation": "I concluded it from our conversation", "behaviour": "I observed it in your activity",
                "outcome": "I learned it from how my decisions turned out", "calendar": "I read it in your calendar",
                "email": "I read it in your email (sender and subject only)", "messages": "I read it in your connected chats"}
TYPE_WORDS = {"explicit": "a fact you stated", "observation": "something I observed (needs your confirmation)",
              "inference": "my own conclusion (needs your confirmation)", "temporary": "a time-limited fact"}


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()


def _links_for(db: Session, ref: str) -> list[dict[str, Any]]:
    from agentoodle.overseer.vault.quality import link_dict
    return [link_dict(db, k) for k in db.scalars(select(KnowledgeLink).where(or_(KnowledgeLink.a_id == ref, KnowledgeLink.b_id == ref))
                                                .order_by(KnowledgeLink.created_at.desc()).limit(20))]


def _areas_of(db: Session, mid: str) -> dict[str, Any]:
    labels = ((state_get(db, "coverage_labels") or {}).get("labels") or {}).get(mid) or {}
    over = (state_get(db, "coverage_overrides", {}) or {}).get(mid) or {}
    return {"areas": over.get("areas") or labels.get("areas") or [], "level": over.get("level") or labels.get("level"),
            "set_by": "you" if over else ("my labelling" if labels else "not mapped yet")}


# ============================================================================================ memory
def why_memory(db: Session, mid: uuid.UUID) -> dict[str, Any]:
    from agentoodle.overseer.vault.quality import shelf_life
    m = db.get(OwnerMemory, mid)
    if m is None:
        raise LookupError("memory not found")
    st = str(decrypt(db, m.statement_enc) or "")
    d = db.get(MemoryDomain, m.domain_id) if m.domain_id else None
    dname = str(decrypt(db, d.name_enc) or "") if d else ""
    because = [f"It is {TYPE_WORDS.get(m.memory_type, m.memory_type)}; {SOURCE_WORDS.get(m.source, 'source: ' + m.source)}, "
               f"first on {_iso(m.first_observed)[:10]}."]
    if m.last_confirmed:
        because.append(f"You last confirmed it on {_iso(m.last_confirmed)[:10]}.")
    because.append(f"My confidence: {m.confidence:.0%}." + (" It is waiting for your confirmation." if m.status == "needs_confirmation" else ""))
    events = []
    for e in db.scalars(select(DomainEvent).order_by(DomainEvent.ts.desc()).limit(400)):
        if str(mid) in (e.memory_ids or []):
            det = decrypt(db, e.detail_enc) if e.detail_enc else None
            events.append({"when": _iso(e.ts), "action": e.action, "by": e.actor,
                           "why": (det.get("reason") or det.get("why") or "") if isinstance(det, dict) else str(det or "")[:200]})
    if dname:
        filed = next((x for x in reversed(events) if x["action"] in {"discover", "create", "reclassify"} or
                      (x["action"] == "update" and x["by"] != "owner")), None)
        because.append(f"Filed under '{dname}'" + (f" because: {filed['why'][:200]}" if filed and filed["why"] else "") + ".")
    fixed = next((x for x in events if x["by"] == "owner"), None)
    if fixed:
        because.append(f"You corrected it on {str(fixed['when'])[:10]} ({fixed['why']}).")
    replaced = [str(decrypt(db, o.statement_enc) or "") for o in db.scalars(select(OwnerMemory).where(OwnerMemory.superseded_by == mid))]
    if replaced:
        because.append("It replaced: " + " | ".join(f"“{r[:120]}”" for r in replaced))
    ev = decrypt(db, m.evidence_enc) if m.evidence_enc else []
    ents = [str(decrypt(db, e.name_enc) or "") for e in db.scalars(select(MemoryEntity).join(
        MemoryMention, MemoryMention.entity_id == MemoryEntity.id).where(MemoryMention.memory_id == mid))]
    kind, days = shelf_life(db, mid)
    mapping = _areas_of(db, str(mid))
    links = _links_for(db, str(mid))
    for k in links[:4]:
        because.append({"world_link": "News touches it: ", "contradiction": "Something conflicts with it: ",
                        "causal": "Cause/effect: "}.get(k["kind"], "") + k["note"][:200])
    return {"kind": "memory", "id": str(mid), "statement": st, "status": m.status, "type": m.memory_type, "source": m.source,
            "confidence": round(m.confidence, 2), "domain": {"id": str(d.id), "name": dname} if d else None,
            "first_observed": _iso(m.first_observed), "last_confirmed": _iso(m.last_confirmed), "expires": _iso(m.expires),
            "shelf_life": {"kind": kind, "days": days}, "entities": ents, "evidence": ev if isinstance(ev, list) else [ev],
            "mapping": mapping, "history": events[:15], "replaced": replaced, "links": links, "because": because,
            "sources": [SOURCE_WORDS.get(m.source, m.source)] + [str(x) for x in (ev if isinstance(ev, list) else [ev])][:5]}


# ============================================================================================ world
def why_world(db: Session, main_db: Session, wid: uuid.UUID) -> dict[str, Any]:
    from agentoodle.overseer.models import WorldItem
    w = db.get(WorldFact, wid)
    if w is None:
        raise LookupError("world fact not found")
    st = str(decrypt(db, w.statement_enc) or "")
    items = [{"title": i.title, "source": i.source, "url": i.url if not i.url.startswith(("market:", "test:")) else "",
              "seen": _iso(i.seen_at), "data": {k: v for k, v in (i.data or {}).items() if k in ("value", "change_pct", "as_of", "symbol")}}
             for i in main_db.scalars(select(WorldItem).where(WorldItem.url.in_(w.sources or [""])))]
    hist = [{"statement": str(decrypt(db, h.statement_enc) or ""), "status": h.status, "from": _iso(h.first_seen)}
            for h in db.scalars(select(WorldFact).where(WorldFact.subject == w.subject, WorldFact.id != w.id)
                                .order_by(WorldFact.first_seen.desc()).limit(10))]
    because = [f"Built from {len(items) or len(w.sources or [])} feed item(s) on {_iso(w.first_seen)[:10]} by my daily world summary; "
               "every number in it had to appear in those items."]
    because += [f"Source: {i['source']} — {i['title'][:160]}" for i in items[:5]]
    if hist:
        because.append(f"It updates {len(hist)} earlier version(s) on the same subject ('{w.subject}').")
    return {"kind": "world", "id": str(wid), "statement": st, "subject": w.subject, "area": w.area, "level": w.level,
            "status": w.status, "first_seen": _iso(w.first_seen), "items": items, "history": hist,
            "links": _links_for(db, str(wid)), "because": because, "sources": [i["url"] or i["title"] for i in items]}


def why_impact(db: Session, index: int) -> dict[str, Any]:
    wd = state_get(db, "world_digest") or {}
    imps = wd.get("impacts") or []
    if not 0 <= index < len(imps):
        raise LookupError("impact note not found")
    i = imps[index]
    fact = next((x for x in db.scalars(select(WorldFact).where(WorldFact.subject == i.get("subject"), WorldFact.status == "active"))), None)
    mine = None
    for m in db.scalars(select(OwnerMemory).where(OwnerMemory.status.in_(["active", "needs_confirmation"]))):
        if (i.get("known_fact") or "@@").lower() in str(decrypt(db, m.statement_enc) or "").lower():
            mine = m
            break
    op = i.get("second_opinion") or {}
    because = [f"World: {str(decrypt(db, fact.statement_enc)) if fact else i.get('subject')}",
               f"What I know about you: “{i.get('known_fact')}”",
               f"So: {i.get('note')} (severity {i.get('severity')}, {i.get('confidence', 0.5):.0%} sure)"]
    if op:
        because.append(f"Second opinion ({op.get('checker')}): {op.get('verdict')}" + (f" — {'; '.join(op.get('problems') or [])}" if op.get("problems") else ""))
    return {"kind": "impact", "index": index, **i, "world_fact_id": str(fact.id) if fact else None,
            "memory_id": str(mine.id) if mine else None, "made": wd.get("at"), "because": because,
            "sources": [x for x in ([str(fact.id)] if fact else []) + ([str(mine.id)] if mine else [])]}


def why_link(db: Session, lid: uuid.UUID) -> dict[str, Any]:
    from agentoodle.overseer.vault.quality import link_dict
    k = db.get(KnowledgeLink, lid)
    if k is None:
        raise LookupError("link not found")
    d = link_dict(db, k)
    how = {"named": "the news names something your fact is about", "similarity": "they are close in meaning",
           "local judge": "the local model judged that both cannot be true", "local model": "the local model inferred it from these two facts"}
    because = [f"{d['a']['type']}: “{d['a']['text'][:200]}”", f"{d['b']['type']}: “{d['b']['text'][:200]}”",
               f"Found because {how.get(d['detail'].get('method', ''), d['detail'].get('method', 'of a check'))}; {d['note']}"]
    op = d["detail"].get("second_opinion")
    if op:
        because.append(f"Second opinion ({op.get('checker')}): {op.get('verdict')}")
    return {**d, "because": because, "sources": [d["a"]["id"], d["b"]["id"]]}


def why_prediction(db: Session, pid: uuid.UUID) -> dict[str, Any]:
    from agentoodle.overseer.reasoning import prediction_dict
    p = db.get(Prediction, pid)
    if p is None:
        raise LookupError("forecast not found")
    d = prediction_dict(db, p)
    raw = (p.detail or {}).get("raw_probability")
    c = d["check"]
    because = [f"Basis: {d['basis']}",
               f"I said {d['probability']:.0%}" + (f" (the model said {raw:.0%}; corrected by my calibration record)" if raw and abs(raw - d["probability"]) > 0.005 else ""),
               ("Settled by a rule on market data: " + f"{c.get('symbol')} {c.get('op')} {c.get('value')}") if c.get("type") == "market"
               else f"Settled by the news that arrives before {d['resolve_by'][:10]}: {c.get('how', '')}"]
    op = (p.detail or {}).get("second_opinion") or {}
    if op:
        because.append(f"Second opinion ({op.get('checker')}): {op.get('verdict')}")
    if d["status"] != "open":
        because.append(f"Outcome: {d['status']} — {d['resolution']}")
    return {**d, "because": because, "sources": [d["basis"]]}


def why_decision(main_db: Session, did: uuid.UUID) -> dict[str, Any]:
    from agentoodle.overseer.models import OverseerDecision, OverseerProposal
    d = main_db.get(OverseerDecision, did)
    if d is None:
        raise LookupError("decision not found")
    props = [{"action": p.action, "target": p.target, "status": p.status, "reason": p.reason, "class": p.permission_class, "risk": p.risk}
             for p in main_db.scalars(select(OverseerProposal).where(OverseerProposal.decision_id == did))]
    because = [f"Situation: {d.situation[:300]}", f"Playbook: {d.playbook}; options considered: {', '.join(map(str, d.considered)) or 'none'}",
               f"Chose: {d.chosen} — {d.justification[:300]}", f"Confidence {d.confidence:.0%}; expected: {d.expected_result or '—'}"]
    if d.devils_advocate:
        because.append(f"Devil's advocate: {d.devils_advocate[:300]}")
    because += [f"Proposal {p['action']} {p['target']}: {p['status']} (class {p['class']}, risk {p['risk']})" for p in props]
    return {"kind": "decision", "id": str(did), "outcome": d.outcome, "because": because, "proposals": props,
            "sources": list(d.event_ids or [])}


# ============================================================================================ corrections
def correct_memory(db: Session, mid: uuid.UUID, statement: str) -> dict[str, Any]:
    """Replace a fact's wording in one step. Keeps its domain, entities and history; the old version is superseded."""
    from agentoodle.overseer.vault.memory_storage import embed
    old = db.get(OwnerMemory, mid)
    if old is None:
        raise LookupError("memory not found")
    statement = statement.strip()
    if not statement:
        raise ValueError("write the corrected fact")
    new = OwnerMemory(category=old.category, domain_id=old.domain_id, memory_type="explicit", statement_enc=encrypt(db, statement),
                      evidence_enc=encrypt(db, [f"your correction of {mid}"]), confidence=1.0, source="owner", status="active",
                      owner_consent=True, last_confirmed=datetime.now(timezone.utc), embedding=embed(statement), expires=old.expires)
    db.add(new)
    db.flush()
    for mm in db.scalars(select(MemoryMention).where(MemoryMention.memory_id == mid)):
        db.merge(MemoryMention(memory_id=new.id, entity_id=mm.entity_id))
    old.status, old.superseded_by = "superseded", new.id
    db.add(OwnerMemoryEdge(src=new.id, dst=old.id, relation="supersedes"))
    ov = state_get(db, "coverage_overrides", {}) or {}
    if str(mid) in ov:
        ov[str(new.id)] = ov.pop(str(mid))
        state_put(db, "coverage_overrides", ov)
    cache = state_get(db, "coverage_labels") or {}
    if isinstance(cache, dict) and str(mid) in (cache.get("labels") or {}):     # keep its area/level until re-studied
        cache["labels"][str(new.id)] = cache["labels"][str(mid)]
        state_put(db, "coverage_labels", cache)
    for k in db.scalars(select(KnowledgeLink).where(or_(KnowledgeLink.a_id == str(mid), KnowledgeLink.b_id == str(mid)),
                                                    KnowledgeLink.kind == "contradiction", KnowledgeLink.status == "open")):
        k.status = "resolved"       # the owner settled it
    db.add(DomainEvent(action="update", domain_ids=[str(old.domain_id)] if old.domain_id else [], memory_ids=[str(mid), str(new.id)],
                       actor="owner", detail_enc=encrypt(db, {"reason": "owner corrected the wording"}), confidence=1.0))
    db.commit()
    return {"id": str(new.id), "replaces": str(mid), "statement": statement}


def wrong_memory(db: Session, mid: uuid.UUID) -> dict[str, Any]:
    """'This is wrong': stop using it (revoked; kept in the history). One click."""
    m = db.get(OwnerMemory, mid)
    if m is None:
        raise LookupError("memory not found")
    m.status = "revoked"
    for k in db.scalars(select(KnowledgeLink).where(or_(KnowledgeLink.a_id == str(mid), KnowledgeLink.b_id == str(mid)),
                                                    KnowledgeLink.status == "open")):
        k.status = "resolved"
    db.add(DomainEvent(action="update", domain_ids=[str(m.domain_id)] if m.domain_id else [], memory_ids=[str(mid)], actor="owner",
                       detail_enc=encrypt(db, {"reason": "owner said this is wrong"}), confidence=1.0))
    db.commit()
    return {"id": str(mid), "status": m.status}


def correct_world(db: Session, wid: uuid.UUID, statement: str | None = None, area: str | None = None,
                  level: str | None = None, wrong: bool = False) -> dict[str, Any]:
    from agentoodle.overseer.vault.coverage import _leaves, _match, model
    w = db.get(WorldFact, wid)
    if w is None:
        raise LookupError("world fact not found")
    if wrong:
        w.status = "expired"
    if statement:
        w.statement_enc = encrypt(db, statement.strip())
        w.sources = list(w.sources or []) + ["owner correction"]
    if area:
        got = _match(area, [a["name"] for a in _leaves(model())])
        if not got:
            raise ValueError("unknown area")
        w.area = got
    if level:
        w.level = level.upper()[:2]
    db.commit()
    return {"id": str(wid), "status": w.status, "area": w.area, "level": w.level}
