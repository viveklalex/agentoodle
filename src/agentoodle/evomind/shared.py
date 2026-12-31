"""What one agent learned, for all of them (docs/evomind-unified-memory-plan.md, 10.4).

Three things stay apart: what an agent claims, the evidence for it (the job it comes from, and whether somebody held it against that job), and what came of using it, by whom. That the same agent
used it ten times proves less than that three did. The model that puts the memories in order (catalogue.py) says what of a private one helps others, with everything private taken out."""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

from sqlalchemy.orm import Session

from agentoodle.evomind.contracts import new_id
from agentoodle.evomind.storage import EvoAssertion

KIND = "lesson"


def share(db: Session, row: EvoAssertion, text: str) -> EvoAssertion | None:
    """A lesson out of a private memory. The memory itself stays private; nothing that may come from outside goes round among the agents this way."""
    from agentoodle.evomind.lifecycle import outside
    from agentoodle.evomind.utils import scrub_secrets
    from agentoodle.evomind.work import _get_or_create_entity, _title

    text = scrub_secrets(" ".join(text.split()))
    if not text or row.scope != "agent_private" or row.privacy == "highly_sensitive" or (row.metadata_json or {}).get("shared_as") or outside(db, row):
        return None
    label = _title(text)
    out = EvoAssertion(assertion_id=new_id(), cell_id=row.cell_id, scope="project", taint="internal", entity_id=_get_or_create_entity(db, name=label, entity_type=KIND, scope="project", cell_id=row.cell_id).entity_id,
                       predicate=f"work:{KIND}", value_json={"summary": text}, source_id=f"shared:{row.source_id}", evidence_ids_json=list(row.evidence_ids_json or []), confidence=0.5, version=1, status="validated",
                       agent_id=row.agent_id, task_id=row.task_id, namespace="general", kind=KIND, memory_tier="work", told_by=str((row.metadata_json or {}).get("agent_name") or row.told_by or ""),
                       metadata_json={"source": "shared", "label": label, "agent_name": (row.metadata_json or {}).get("agent_name")})
    db.add(out)
    db.flush()
    out.memory, out.domain, out.cognitive_type, out.origin, out.privacy = list(row.memory or ["work.knowledge"]), row.domain if row.domain in ("work", "world") else "work", row.cognitive_type, row.origin, "internal"
    if out.memory[0].split(".")[0] == "personal":
        out.memory, out.domain = ["work.knowledge"], "work"
    row.metadata_json = {**(row.metadata_json or {}), "shared_as": out.assertion_id}
    return out


def twice(rows: Iterable[EvoAssertion]) -> set[str]:
    """Lessons whose original stands beside them, for those who may read both."""
    return {i for r in rows if (i := (r.metadata_json or {}).get("shared_as"))}


def users(row: EvoAssertion) -> dict[str, Counter]:
    """{"helped": how often for which agent, "harmed": the same}. Of uses from before agents were noted only the number is known: they count as one agent."""
    meta = row.metadata_json or {}
    by, out = meta.get("used_by") or {}, {"helped": Counter(), "harmed": Counter()}
    for job, did in (meta.get("jobs") or {}).items():
        if did in out:
            out[did][by.get(job) or ""] += 1
    return out


def weight(row: EvoAssertion) -> float:
    """How well it held: every agent it helped counts once, and more uses by the same one up to one more; harm is taken off in the same way."""
    of = users(row)
    one = lambda c: sum(1 + (n - 1) / n for n in c.values())                                                    # noqa: E731
    return round(one(of["helped"]) - one(of["harmed"]), 2)


def proof(row: EvoAssertion) -> str:
    """What stands behind it, in words for whoever is to use it; "" when nothing is known."""
    of, meta = users(row), row.metadata_json or {}
    held, broke = max(int(row.helped or 0), sum(of["helped"].values())), max(int(row.hurt or 0), sum(of["harmed"].values()))
    agents = len([a for a in {*of["helped"], *of["harmed"]} if a])
    checked: Any = meta.get("checked")
    said = [f"claimed by {row.told_by}" if row.kind == KIND and row.told_by else "",
            f"held against its job: {checked['holds']}" if isinstance(checked, dict) and checked.get("holds") else "",
            f"used since in {held + broke} job(s){f' by {agents} agents' if agents > 1 else ''}: it held in {held}, in {broke} not" if held + broke else "",
            f"does NOT hold for: {'; '.join(meta['not_for'])}" if meta.get("not_for") else ""]
    return "; ".join(s for s in said if s)
