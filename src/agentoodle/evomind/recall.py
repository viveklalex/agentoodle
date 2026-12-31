"""Finding a memory by what it means and by the words that stand in it, among all of them and in milliseconds.

The vectors of the memories are held in the process (llm/embeddings.py) and so are their texts (evomind/texts.py); the database only says whether a memory is
still as it was when it was read (evomind/listed.py). How well it finds: benchmarks/memory_recall.py.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Hashable
from typing import Any

import numpy as np
from sqlalchemy import Select, String, cast, func, literal_column, select
from sqlalchemy import text as text_sql
from sqlalchemy.orm import Session

from agentoodle import door
from agentoodle.evomind import access, seal
from agentoodle.evomind.listed import listed
from agentoodle.evomind.storage import EvoAssertion, EvoVector
from agentoodle.evomind.texts import Texts
from agentoodle.models import Agent

PLAYBOOK = "playbook"              # the kind of what the agents write down for themselves: it is given to them whole (overseer/playbook.py)
PROFILE = "user_profile"
LOCKED = b"sealed:"
ENOUGH = 32                        # vectors made in one request

LABEL = func.coalesce(EvoAssertion.metadata_json["label"].as_string(), EvoAssertion.predicate)
_SAID = Texts()                                                # what each memory says, to look for words in all of them
_HASHES: dict[Hashable, tuple[Any, tuple[str, ...]]] = {}      # for each list of memories (evomind/listed.py) the hash of the text of each of them
_HASH_OF: dict[tuple[str, str], str] = {}                      # a memory as it is stored (its id and which version) → the hash its vector is kept under

_STOP = frozenset("""a an and are as at be been but by can could did do does for from had has have he her his how i if in into is it its
me my of on or our please she so tell than that the their them then there these they this to was we were what when where which
who why will with would you your yours about again also any just like make more most much need now only over same some such
want what's whats give show find get let know think ask asked before previous previously remember current currently""".split())


def keywords(text: str, limit: int = 8) -> list[str]:
    """Distinct meaningful words of a request, in any script, longest first (used for memory matching)."""
    words = [w for w in re.findall(r"[^\W_][\w+#.-]{2,}", (text or "").lower()) if w not in _STOP]
    return sorted(dict.fromkeys(words), key=len, reverse=True)[:limit]


def version_of(db: Session) -> Any:
    """Changes with every change of a memory. PostgreSQL gives every written version of a row a number of its own; elsewhere the text itself is the mark."""
    return literal_column("evomind_assertions.xmin::text", String) if db.get_bind().dialect.name == "postgresql" else LABEL + "\n" + cast(EvoAssertion.value_json, String)


def text_for_vector(label: str, content: Any) -> str:
    content = content if isinstance(content, dict) else {"value": content}
    body = " ".join(str(v) for v in content.values() if isinstance(v, (str, int, float)))[:1500] or json.dumps(content, ensure_ascii=False, default=str)[:1500]
    return f"{label}\n{body}"


def _read(db: Session, some: list[tuple[str, str]]) -> dict[tuple[str, str], tuple[str, str]]:
    """The title and the content of these, each under its mark."""
    of, out = {m[0]: m for m in some}, {}
    ids = list(of)
    for k in range(0, len(ids), 1000):
        for i, label, raw in db.execute(select(EvoAssertion.assertion_id, LABEL, cast(EvoAssertion.value_json, String)).where(EvoAssertion.assertion_id.in_(ids[k:k + 1000]))):
            said = seal.plain(json.loads(raw)) if raw and '"sealed"' in raw[:12] else None
            out[of[i]] = (str(seal.plain_name(label) or ""), raw or "null" if said is None else json.dumps(said, ensure_ascii=False))
    return out


def _wording(db: Session, some: list[tuple[str, str]]) -> dict[tuple[str, str], str]:
    return {m: text_for_vector(label, json.loads(raw)) for m, (label, raw) in _read(db, some).items()}


def _hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8"), usedforsecurity=False).hexdigest()


def _marks(db: Session, of: Select, key: Hashable) -> tuple[Any, ...]:
    return listed(db, key, of.with_only_columns(EvoAssertion.assertion_id, version_of(db).label("version")).order_by(EvoAssertion.created_at.desc(), EvoAssertion.assertion_id))


