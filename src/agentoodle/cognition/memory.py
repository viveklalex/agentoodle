"""Phase 0 — one memory: an append-only episodic log and a bitemporal world graph.

Every memory type is a view of these two tables:
- episodic  = Episode rows (what happened, when, seen by which sensor);
- semantic  = current Facts (valid_to is NULL) between Entities;
- historical = Facts as of any moment (`facts_about(..., as_of=...)`): a changed fact is closed, never overwritten;
- associative = spreading activation over Fact edges, seeded by meaning (embeddings) and by name (`recall`);
- procedural = Skill rows (skills.py); working memory = the episodes attention selected (attention.py).
Existing stores (agent memory, finished jobs, chats, the profile, the knowledge catalog) are mirrored in by `sync`.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

import numpy as np
from sqlalchemy import String, cast, func, literal, or_, select, union_all
from sqlalchemy import text as sql
from sqlalchemy.orm import Session, undefer

from agentoodle.cognition.models import Cursor, Entity, Episode, Fact, utcnow
from agentoodle.evomind.listed import listed

EntityRef = "Entity | uuid.UUID | str | tuple[str, str] | tuple[str, str, str]"


# Structural relations of the world graph (upper case). Model-extracted attributes keep snake_case predicates.
CONTAINS, DEPENDS_ON, MODIFIES, DISCUSSED_IN, IMPLEMENTED_BY, RELATED_TO, RESOLVED_BY, WORKS_ON = (
    "CONTAINS", "DEPENDS_ON", "MODIFIES", "DISCUSSED_IN", "IMPLEMENTED_BY", "RELATED_TO", "RESOLVED_BY", "WORKS_ON")
RELATIONS = (CONTAINS, DEPENDS_ON, MODIFIES, DISCUSSED_IN, IMPLEMENTED_BY, RELATED_TO, RESOLVED_BY, WORKS_ON)
PATH_KINDS = {"file", "folder", "directory", "project", "repo"}

from agentoodle.cognition.scrub import scrub  # noqa: E402,F401  (re-exported: mem.scrub)
from agentoodle.timeutil import aware as _aware


def norm_key(kind: str, key: str) -> str:
    key = str(key or "").strip()
    if kind in PATH_KINDS:
        return key.replace("\\", "/").rstrip("/").lower()
    return re.sub(r"\s+", " ", key).lower()[:400]


def content_hash(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()


# ---------------------------------------------------------------------------------------------------------- entities
def entity(db: Session, kind: str, key: str, name: str | None = None, attrs: dict[str, Any] | None = None,
           touch: bool = True) -> Entity:
    """The entity (kind, key), created on first sight; merged entities resolve to the one they were merged into."""
    k = norm_key(kind, key)
    row = db.scalar(select(Entity).where(Entity.kind == kind, Entity.key == k))
    if row is None:
        row = Entity(kind=kind, key=k, name=(name or key)[:400], attrs=dict(attrs or {}), aliases=[])
        db.add(row)
        db.flush()
    else:
        if attrs:
            row.attrs = {**(row.attrs or {}), **attrs}
        if name and name != row.name and name not in (row.aliases or []):
            row.aliases = list(row.aliases or [])[-19:] + [name[:200]]
    seen = set()
    while row.merged_into and row.merged_into not in seen:
        seen.add(row.id)
        nxt = db.get(Entity, row.merged_into)
        if nxt is None:
            break
        row = nxt
    if touch:
        row.last_seen = utcnow()
        row.activation = float(row.activation or 0.0) + 1.0
    return row


def resolve(db: Session, ref: Any) -> Entity | None:
    if isinstance(ref, Entity):
        return ref
    if isinstance(ref, tuple):
        return entity(db, ref[0], ref[1], ref[2] if len(ref) > 2 else None)
    try:
        return db.get(Entity, ref if isinstance(ref, uuid.UUID) else uuid.UUID(str(ref)))
    except (ValueError, TypeError):
        return None


# ---------------------------------------------------------------------------------------------------------- episodes
def record(db: Session, source: str, kind: str, summary: str, data: dict[str, Any] | None = None,
           entities: Iterable[Any] = (), severity: int = 1, chash: str | None = None, ts: datetime | None = None) -> Episode:
    """Append an episode. The same content (hash) of the same kind is recorded once."""
    if chash:
        same = db.scalar(select(Episode).where(Episode.content_hash == chash, Episode.kind == kind).limit(1))
        if same is not None:
            return same
    ents = [e for e in (resolve(db, r) for r in entities) if e is not None]
    ep = Episode(source=source[:40], kind=kind[:60], summary=summary, data=dict(data or {}),
                 entities=list(dict.fromkeys(str(e.id) for e in ents)), severity=max(0, min(5, int(severity))),
                 content_hash=chash, ts=ts or utcnow())
    db.add(ep)
    db.flush()
    return ep


# ---------------------------------------------------------------------------------------------------------- facts
def assert_fact(db: Session, subject: Any, predicate: str, obj: Any = None, value: Any = None, *, confidence: float = 0.8,
                source: str = "core", episode: Episode | None = None, functional: bool = True,
                valid_from: datetime | None = None) -> Fact:
    """Record that subject —predicate→ object/value is true from now (or valid_from).

    functional=True: a subject has ONE current value for this predicate, so a different value closes the old fact
    (valid_to, superseded_by) — history is kept and a changed fact is never silently stale. The same value again
    only reinforces it (confidence up, episode added)."""
    subj = resolve(db, subject)
    if subj is None:
        raise ValueError("unknown subject")
    target = resolve(db, obj) if obj is not None else None
    now = valid_from or utcnow()
    current = list(db.scalars(select(Fact).where(Fact.subject_id == subj.id, Fact.predicate == predicate,
                                                 Fact.valid_to.is_(None))))
    for f in current:
        same = (target is not None and f.object_id == target.id) or (target is None and f.object_id is None and f.value == value)
        if same:
            f.confidence = min(0.99, max(f.confidence, confidence) + (1 - max(f.confidence, confidence)) * 0.2)
            if episode is not None and str(episode.id) not in (f.episode_ids or []):
                f.episode_ids = list(f.episode_ids or [])[-29:] + [str(episode.id)]
            return f
    new = Fact(subject_id=subj.id, predicate=predicate[:80], object_id=target.id if target else None, value=value,
               confidence=max(0.0, min(1.0, confidence)), valid_from=now, source=source[:60],
               episode_ids=[str(episode.id)] if episode is not None else [])
    db.add(new)
    db.flush()
    if functional:
        for f in current:
            f.valid_to, f.superseded_by = now, new.id
            _maybe_conflict(db, subj, f, new)
    return new


def _maybe_conflict(db: Session, subj: Entity, old: Fact, new: Fact) -> None:
    """A confident, recent fact from ANOTHER source being contradicted is a conflict worth attention (the newer one
    stays current; both remain in history). An update from the same source is just change, not contradiction."""
    if old.source == new.source or old.source in {"perception", "git"} or old.confidence < 0.7:
        return
    vf = old.valid_from if old.valid_from.tzinfo else old.valid_from.replace(tzinfo=timezone.utc)
    if utcnow() - vf > timedelta(days=30):
        return
    record(db, "core", "fact.conflict",
           f"Conflicting information about {subj.name}: '{old.predicate}' was {describe(db, old)} ({old.source}), "
           f"now {describe(db, new)} ({new.source})",
           {"conflict": True, "old_fact": str(old.id), "new_fact": str(new.id), "predicate": old.predicate},
           entities=[subj], severity=2)


def replace_relations(db: Session, subject: Any, predicate: str, objects: Iterable[Any], *, source: str,
                      episode: Episode | None = None, confidence: float = 0.9) -> int:
    """Set the CURRENT set of `predicate` relations from `subject` (by this source) to exactly `objects`: new ones are
    asserted, ones no longer true are closed (kept in history). Used when a file is re-read after a change."""
    subj = resolve(db, subject)
    if subj is None:
        return 0
    targets = {t.id: t for t in (resolve(db, o) for o in objects) if t is not None}
    closed = 0
    now = utcnow()
    for f in db.scalars(select(Fact).where(Fact.subject_id == subj.id, Fact.predicate == predicate,
                                           Fact.valid_to.is_(None), Fact.source == source[:60])):
        if f.object_id not in targets:
            f.valid_to = now
            closed += 1
    for t in targets.values():
        assert_fact(db, subj, predicate, t, source=source, episode=episode, functional=False, confidence=confidence)
    return closed


def close_all(db: Session, ent: Any, keep: Iterable[str] = ("exists",)) -> int:
    """The entity is gone (file deleted): every current fact about it ends now; history keeps them."""
    e = resolve(db, ent)
    if e is None:
        return 0
    n, now, keep = 0, utcnow(), set(keep)
    for f in db.scalars(select(Fact).where(Fact.valid_to.is_(None), or_(Fact.subject_id == e.id, Fact.object_id == e.id))):
        if f.predicate in keep and f.subject_id == e.id:
            continue
        f.valid_to = now
        n += 1
    return n


def facts_about(db: Session, ent: Any, as_of: datetime | None = None, predicate: str | None = None,
                both_directions: bool = True) -> list[Fact]:
    """Facts true at `as_of` (default: now) where the entity is the subject (or the object)."""
    e = resolve(db, ent)
    if e is None:
        return []
    cond = or_(Fact.subject_id == e.id, Fact.object_id == e.id) if both_directions else (Fact.subject_id == e.id)
    stmt = select(Fact).where(cond)
    if predicate:
        stmt = stmt.where(Fact.predicate == predicate)
    rows = list(db.scalars(stmt))
    at = _aware(as_of) or utcnow()
    return [f for f in rows if _aware(f.valid_from) <= at and (f.valid_to is None or _aware(f.valid_to) > at)]


def first_facts(db: Session, ids: list[uuid.UUID], each: int = 8) -> dict[uuid.UUID, tuple[list[Fact], int]]:
    """For each of these entities the first few facts that hold now, and how many there are. One question to the database: a thing that has five thousand was read whole for eight of them."""
    now = utcnow()
    holds = (Fact.valid_from <= now, or_(Fact.valid_to.is_(None), Fact.valid_to > now))
    sides = union_all(select(Fact.id, Fact.subject_id.label("thing"), Fact.valid_from).where(Fact.subject_id.in_(ids), *holds),
                      select(Fact.id, Fact.object_id.label("thing"), Fact.valid_from).where(Fact.object_id.in_(ids), Fact.object_id != Fact.subject_id, *holds)).subquery()
    in_order = select(sides.c.id, sides.c.thing, func.row_number().over(partition_by=sides.c.thing, order_by=(sides.c.valid_from, sides.c.id)).label("place"),
                      func.count().over(partition_by=sides.c.thing).label("many")).subquery()
    picked = db.execute(select(in_order).where(in_order.c.place <= each).order_by(in_order.c.thing, in_order.c.place)).all()
    facts = {f.id: f for f in db.scalars(select(Fact).where(Fact.id.in_({p.id for p in picked})))}
    out: dict[uuid.UUID, tuple[list[Fact], int]] = {}
    for p in picked:
        out.setdefault(p.thing, ([], p.many))[0].append(facts[p.id])
    return out


def near(db: Session, ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, Entity]:
    """These entities, read together. As long as the answer is held, `db.get` finds each of them without asking the database again."""
    want = list({i for i in ids if i is not None})
    return {e.id: e for i in range(0, len(want), 1000) for e in db.scalars(select(Entity).where(Entity.id.in_(want[i:i + 1000])))}


def describe(db: Session, f: Fact) -> str:
    s = db.get(Entity, f.subject_id)
    o = db.get(Entity, f.object_id) if f.object_id else None
    obj = o.name if o else json.dumps(f.value, ensure_ascii=False, default=str)[:200]
    return f"{s.name if s else '?'} {f.predicate.replace('_', ' ')} {obj}"


# ---------------------------------------------------------------------------------------------------------- recall
SHORT = 160                  # characters; the pieces of a longer text are too many to look up one by one


# One look into the index for each piece. Asked with one long list instead, the database expects to find nearly everything and reads all of the names, a tenth of a second.
_NAMED = sql(" UNION ALL ".join(f"""SELECT e.id, e.name, e.last_seen FROM unnest(CAST(:{given} AS text[])) AS piece, LATERAL (
    SELECT id, name, last_seen FROM cog_entities WHERE merged_into IS NULL AND name <> '' AND {part} = piece OFFSET 0) AS e""" for given, part in (
    ("pieces", "left(lower(name), 300)"), ("words", "left(lower(split_part(name, '/', -1)), 300)"))))


def _seed_by_name(db: Session, text: str, limit: int = 40) -> dict[uuid.UUID, float]:
    """Entities whose name appears in the text (identity lookup, not routing)."""
    words = {w for w in re.findall(r"[\w./-]{3,}", text.lower())}
    if not words:
        return {}
    seeds: dict[uuid.UUID, float] = {}
    low = text.lower()
    low_name = func.lower(Entity.name)
    if len(low) <= SHORT and db.get_bind().dialect.name == "postgresql":
        # A name stands in the text when it is one of the text's own pieces: these are looked up (indexes in db.py) instead of holding ninety thousand names against the text.
        pieces = list({low[a:b] for a in range(len(low)) for b in range(a + 1, len(low) + 1)})
        rows = db.execute(_NAMED, {"pieces": pieces, "words": sorted(words)})
    else:                                                   # the database looks through all of them; what LIKE takes too widely ("_") is sorted out below
        named = or_(literal(low, String).like(literal("%", String) + low_name + literal("%", String)), *[low_name.like(f"%/{w}") for w in words])
        rows = db.execute(select(Entity.id, Entity.name, Entity.last_seen).where(Entity.merged_into.is_(None), Entity.name != "", named))
    for eid, name, _ in sorted(rows, key=lambda r: r[2], reverse=True):
        name = (name or "").lower()
        if name and (name in low or name.rsplit("/", 1)[-1] in words):
            seeds[eid] = 1.0
        if len(seeds) >= limit:
            break
    return seeds


def _seed_by_meaning(db: Session, text: str, limit: int = 20) -> dict[uuid.UUID, float]:
    from agentoodle.llm import embeddings

    if not embeddings.model():
        return {}
    q = embeddings.question(text)
    if not q:
        return {}
    ids = listed(db, "entities", select(Entity.id).where(Entity.embedding.is_not(None), Entity.merged_into.is_(None)).order_by(Entity.id))
    near = embeddings.nearness("entity", q[0], ids, lambda missing: embeddings.stored(db, Entity, missing))
    if near is None:
        return {}
    there = np.nonzero(near >= 0.45)[0]
    best = there[np.argsort(-near[there], kind="stable")][:limit]
    return {uuid.UUID(ids[n]): s for n, s in zip(best.tolist(), near[best].tolist())}


def episodes_of(db: Session, ids: Iterable[str]):
    """(entities, summary, ts) of every episode that names one of these entities, newest first. PostgreSQL has an index for it (db.py)."""
    ids = [str(i) for i in ids]
    rows = select(Episode.entities, Episode.summary, Episode.ts).order_by(Episode.ts.desc())
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TEXT

        rows = rows.where(cast(Episode.entities, JSONB).has_any(cast(ids, ARRAY(TEXT))))
    wanted = set(ids)
    return ((named, summary, ts) for named, summary, ts in db.execute(rows) if wanted & set(named or []))


# The best way to each neighbour of the things given. The database compares and hands over one row for each: nine thousand facts carried here to keep sixty took a quarter of a second
# (2026-12-27). In the last step only the `most` strongest new ones can still be among those that are kept, beside the ones already known.
_NEIGHBOURS = sql("""WITH way AS (
    SELECT other, max(gain) AS gain FROM (
        SELECT f.object_id AS other, s.w * f.confidence AS gain FROM unnest(CAST(:ids AS uuid[]), CAST(:weights AS float8[])) AS s(id, w)
            JOIN cog_facts f ON f.subject_id = s.id WHERE f.valid_to IS NULL AND f.object_id IS NOT NULL
        UNION ALL
        SELECT f.subject_id, s.w * f.confidence FROM unnest(CAST(:ids AS uuid[]), CAST(:weights AS float8[])) AS s(id, w)
            JOIN cog_facts f ON f.object_id = s.id WHERE f.valid_to IS NULL AND f.object_id IS NOT NULL) AS each_way GROUP BY other)
    SELECT other, gain FROM way WHERE CAST(:most AS int) IS NULL OR other = ANY(CAST(:known AS uuid[]))
    UNION SELECT * FROM (SELECT other, gain FROM way WHERE NOT other = ANY(CAST(:known AS uuid[])) ORDER BY gain DESC LIMIT :most) AS strongest""")


def _neighbours(db: Session, frontier: dict[uuid.UUID, float], decay: float, known: dict[uuid.UUID, float], most: int | None) -> Iterable[tuple[uuid.UUID, float]]:
    ids = list(frontier)
    if db.get_bind().dialect.name == "postgresql":
        return db.execute(_NEIGHBOURS, {"ids": ids, "weights": [frontier[i] * decay for i in ids], "known": list(known), "most": most}).all()
    return [(b, frontier[a] * decay * confidence)
            for one, other, confidence in db.execute(select(Fact.subject_id, Fact.object_id, Fact.confidence).where(Fact.valid_to.is_(None), or_(Fact.subject_id.in_(ids), Fact.object_id.in_(ids))))
            for a, b in ((one, other), (other, one)) if a in frontier and b is not None]


def spread(db: Session, seeds: dict[uuid.UUID, float], hops: int = 2, decay: float = 0.5, cap: int = 60) -> dict[uuid.UUID, float]:
    """Spreading activation over current facts: related things light up with what was asked about."""
    act = dict(seeds)
    frontier = dict(seeds)
    for hop in range(hops):
        nxt: dict[uuid.UUID, float] = {}
        if not frontier:
            break
        for b, gain in _neighbours(db, frontier, decay, act, cap if hop == hops - 1 else None):
            if gain > act.get(b, 0.0) * 0.5:
                nxt[b] = max(nxt.get(b, 0.0), gain)
        for k, v in nxt.items():
            act[k] = act.get(k, 0.0) + v
        frontier = nxt
        if len(act) > cap * 3:
            break
    return dict(sorted(act.items(), key=lambda kv: -kv[1])[:cap])


def recall(db: Session, text: str, limit: int = 12) -> list[dict[str, Any]]:
    """What the core knows that matters for `text`: entities by meaning and name, spread through the graph, each with
    its current facts and latest episodes."""
    seeds = {**_seed_by_name(db, text), **_seed_by_meaning(db, text)}
    if not seeds:
        return []
    from agentoodle.cognition.histories import focus

    words = [w for w in re.findall(r"\w{3,}", text.lower())]
    ranked = list(spread(db, seeds).items())[:limit]
    wanted = {str(eid) for eid, _ in ranked}
    episodes: dict[str, list[str]] = {}
    for named, summary, _ in episodes_of(db, wanted):
        for eid in set(named or []) & wanted:
            if len(episodes.setdefault(eid, [])) < 3:
                part = focus(summary, words)
                episodes[eid].append(part if len(part) >= len(summary) else f"{part} … (the part that fits your question; open the id for the whole)")
    out = []
    about = first_facts(db, [eid for eid, _ in ranked])
    there = near(db, [i for eid, _ in ranked for i in (eid, *(x for f in about.get(eid, ([], 0))[0] for x in (f.subject_id, f.object_id)))])      # held, so that describe() finds them
    for eid, score in ranked:
        e = there.get(eid)
        if e is None or e.merged_into:
            continue
        facts, many = about.get(eid, ([], 0))
        out.append({"id": str(e.id), "kind": e.kind, "name": e.name, "score": round(score, 3),
                    "facts": [f"{describe(db, f)} [{f.source}]" for f in facts], **({"more_facts": f"{many - len(facts)}; open the id for all"} if many > len(facts) else {}),
                    "episodes": episodes.get(str(e.id), [])})
    return out


def open_thing(db: Session, thing_id: str) -> dict[str, Any]:
    """One thing of the world graph with everything known about it, and its neighbours."""
    try:
        e = resolve(db, uuid.UUID(str(thing_id)))
    except ValueError:
        e = None
    if e is None:
        return {"ok": False, "error": "Nothing has this id. Ids stand in what a search returned."}
    happened = [f"{ts:%Y-%m-%d %H:%M} {summary}" for _, summary, ts in episodes_of(db, [e.id])]
    around = traverse(db, e, hops=1)
    facts = facts_about(db, e)
    _near = near(db, [i for f in facts for i in (f.subject_id, f.object_id)])                        # noqa: F841 - held, so that describe() finds them
    return {"ok": True, "id": str(e.id), "kind": e.kind, "name": e.name, "facts": [f"{describe(db, f)} [{f.source}]" for f in facts], "happened": happened,
            "neighbours": [n for n in around["nodes"] if n["id"] != str(e.id)]}


def traverse(db: Session, start: Any, hops: int = 2, predicates: Iterable[str] | None = None, limit: int = 300,
             as_of: datetime | None = None) -> dict[str, Any]:
    """Multi-hop neighbourhood of an entity: nodes and edges (with source and validity), for graph views and agents."""
    root = resolve(db, start)
    if root is None:
        return {"nodes": [], "edges": []}
    preds = set(predicates or [])
    when = as_of or utcnow()
    nodes: dict[uuid.UUID, Entity] = {root.id: root}
    edges: list[dict[str, Any]] = []
    frontier = {root.id}
    seen_edges: set[uuid.UUID] = set()
    for depth in range(1, hops + 1):
        if not frontier or len(nodes) >= limit:
            break
        nxt: set[uuid.UUID] = set()
        stmt = select(Fact).where(Fact.object_id.is_not(None), Fact.valid_from <= when,
                                  or_(Fact.valid_to.is_(None), Fact.valid_to > when),
                                  or_(Fact.subject_id.in_(frontier), Fact.object_id.in_(frontier)))
        if preds:
            stmt = stmt.where(Fact.predicate.in_(preds))
        facts = [f for f in db.scalars(stmt.limit(limit * 4)) if f.id not in seen_edges]
        wanted = {o for f in facts for o in (f.subject_id, f.object_id) if o not in nodes}
        loaded: dict[uuid.UUID, Entity] = {}
        ids = list(wanted)
        for i in range(0, len(ids), 500):                    # one query per 500 entities, not one per entity
            for e in db.scalars(select(Entity).where(Entity.id.in_(ids[i:i + 500]), Entity.merged_into.is_(None))):
                loaded[e.id] = e
        for f in facts:
            seen_edges.add(f.id)
            for other in (f.subject_id, f.object_id):
                if other not in nodes and other in loaded and len(nodes) < limit:
                    nodes[other] = loaded[other]
                    nxt.add(other)
            edges.append({"from": str(f.subject_id), "to": str(f.object_id), "relation": f.predicate, "source": f.source,
                          "confidence": round(f.confidence, 2), "since": f.valid_from.isoformat(), "hop": depth})
        frontier = nxt
    keep = {str(k) for k in nodes}
    return {"root": str(root.id),
            "nodes": [{"id": str(e.id), "kind": e.kind, "name": e.name, "key": e.key} for e in nodes.values()],
            "edges": [e for e in edges if e["from"] in keep and e["to"] in keep]}


def recall_text(db: Session, text: str, limit: int = 10) -> str:
    lines = []
    for item in recall(db, text, limit):
        lines.append(f"- {item['kind']} {item['name']}: " + "; ".join(item["facts"]))
    return "\n".join(lines)


def decay(db: Session, factor: float = 0.97) -> None:
    for e in db.scalars(select(Entity).where(Entity.activation > 0.01)):
        e.activation = float(e.activation) * factor


# ---------------------------------------------------------------------------------------------------------- store sync
def _cursor(db: Session, name: str) -> Cursor:
    c = db.get(Cursor, name)
    if c is None:
        c = Cursor(name=name, position="", data={})
        db.add(c)
        db.flush()
    return c


def _since(c: Cursor, days: int = 30) -> datetime:
    try:
        return _aware(datetime.fromisoformat(c.position)) if c.position else utcnow() - timedelta(days=days)
    except ValueError:
        return utcnow() - timedelta(days=days)


def sync(db: Session, limit: int = 200) -> dict[str, int]:
    """Mirror the platform's other stores into the episodic log and graph (incremental, idempotent by content hash).
    The owner vault is NOT mirrored: it stays behind its own encryption and consent."""
    from agentoodle.evomind.storage import EvoAssertion, EvoEntity
    from agentoodle.models import ChatMessage, Task

    counts = {"jobs": 0, "chats": 0, "memories": 0, "profile": 0}
    owner = entity(db, "person", "owner", "You (owner)", touch=False)

    c = _cursor(db, "sync.tasks")
    since = _since(c)
    last = since
    for t in db.scalars(select(Task).where(Task.finished_at.is_not(None), Task.finished_at > since)
                        .order_by(Task.finished_at).limit(limit).options(undefer(Task.result))):
        from agentoodle.overseer.learning import task_succeeded

        ok = task_succeeded(t)
        job = entity(db, "job", str(t.id), (t.prompt or "job")[:120])
        tools = sorted({str(n) for o in ((t.result or {}).get("outputs") or []) if isinstance(o, dict)
                        for n in [x.get("name") for x in (o.get("tools_used") or []) if isinstance(x, dict)] if n})
        ep = record(db, "agent", "job.finished", f"Job {'succeeded' if ok else t.status}: {(t.prompt or '')[:300]}",
                    {"task_id": str(t.id), "status": t.status, "ok": ok, "tools": tools[:20]},
                    entities=[job, owner], severity=1 if ok else 3, chash=content_hash("job", str(t.id), t.status),
                    ts=_aware(t.finished_at))
        assert_fact(db, job, "status", value=t.status, source="sync", episode=ep)
        assert_fact(db, job, "requested_by", owner, source="sync", episode=ep)
        for name in tools[:12]:
            assert_fact(db, job, "used_tool", ("tool", name, name), source="sync", episode=ep, functional=False)
        last = max(last, _aware(t.finished_at))
        counts["jobs"] += 1
    c.position = last.isoformat()

    c = _cursor(db, "sync.chats")
    since = _since(c, days=7)
    last = since
    for m in db.scalars(select(ChatMessage).where(ChatMessage.created_at > since, ChatMessage.role == "user", ChatMessage.remembered())
                        .order_by(ChatMessage.created_at).limit(limit)):
        record(db, "chat", "chat.message", m.content or "", {"session_id": str(m.session_id)}, entities=[owner],
               chash=content_hash("chat", str(m.id)), ts=_aware(m.created_at))
        last = max(last, _aware(m.created_at))
        counts["chats"] += 1
    c.position = last.isoformat()

    c = _cursor(db, "sync.memories")
    since = _since(c)
    last = since
    for a, ent_name in db.execute(
        select(EvoAssertion, EvoEntity.canonical_name)
        .join(EvoEntity, EvoEntity.entity_id == EvoAssertion.entity_id)
        .where(EvoAssertion.recorded_at > since, EvoAssertion.status == "validated")
        .order_by(EvoAssertion.recorded_at).limit(limit)
    ).all():
        record(db, "agent", "memory.recorded", f"{ent_name}: {json.dumps(a.value_json, ensure_ascii=False, default=str)[:600]}",
               {"assertion_id": a.assertion_id, "kind": a.kind}, chash=content_hash("mem", a.assertion_id), ts=_aware(a.recorded_at))
        last = max(last, _aware(a.recorded_at))
        counts["memories"] += 1
    c.position = last.isoformat()

    try:
        from agentoodle.agents.fundamentals import load_profile

        profile = load_profile(db)
        sig = content_hash("profile", profile)
        c = _cursor(db, "sync.profile")
        if profile and c.position != sig:
            ep = record(db, "owner", "profile.updated", "Profile: " + json.dumps(profile, ensure_ascii=False)[:1500],
                        entities=[owner], chash=sig)
            for k, v in profile.items():
                if k == "facts":
                    for fact in (v or [])[-30:]:
                        assert_fact(db, owner, "said", value=str(fact)[:300], source="profile", episode=ep, functional=False)
                elif v:
                    assert_fact(db, owner, k, value=v, source="profile", episode=ep, confidence=0.9)
            c.position = sig
            counts["profile"] = 1
    except Exception:  # noqa: BLE001 — the profile is optional
        pass
    db.flush()
    return counts


def stats(db: Session) -> dict[str, Any]:
    return {
        "episodes": db.scalar(select(func.count()).select_from(Episode)) or 0,
        "episodes_new": db.scalar(select(func.count()).select_from(Episode).where(Episode.status == "new")) or 0,
        "entities": db.scalar(select(func.count()).select_from(Entity).where(Entity.merged_into.is_(None))) or 0,
        "facts_current": db.scalar(select(func.count()).select_from(Fact).where(Fact.valid_to.is_(None))) or 0,
        "facts_historical": db.scalar(select(func.count()).select_from(Fact).where(Fact.valid_to.is_not(None))) or 0,
    }
