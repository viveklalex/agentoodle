from __future__ import annotations

import json
import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
from sqlalchemy import event
from sqlalchemy import String, cast, literal_column, or_, select
from sqlalchemy import text as text_sql
from sqlalchemy.orm import Session

from agentoodle.cognition.scrub import scrub, scrub_all
from agentoodle.memory import access
from agentoodle.memory.listed import listed
from agentoodle.memory.texts import Texts
from agentoodle.models import Agent, MemoryEdge, MemoryNode


PLAYBOOK = "playbook"              # node_type of what the agents write down for themselves


@event.listens_for(MemoryNode, "before_insert")
@event.listens_for(MemoryNode, "before_update")
def _no_credentials(mapper, connection, node: MemoryNode) -> None:
    """Whoever writes a memory: passwords, keys and tokens do not go in."""
    node.label, node.content = scrub(node.label), scrub_all(node.content)


def version_of(db: Session):
    """Changes with every change of a memory. PostgreSQL gives every written version of a row a number of its own; elsewhere the text itself is the mark."""
    return literal_column("memory_nodes.xmin::text") if db.get_bind().dialect.name == "postgresql" else MemoryNode.label + "\n" + cast(MemoryNode.content, String)


class MemoryManager:
    """PostgreSQL-native per-agent graph memory plus explicitly shared knowledge."""

    def retrieve(self, db: Session, agent: Agent, query: str = "", limit: int = 16, include_shared: bool = True) -> list[MemoryNode]:
        stmt = select(MemoryNode).where(access.alive(), access.readable(db, agent, None, include_shared))
        if query.strip():
            pattern = f"%{query.strip()}%"
            stmt = stmt.where(or_(MemoryNode.label.ilike(pattern), cast(MemoryNode.content, String).ilike(pattern)))
        return list(db.scalars(stmt.order_by(MemoryNode.created_at.desc()).limit(min(max(limit, 1), 100))))

    def relevant(self, db: Session, agent: Agent | None, text: str, limit: int = 14, include_shared: bool = True,
                 exclude_session: str | None = None, only_matches: bool = False, task_id: Any = None, everything: bool = False) -> list[MemoryNode]:
        """Memories that matter for this text: closest in MEANING first (local embedding model; shared words only
        break ties), then the most recent ones. Without an embedding model: keyword matches.

        agent=None means the common memory (chat conversations, the user profile, what agents shared); with everything=True the main agent or the
        Overseer itself asks, who read all of it. Any other agent reads what memory/access.py says.
        """
        base_stmt = select(MemoryNode).where(access.alive(), MemoryNode.node_type != PLAYBOOK,      # that is given to the agents whole (overseer/playbook.py)
                                             access.readable(db, agent, task_id, include_shared, everything))
        words = keywords(text)
        picked: dict[Any, tuple[float, MemoryNode]] = {}
        meaning = self._by_meaning(db, base_stmt, text, "all" if everything or access.knows_all(agent) else agent and agent.id, 3 * limit)            # None when no embedding model is installed
        if meaning is not None:
            # Whoever searches gets the closest there are, best first, and sees himself whether they are about it. Only what was nearer than a fixed number had been given:
            # asked in other words than it was written, 24 of 30 entries were kept back although 27 stood among the first eight (benchmarks/memory_recall.py, 2026-12-26).
            best = _mixed(*meaning, 3 * limit)
            whole = {n.id: n for k in range(0, len(best), 1000) for n in db.scalars(select(MemoryNode).where(MemoryNode.id.in_(best[k:k + 1000])))}
            picked = {i: (float(len(best) - at), whole[i]) for at, i in enumerate(best) if i in whole}
        elif words:
            text_col = cast(MemoryNode.content, String)
            match = or_(*[or_(MemoryNode.label.ilike(f"%{w}%"), text_col.ilike(f"%{w}%")) for w in words])
            # A memory is relevant only when it shares enough of the request's meaningful words: one common word
            # ("data", "project") used to pull unrelated memories into every agent prompt (slow, and confusing).
            need = 1 if len(words) <= 2 else 2 if len(words) <= 5 else 3
            for node in db.scalars(base_stmt.where(match).order_by(MemoryNode.created_at.desc()).limit(200)):
                hay = (node.label + " " + json.dumps(node.content, ensure_ascii=False, default=str)).lower()
                hit_words = [w for w in words if w in hay]
                if len(hit_words) < need and node.node_type != "user_profile":
                    continue
                score = sum(min(len(w), 10) for w in hit_words)
                picked[node.id] = (score * 10 + (5 if node.node_type == "user_profile" else 0), node)
        if not only_matches:
            for node in db.scalars(base_stmt.order_by(MemoryNode.created_at.desc()).limit(2)):
                picked.setdefault(node.id, (1, node))
            for node in db.scalars(base_stmt.where(MemoryNode.node_type == "user_profile").limit(20)):
                picked.setdefault(node.id, (8, node))
        ranked = [n for _, n in sorted(picked.values(), key=lambda x: (-x[0], -(x[1].created_at.timestamp() if x[1].created_at else 0)))]
        if exclude_session:
            ranked = [n for n in ranked if (n.provenance or {}).get("session_id") != exclude_session]
        seen: set[tuple[str, str]] = set()
        unique = []
        for n in ranked:                     # the same job remembered several times would crowd out everything else
            key = (n.node_type, " ".join(n.label.lower().split()))
            if key not in seen:
                seen.add(key)
                unique.append(n)
        return unique[:limit]

    def _by_meaning(self, db: Session, base_stmt, text: str, whose: Any, most: int, backfill: int = 160):
        """({memory: how near it is in meaning}, {memory: how much of the question's words stand in it}) for the memories in scope, as far as they can be among the first `most`;
        None without embeddings. `whose`: who asks, so that the list of what they may read is held for them.
        Missing or stale vectors are computed (at most `backfill` per call) and stored, so each memory is embedded once."""
        import hashlib

        from agentoodle.llm import embeddings
        from agentoodle.models import MemoryVector

        model = embeddings.model()
        if not model or not text.strip():
            return None
        query = embeddings.question(text)
        if not query:
            return None
        # Of thousands of memories a few are near: only these are read whole. Of the others it is enough to know that they are still as they were when their text was read:
        marks = listed(db, ("memories", whose), base_stmt.with_only_columns(MemoryNode.id, version_of(db).label("version")).order_by(MemoryNode.created_at.desc()))
        if not marks:
            return {}, {}

        def read(some: list[tuple[int, str]]) -> dict[tuple[int, str], tuple[str, str]]:
            """The title and the content of these, each under its mark."""
            of, out = {uuid.UUID(int=m[0]): m for m in some}, {}
            ids = list(of)
            for k in range(0, len(ids), 1000):
                for i, label, raw in db.execute(select(MemoryNode.id, MemoryNode.label, cast(MemoryNode.content, String)).where(MemoryNode.id.in_(ids[k:k + 1000]))):
                    out[of[i]] = (label, raw)
            return out

        def wording(some: list[tuple[int, str]]) -> dict[tuple[int, str], str]:
            return {m: text_for_vector(label, json.loads(raw or "null")) for m, (label, raw) in read(some).items()}

        said: dict[tuple[int, str], str] = {}
        kept = _HASHES[0]
        hashes = kept[1] if kept[0] is marks else ()
        if not hashes:
            if len(_HASH_OF) > 4 * len(marks) + 10_000:
                _HASH_OF.clear()
            said = wording([m for m in marks if m not in _HASH_OF])
            _HASH_OF.update({m: hashlib.sha1(v.encode("utf-8")).hexdigest() for m, v in said.items()})
            hashes = tuple(_HASH_OF.get(m, "") for m in marks)               # "": deleted meanwhile
            if "" not in hashes:
                _HASHES[0] = (marks, hashes)

        def load(missing: list[str]):
            """The stored vectors of these texts; the ones nobody made yet, or that belong to an older wording, are made and stored now."""
            of = {h: m for h, m in zip(hashes, marks) if h}
            missing = [h for h in missing if h]
            stored = db.execute(select(MemoryVector.text_hash, MemoryVector.vector).where(MemoryVector.node_id.in_([uuid.UUID(int=of[h][0]) for h in missing]), MemoryVector.model == model))
            got = {h: v for h, v in stored if h in of}
            stale, fresh = [h for h in missing if h not in got][:backfill], {}
            texts = {**said, **wording([of[h] for h in stale if of[h] not in said])}
            stale = [h for h in stale if of[h] in texts]
            for i in range(0, len(stale), 32):
                batch = stale[i:i + 32]
                vecs = embeddings.embed_many([texts[of[h]] for h in batch])
                if not vecs:
                    break
                fresh.update(zip(batch, vecs))
            if fresh:
                _save_vectors(db, model, {uuid.UUID(int=of[h][0]): (h, v) for h, v in fresh.items()})
            return {**got, **fresh}.items()

        alike = embeddings.nearness(f"memory {model}", query[0], hashes, load)
        near = np.full(len(marks), np.nan) if alike is None else alike
        # A name or a number that stands there word for word counts beside the meaning; the rarer a word is among all memories, the more.
        words = keywords(text, 50)
        held = {w: _SAID.row(marks, [(w, 1.0)], lambda missing: [(m, f"{label}\n{raw}") for m, (label, raw) in read(missing).items()]) > 0 for w in words}
        worth = {w: math.log((len(marks) + 1) / max(1, int(there.sum()))) for w, there in held.items()}
        share = np.zeros(len(marks))
        for w, there in held.items():
            share[there] += worth[w] / (sum(worth.values()) or 1.0)
        # Of the thousands only those that can come onto the page are handed on: the first ones by either order.
        known = np.nan_to_num(near)
        first = {*_first(known + 0.1 * share, 2 * most), *_first(share + 1e-9 * known, 2 * most)}
        whole = {n: uuid.UUID(int=marks[n][0]) for n in sorted(first)}
        return {i: float(near[n]) for n, i in whole.items() if not np.isnan(near[n])}, {i: float(share[n]) for n, i in whole.items() if share[n] > 0}

    def remember_shared(self, db: Session, label: str, content: dict[str, Any], node_type: str = "fact",
                        memory_type: str = "ltm", days: int | None = None, provenance: dict[str, Any] | None = None) -> MemoryNode:
        """Write one memory every agent and the chat can read (scope shared). Same label + type updates in place."""
        existing = db.scalars(select(MemoryNode).where(MemoryNode.scope == "shared", MemoryNode.node_type == node_type,
                                                       MemoryNode.label == label[:240]).limit(1)).first()
        expires = datetime.now(timezone.utc) + timedelta(days=days) if days else None
        if existing:
            existing.content, existing.expires_at = content, expires
            return existing
        node = MemoryNode(agent_id=None, scope="shared", memory_type=memory_type, node_type=node_type, label=label[:240],
                          content=content, provenance=provenance or {}, confidence=1.0, expires_at=expires)
        db.add(node)
        db.flush()
        return node