def _shares(db: Session, marks: tuple[Any, ...], text: str) -> np.ndarray:
    """How much of the question's words stands in each of them; the rarer a word is among all memories, the more it counts."""
    held = {w: _SAID.row(marks, [(w, 1.0)], lambda missing: [(m, f"{label}\n{raw}") for m, (label, raw) in _read(db, missing).items()]) > 0 for w in keywords(text, 50)}
    worth = {w: math.log((len(marks) + 1) / max(1, int(there.sum()))) for w, there in held.items()}
    share = np.zeros(len(marks))
    for w, there in held.items():
        share[there] += worth[w] / (sum(worth.values()) or 1.0)
    return share


def by_words(db: Session, of: Select, text: str, key: Hashable, most: int) -> dict[str, float]:
    """{memory: how much of the question's words stand in it}, for when there is no embedding model: the best `most`, the newest first among equals."""
    marks = _marks(db, of, key)
    if not marks:
        return {}
    share = _shares(db, marks, text)
    return {marks[n][0]: float(share[n]) for n in _first(share, most) if share[n] > 0}


def by_meaning(db: Session, of: Select, text: str, key: Hashable, most: int, backfill: int = 160) -> tuple[dict[str, float], dict[str, float]] | None:
    """({memory: how near it is in meaning}, {memory: how much of the question's words stand in it}) for the memories in `of`, as far as they can be among the first `most`;
    None without embeddings. `key`: who asks, so that the list of what they may read is held for them.
    Missing or stale vectors are computed (at most `backfill` per call; `fill` makes all) and stored, so each memory is embedded once."""
    from agentoodle.llm import embeddings

    model = embeddings.model()
    if not model or not text.strip():
        return None
    query = embeddings.question(text)
    if not query:
        return None
    # Of thousands of memories a few are near: only these are read whole. Of the others it is enough to know that they are still as they were when their text was read.
    marks = _marks(db, of, key)
    if not marks:
        return {}, {}
    said: dict[tuple[str, str], str] = {}
    kept = _HASHES.get(key, (None, ()))
    hashes = kept[1] if kept[0] is marks else ()
    if not hashes:
        if len(_HASH_OF) > 4 * len(marks) + 10_000:
            _HASH_OF.clear()
        said = _wording(db, [m for m in marks if m not in _HASH_OF])
        _HASH_OF.update({m: _hash(v) for m, v in said.items()})
        hashes = tuple(_HASH_OF.get(m, "") for m in marks)               # "": deleted meanwhile
        if "" not in hashes:
            for old in list(_HASHES)[:max(0, len(_HASHES) - 31)]:
                _HASHES.pop(old, None)
            _HASHES[key] = (marks, hashes)

    def load(missing: list[str]) -> Any:
        """The stored vectors of these texts; the ones nobody made yet, or that belong to an older wording, are made and stored now."""
        mark = {h: m for h, m in zip(hashes, marks) if h}
        missing = [h for h in missing if h]
        got: dict[str, Any] = {}
        for k in range(0, len(missing), 1000):
            for h, v in db.execute(select(EvoVector.text_hash, EvoVector.vector).where(EvoVector.assertion_id.in_([mark[h][0] for h in missing[k:k + 1000]]), EvoVector.model == model)):
                if h in mark:
                    got[h] = np.frombuffer(seal.opened_bytes(v[len(LOCKED):]) if v.startswith(LOCKED) else v, np.float32)
        stale, fresh = [h for h in missing if h not in got][:backfill], {}
        texts = {**said, **_wording(db, [mark[h] for h in stale if mark[h] not in said])}
        stale = [h for h in stale if mark[h] in texts]
        for i in range(0, len(stale), ENOUGH):
            batch = stale[i:i + ENOUGH]
            if not (vecs := embeddings.embed_many([texts[mark[h]] for h in batch])):
                break
            fresh.update(zip(batch, vecs))
        if fresh:
            save_vectors(db, model, {mark[h][0]: (h, v) for h, v in fresh.items()})
        return {**got, **fresh}.items()

    alike = embeddings.nearness(f"memory {model}", query[0], hashes, load)
    near = np.full(len(marks), np.nan) if alike is None else alike
    share = _shares(db, marks, text)
    # Of the thousands only those that can come onto the page are handed on: the first ones by either order.
    known = np.nan_to_num(near)
    first = {*_first(known + 0.1 * share, 2 * most), *_first(share + 1e-9 * known, 2 * most)}
    whole = {n: marks[n][0] for n in sorted(first)}
    return {i: float(near[n]) for n, i in whole.items() if not np.isnan(near[n])}, {i: float(share[n]) for n, i in whole.items() if share[n] > 0}


