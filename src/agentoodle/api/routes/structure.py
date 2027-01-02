"""Departments, levels and positions of the agents (core/structure.py), for the Agents page and for the platform's own tool."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from agentoodle.core import structure
from agentoodle.db import get_db
from agentoodle.security import require_api_key

router = APIRouter(prefix="/api/v1/structure", tags=["agents"], dependencies=[Depends(require_api_key)])


class Person(BaseModel):
    """`instructions`: only for an agent that does not exist yet; it is made with them."""
    name: str = Field(min_length=1, max_length=120)
    position: str | None = None
    level: str | None = None
    duties: str | None = None
    reports_to: str | None = Field(None, description="an agent by name; empty or the Overseer: nobody in between")
    description: str | None = None
    instructions: str | None = None


class Department(BaseModel):
    """A name that is empty stands for no department."""
    name: str = ""
    new_name: str | None = None
    about: str | None = None
    within: str | None = Field(None, description="the department this one is a team of; empty: none")
    people: list[Person] = Field(default_factory=list)


class Arrange(BaseModel):
    departments: list[Department] = Field(min_length=1)


def _make(db: Session, said: dict[str, Any]) -> Any:
    from agentoodle.core import agents
    from agentoodle.services.agents import main_agent

    main = main_agent(db)
    return agents.make(db, said, list(main.allowed_tools or []) if main else [], "person")


@router.get("")
def chart(db: Session = Depends(get_db)):
    """Departments with who stands where, who reports to whom, and who has no place yet."""
    from agentoodle.overseer import meeting
    from agentoodle.voice import identity

    at_work, got = {p["key"]: p for p in meeting.people(db)}, structure.chart(db)
    return {"overseer": identity.overseer(db)["name"], **got, "people": [{**p, **{k: (at_work.get(p["id"]) or {}).get(k) for k in ("hue", "now", "did")}} for p in got["people"]]}


@router.get("/people/{who}")
def person(who: str, db: Session = Depends(get_db)):
    """One agent in short, by number, name or position: where it stands, what it is there for, what it is at now."""
    from agentoodle.core import agents
    from agentoodle.overseer import meeting
    from agentoodle.voice import identity

    one = next((a for a in agents.kept(db) if str(a.id) == who), None) or agents.find(db, who)
    if one is None:
        raise HTTPException(404, agents.nobody(db, who))
    got = structure.chart(db)
    names, units = {p["id"]: p["name"] for p in got["people"]}, {d["id"]: d["name"] for d in got["departments"]}
    p, w = next(p for p in got["people"] if p["id"] == str(one.id)), next((m for m in meeting.people(db) if m["key"] == str(one.id)), {})
    return {**p, "department": units.get(p["department"] or "", ""), "reports_to": names.get(p["reports_to"] or "") or identity.overseer(db)["name"], "team": [names[t] for t in p["team"] if t in names],
            **{k: w.get(k) for k in ("hue", "now", "did", "last", "tone")}}


@router.post("")
async def arrange(payload: Arrange, db: Session = Depends(get_db)):
    """Make, change, rename departments and teams, place and move agents, all in one call. What is not given stays as it is."""
    from agentoodle.overseer import ethics

    wanted = [d.model_dump(exclude_unset=True) for d in payload.departments]
    if told := "\n\n".join(p["instructions"] for d in wanted for p in d.get("people") or [] if p.get("instructions")):
        if not (verdict := await ethics.review(told))["allowed"]:
            raise HTTPException(422, f"Not made: {verdict.get('reason')}")
    try:
        got = structure.arrange(db, wanted, "person", lambda p: _make(db, p))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    db.commit()
    return {**got, "chart": structure.chart(db)}


@router.delete("/departments/{name}")
def remove(name: str, db: Session = Depends(get_db)):
    """The department is gone; its agents stay."""
    try:
        got = structure.remove(db, name, "person")
    except ValueError as exc:
        db.rollback()
        raise HTTPException(404, str(exc)) from None
    db.commit()
    return {**got, "chart": structure.chart(db)}