_STOP = set("""a an and are as at be been but by can could did do does for from had has have he her his how i if in into is it its
me my of on or our please she so tell than that the their them then there these they this to was we were what when where which
who why will with would you your yours about again also any just like make more most much need now only over same some such
want what's whats give show find get let know think ask asked before previous previously remember current currently""".split())


def keywords(text: str, limit: int = 8) -> list[str]:
    """Distinct meaningful words of a request, longest first (used for memory matching)."""
    words = [w for w in re.findall(r"[a-z0-9][a-z0-9+#._-]{2,}", (text or "").lower()) if w not in _STOP]
    return sorted(dict.fromkeys(words), key=len, reverse=True)[:limit]


memory_manager = MemoryManager()

_background: set = set()


def purge_expired(db: Session) -> int:
    """Delete expired memories (and their edges) so the memory tables and every lookup stay fast."""
    from sqlalchemy import delete

    now = datetime.now(timezone.utc)
    ids = list(db.scalars(select(MemoryNode.id).where(MemoryNode.expires_at.is_not(None), MemoryNode.expires_at < now).limit(5000)))
    if not ids:
        return 0
    db.execute(delete(MemoryEdge).where(or_(MemoryEdge.source_node_id.in_(ids), MemoryEdge.target_node_id.in_(ids))))
    db.execute(delete(MemoryNode).where(MemoryNode.id.in_(ids)))
    db.commit()
    return len(ids)