def nearest(db: Session, of: Select, text: str, key: Hashable, most: int) -> list[EvoAssertion]:
    """The `most` memories of `of` that are closest to this text, best first: by meaning and by words, by words alone without an embedding model."""
    meaning = by_meaning(db, of, text, key, most)
    best = _mixed(*meaning, most) if meaning is not None else list(by_words(db, of, text, key, most))
    whole = {n.assertion_id: n for k in range(0, len(best), 1000) for n in db.scalars(select(EvoAssertion).where(EvoAssertion.assertion_id.in_(best[k:k + 1000])))}
    return [whole[i] for i in best if i in whole]


def relevant(db: Session, agent: Agent | None, text: str, limit: int = 14, task_id: Any = None, everything: bool = False) -> list[EvoAssertion]:
    """The memories that matter for this text, the closest first; who searches gets the closest there are and sees himself whether they are about it.

    agent=None means the common memory (chat conversations, the user profile, what agents shared); with everything=True the main agent or the
    Overseer itself asks, who read all of it. Any other agent reads what evomind/access.py says."""
    of = select(EvoAssertion).where(access.alive(), EvoAssertion.kind != PLAYBOOK, access.readable(db, agent, task_id, everything=everything))
    seen: set[tuple[str, str]] = set()
    unique = []
    for n in nearest(db, of, text, ("memories", "all" if everything or access.knows_all(agent) else str(agent.id) if agent is not None else ""), 3 * limit):
        key = (n.kind, " ".join(n.label.lower().split()))     # the same job remembered several times would crowd out everything else
        if key not in seen:
            seen.add(key)
            unique.append(n)
    return unique[:limit]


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


def save_vectors(db: Session, model: str, rows: dict[str, tuple[str, Any]]) -> bool:
    """Store vectors in their OWN short transaction, committed at once. Writing them in the caller's session held row
    locks for the whole agent turn: two agents recalling the same memories at once then blocked each other (and the
    blocked synchronous insert froze the worker's event loop). Rows another agent is saving are skipped, never waited on."""
    bind = db.get_bind()
    new = [{"assertion_id": i, "model": model, "text_hash": h, "vector": np.asarray(v, np.float32).tobytes()} for i, (h, v) in rows.items()]
    with Session(bind=bind, info={"who": door.PLATFORM}) as s:
        try:
            there = dict(s.execute(select(EvoAssertion.assertion_id, EvoAssertion.privacy).where(EvoAssertion.assertion_id.in_([r["assertion_id"] for r in new]))).all())
            for r in new:
                if there.get(r["assertion_id"]) in seal.STRICT_CLASSES:      # from the numbers it can be guessed what was said
                    r["vector"] = LOCKED + seal.sealed_bytes(r["vector"])
            if bind.dialect.name == "postgresql":
                from sqlalchemy.dialects.postgresql import insert

                s.execute(text_sql("SET LOCAL lock_timeout = '2s'"))
                # A memory whose own transaction is still open is not there yet for this one: its vector is made again later.
                if new := [r for r in new if r["assertion_id"] in there]:
                    stmt = insert(EvoVector).values(new)
                    s.execute(stmt.on_conflict_do_update(index_elements=["assertion_id"], set_={k: stmt.excluded[k] for k in ("model", "text_hash", "vector")}))
            else:
                for r in new:
                    s.merge(EvoVector(**r))
            s.commit()
            return True
        except Exception:  # noqa: BLE001 - busy or failed: made again at a later search; the search itself still works
            s.rollback()
            return False


def fill(db: Session, most: int = 320) -> int:
    """Makes the vectors of memories that have none of the present model, the newest first. How many were made: 0 when there is nothing left to do or no model answers."""
    from agentoodle.llm import embeddings

    model = embeddings.model()
    if not model:
        return 0
    rows = db.execute(select(EvoAssertion.assertion_id, LABEL, EvoAssertion.value_json).outerjoin(EvoVector, (EvoVector.assertion_id == EvoAssertion.assertion_id) & (EvoVector.model == model))
                      .where(access.alive(), EvoAssertion.kind != PLAYBOOK, EvoVector.assertion_id.is_(None)).order_by(EvoAssertion.created_at.desc()).limit(most)).all()
    db.rollback()                                     # nothing is held open while the model works
    made = 0
    for k in range(0, len(rows), ENOUGH):
        some = [(i, text_for_vector(seal.plain_name(label), value)) for i, label, value in rows[k:k + ENOUGH]]
        vecs = embeddings.embed_many([t for _, t in some])
        if not vecs or not save_vectors(db, model, {i: (_hash(t), v) for (i, t), v in zip(some, vecs)}):
            break
        made += len(some)
    return made