def _first(worth: np.ndarray, most: int) -> list[int]:
    """The places of the highest numbers, best first."""
    return np.argsort(-worth, kind="stable")[:most].tolist()


def _mixed(near: dict[Any, float], share: dict[Any, float], most: int) -> list[Any]:
    """The first `most`: by meaning, with a little for the words that stand there; and every fourth place is for the one with the most of the words, wherever its meaning puts it.
    With one number for both, either names were not found (4 of 10 stood first) or what was asked for in other words (22 instead of 27 of 30 on the first page)."""
    whole = {i: near.get(i, 0.0) + 0.1 * share.get(i, 0.0) for i in {*near, *share}}
    meant, said = sorted(whole, key=lambda i: -whole[i]), iter(sorted(share, key=lambda i: (-share[i], -near.get(i, 0.0))))
    out: dict[Any, None] = {}
    for i in meant:
        if len(out) >= most:
            break
        out.setdefault(i)
        if len(out) % 4 == 3 and (word := next((w for w in said if w not in out), None)) is not None:
            out[word] = None
    return list(out)[:most]


_SAID = Texts()                                # what each memory says, to look for words in all of them


_HASHES: list[tuple[Any, tuple[str, ...]]] = [(None, ())]     # the last list of memories (memory/listed.py) and the hash of each of them
_HASH_OF: dict[tuple[Any, str], str] = {}      # a memory as it is stored (its id and which version) → the hash its vector is kept under


def memory_text_for_vector(node: MemoryNode) -> str:
    return text_for_vector(node.label, node.content)


def text_for_vector(label: str, content: Any) -> str:
    content = content if isinstance(content, dict) else {"value": content}
    body = " ".join(str(v) for v in content.values() if isinstance(v, (str, int, float)))[:1500] or \
        json.dumps(content, ensure_ascii=False, default=str)[:1500]
    return f"{label}\n{body}"


def _save_vectors(db: Session, model: str, rows: dict[Any, tuple[str, list[float]]]) -> None:
    """Store vectors in their OWN short transaction, committed at once. Writing them in the caller's session held row
    locks for the whole agent turn: two agents recalling the same memories at once then blocked each other (and the
    blocked synchronous insert froze the worker's event loop). Rows another agent is saving are skipped, never waited on."""
    from sqlalchemy.orm import Session as _Session

    from agentoodle.models import MemoryVector

    bind = db.get_bind()
    with _Session(bind=bind) as s:
        try:
            if bind.dialect.name == "postgresql":
                from sqlalchemy.dialects.postgresql import insert
                s.execute(text_sql("SET LOCAL lock_timeout = '2s'"))
                stmt = insert(MemoryVector).values([{"node_id": i, "model": model, "text_hash": h, "vector": v}
                                                    for i, (h, v) in rows.items()])
                s.execute(stmt.on_conflict_do_update(index_elements=["node_id"], set_={
                    "model": stmt.excluded.model, "text_hash": stmt.excluded.text_hash, "vector": stmt.excluded.vector}))
            else:
                for i, (h, v) in rows.items():
                    s.merge(MemoryVector(node_id=i, model=model, text_hash=h, vector=v))
            s.commit()
        except Exception:  # noqa: BLE001 — busy or failed: recomputed on a later recall, recall itself still works
            s.rollback()
