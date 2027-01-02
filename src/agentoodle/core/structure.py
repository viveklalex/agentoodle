"""Departments, levels and positions of the agents (owner, 2027-01-02; docs/ORGANIZATION_REQUIREMENTS.md). Only a structure: where there is none, everything works as without this file.

The person stands above the Overseer, the Overseer above everybody else. Every word in it is the person's own: no department, level or position is known here. Who reports to whom is kept apart from `Agent.parent_agent_id`,
because rights follow that one: a place in the structure gives no tool and opens no memory."""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import DateTime, String, Text, Uuid, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from agentoodle.db import Base
from agentoodle.models import Agent

PAPERS = "departments/"


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Department(Base):
    __tablename__ = "departments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120))
    about: Mapped[str] = mapped_column(Text, default="")                                     # what it is responsible for
    within: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)      # a team in a department
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Place(Base):
    """Where an agent stands."""
    __tablename__ = "agent_places"

    agent_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    department_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True, index=True)
    level: Mapped[str] = mapped_column(String(80), default="")
    position: Mapped[str] = mapped_column(String(120), default="")
    duties: Mapped[str] = mapped_column(Text, default="")
    reports_to: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)  # None: the Overseer
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


_TEXT = {"type": "string"}
PERSON = {"type": "object", "required": ["name"], "properties": {"name": _TEXT, "position": _TEXT, "level": _TEXT, "duties": _TEXT, "reports_to": _TEXT}}
DEPARTMENTS = {"type": "array", "items": {"type": "object", "required": ["name"], "properties": {"name": _TEXT, "new_name": _TEXT, "about": _TEXT, "within": _TEXT, "people": {"type": "array", "items": PERSON}}}}


def bare(name: Any) -> str:
    return " ".join(str(name or "").replace("_", " ").replace("-", " ").lower().split())


# ------------------------------------------------------------------------------------------------ what there is
def all_of(db: Session) -> list[Department]:
    return list(db.scalars(select(Department).order_by(Department.created_at, Department.name)))


def find(db: Session, name: str) -> Department | None:
    return next((d for d in all_of(db) if bare(d.name) == bare(name) or str(d.id) == str(name)), None)


class _Picture:
    """All of it at once, without who is gone: whoever reported to one that was taken out reports to that one's own boss, until it is back."""

    def __init__(self, db: Session) -> None:
        self.departments = {d.id: d for d in all_of(db)}
        self.agents = {a.id: a for a in db.scalars(select(Agent).where(Agent.is_system.is_(False), Agent.status != "retired"))}
        self.places = {p.agent_id: p for p in db.scalars(select(Place))}

    def place(self, agent_id: uuid.UUID) -> Place | None:
        return self.places.get(agent_id) if agent_id in self.agents else None

    def department(self, agent_id: uuid.UUID) -> Department | None:
        return self.departments.get(p.department_id) if (p := self.place(agent_id)) is not None else None

    def boss(self, agent_id: uuid.UUID) -> Agent | None:
        seen, at = {agent_id}, self.places.get(agent_id)
        while at is not None and at.reports_to and at.reports_to not in seen:
            if at.reports_to in self.agents:
                return self.agents[at.reports_to]
            seen.add(at.reports_to)
            at = self.places.get(at.reports_to)
        return None

    def team(self, agent_id: uuid.UUID) -> list[Agent]:
        return [a for i, a in self.agents.items() if i != agent_id and (b := self.boss(i)) is not None and b.id == agent_id]

    def inside(self, department: Department) -> list[Agent]:
        """Everybody of it and of the teams in it."""
        those, todo = set(), [department.id]
        while todo:
            those.add(now := todo.pop())
            todo += [d.id for d in self.departments.values() if d.within == now and d.id not in those]
        return [a for i, a in self.agents.items() if (p := self.places.get(i)) is not None and p.department_id in those]


def words(place: Place | None, department: Department | None) -> str:
    """"Recruiter (senior) in HR"."""
    if place is None:
        return ""
    what = " ".join(w for w in (place.position, f"({place.level})" if place.level and bare(place.level) != bare(place.position) else "") if w)
    return " in ".join(w for w in (what, department.name if department else "") if w)


def positions(db: Session) -> dict[Any, str]:
    return {p.agent_id: p.position for p in db.scalars(select(Place)) if p.position}


def by_name(db: Session, departments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """"The security analyst reports to the IT manager": who is called by the position is put in by name, where only one has it and no new one of that name comes."""
    from agentoodle.core import agents

    kept, its = agents.kept(db), agents.positions(db)
    coming = {bare(p.get("name")) for d in departments for p in d.get("people") or [] if str(p.get("instructions") or "").strip()}
    def real(n: Any) -> Any:
        return some[0].name if bare(n) not in coming and len(some := agents.mean(kept, its, n)) == 1 else n
    return [{**d, **({"people": [{**p, "name": real(p.get("name")), **({"reports_to": real(p["reports_to"])} if p.get("reports_to") else {})} for p in d["people"]]} if d.get("people") else {})} for d in departments]


def empty_without(db: Session, agent: Agent) -> str:
    """The department nobody is in any more once this one is gone. Told to remove a whole structure, its agents went and the department stayed (2027-01-02)."""
    see = _Picture(db)
    d = see.department(agent.id)
    return d.name if d is not None and not any(p.department_id == d.id and i in see.agents and i != agent.id for i, p in see.places.items()) else ""


def chart(db: Session) -> dict[str, Any]:
    """As the page draws it. `people`: everybody kept, also who stands nowhere yet."""
    from agentoodle.core import agents

    see, kept = _Picture(db), agents.kept(db)
    def one(a: Agent) -> dict[str, Any]:
        p, d, b = see.place(a.id), see.department(a.id), see.boss(a.id)
        return {"id": str(a.id), "name": a.name, "role": a.role, "description": a.description, "department": str(d.id) if d else None, "level": p.level if p else "", "position": p.position if p else "", "duties": p.duties if p else "",
                "reports_to": str(b.id) if b else None, "team": [str(t.id) for t in see.team(a.id)]}
    return {"departments": [{"id": str(d.id), "name": d.name, "about": d.about, "within": str(d.within) if d.within in see.departments else None} for d in see.departments.values()], "people": [one(a) for a in kept],
            "levels": list(dict.fromkeys(p.level for a in kept if (p := see.place(a.id)) is not None and p.level))}


def at_hand(db: Session) -> list[dict[str, Any]]:
    """In few words, for who talks or plans. Empty where there is no structure."""
    see = _Picture(db)
    def who(a: Agent) -> str:
        p, b = see.places[a.id], see.boss(a.id)
        return ", ".join(w for w in (a.name, p.position or "no position said yet", p.level if bare(p.level) != bare(p.position) else "", f"reports to {b.name}" if b else "reports to the Overseer") if w)
    return [{"department": d.name, **({"responsible_for": d.about} if d.about else {}), **({"part_of": see.departments[d.within].name} if d.within in see.departments else {}),
             "people": [who(a) for i, a in see.agents.items() if (p := see.places.get(i)) is not None and p.department_id == d.id] or "nobody yet"} for d in see.departments.values()]


def past_the_manager(db: Session, given: list[Any], above: set[Any]) -> str:
    """Parts of one piece of work go to several who work for the same one: who leads them splits it up and holds the parts against each other. Given singly, the manager was to check sums nobody had shown it and handed in those of another day (2027-01-02)."""
    see, teams = _Picture(db), {}
    for i in dict.fromkeys(given):
        b = see.boss(i)
        for lead in {i if see.team(i) else None, b.id if b else None} - {None}:
            teams.setdefault(lead, []).append(i)
    for lead, some in teams.items():
        if len(some) > 1 and lead not in above and (others := [see.agents[i].name for i in some if i != lead]):
            who = see.agents[lead].name
            return (f"Nobody has begun yet. {' and '.join(others)} work{'s' if len(others) == 1 else ''} for {who}. If these parts belong to one piece of work, give it whole to {who}, as one helper with \"leads\", with everything the person said and every number: {who} hands out the parts, checks them and "
                    "gives you one result. If they have nothing to do with each other, call again just as you did.")
    return ""


def own_place(db: Session, agent: Agent) -> str:
    """What one knows of its own place when it works."""
    see = _Picture(db)
    place, department, boss, team = see.place(agent.id), see.department(agent.id), see.boss(agent.id), see.team(agent.id)
    if place is None or not (department or place.position or place.duties or boss or team):
        return ""
    def other(a: Agent) -> str:
        return f"- {a.name}{f', {w}' if (w := words(see.place(a.id), see.department(a.id))) else ''}: {(p.duties if (p := see.place(a.id)) else '') or a.description or a.role}"
    out = [f"Your place: {words(place, department) or 'no department'}." + (f" {department.name} is responsible for: {department.about}" if department and department.about else ""),
           f"You are responsible for: {place.duties}" if place.duties else "", f"You report to {boss.name if boss else 'the Overseer'}."]
    if team:
        out.append("These report to you:\n" + "\n".join(other(a) for a in team) + "\nWork that needs several of them, or a check by somebody else, you split: each gets its part as your helper, by its name under `agent`. You hold what they bring against what was asked, send back what "
                   "does not hold, and answer for the whole. What one of them does alone goes to that one, and what you do faster yourself you do. Where you cannot decide, you say so to whom you report to, with what you would do.")
    others = [d.name for d in see.departments.values() if department is None or d.id != department.id]
    if team and others:
        lines = [d["department"] + ": " + (", ".join(d["people"]) if isinstance(d["people"], list) else d["people"]) for d in at_hand(db) if d["department"] in others]
        out.append("Other departments, whose people you can ask for a part in the same way: " + "; ".join(lines) + ".")
    if department is not None:
        out.append(f"What {department.name} has to know again (how things are done here, what was agreed, where something stands) you add to the document {paper(department)}: its people read it, others do not. Your own memory stays yours.")
    if team or boss:
        out.append("Is something to be talked over with others before it can be done, you may call a meeting of agents, departments or levels (tool platform, find: agents meet among themselves).")
    return "\n".join(o for o in out if o)


def leads(db: Session, agent: Agent) -> bool:
    """Has it people? Then it may give them parts of its work, whoever called it."""
    return bool(_Picture(db).team(agent.id))


def paper(department: Department) -> str:
    """The document of a department: what its people have to know again (core/memory.py)."""
    name = re.sub(r"[^\w -]+", "-", bare(department.name)).strip(" -")
    return f"{PAPERS}{name or department.id}.md"


def papers(db: Session, agent: Agent | None) -> set[str] | None:
    """The documents of departments it reads: of its own, of those above it and of the teams in it. None: all of them, for the Overseer."""
    if agent is None or agent.is_system:
        return None
    see = _Picture(db)
    own = see.department(agent.id)
    if own is None:
        return set()
    those, up = {own.id}, own
    while up is not None and (up := see.departments.get(up.within)) is not None and up.id not in those:
        those.add(up.id)
    below = {own.id}
    while more := {d.id for d in see.departments.values() if d.within in below} - below:
        below |= more
    return {paper(see.departments[i]) for i in those | below}


def who(db: Session, name: str) -> list[Agent]:
    """Whom a word means that is no agent's name: a department, a level, a position, or one of these in a department ("HR", "managers", "HR managers")."""
    see, said = _Picture(db), bare(name)
    one = lambda w: w[:-1] if w.endswith("s") and len(w) > 3 else w  # noqa: E731
    def so_called(some: list[Agent], what: str) -> list[Agent]:
        return [a for a in some if (p := see.places.get(a.id)) is not None and one(what) in {one(bare(p.level)), one(bare(p.position))} - {""}]
    for d in see.departments.values():
        if bare(d.name) == said:
            return see.inside(d)
    if got := so_called(list(see.agents.values()), said):
        return got
    for d in sorted(see.departments.values(), key=lambda d: -len(d.name)):
        if (its := bare(d.name)) and f" {its} " in f" {said} " and (got := so_called(see.inside(d), " ".join(f" {said} ".replace(f" {its} ", " ").split()))):
            return got
    return []


# ------------------------------------------------------------------------------------------------ changing it
def _circle(above: dict[str, str], what: str) -> None:
    for start in above:
        seen, at = [start], above.get(start, "")
        while at:
            if at in seen:
                raise ValueError(f"That would be a circle: {' -> '.join([*seen[seen.index(at):], at])}. Nobody {what} itself, not by way of others either.")
            seen.append(at)
            at = above.get(at, "")


def arrange(db: Session, departments: list[dict[str, Any]], by: str, make: Any = None) -> dict[str, Any]:
    """Makes and changes departments and places in one go: all of it or nothing. What is not given stays as it is; a department without a name stands for none, and who is put there leaves the one it was in.
    `reports_to`: an agent by name, or the Overseer. `make(person)`: makes an agent that does not exist yet; without it only those there are can be placed."""
    from agentoodle.core import agents
    from agentoodle.services.audit import record_audit
    from agentoodle.voice import identity

    if not departments:
        raise ValueError("Say which departments, each with a name.")
    departments = by_name(db, departments)
    see, top = _Picture(db), {bare(identity.overseer(db)["name"]), "overseer", "the overseer"}
    there = {bare(d.name): d for d in see.departments.values()}
    kept, out = {bare(a.name): a for a in agents.kept(db)}, {"made": [], "changed": [], "agents_made": [], "placed": []}
    # ---- held against each other before anything is touched
    within, named = {n: bare(see.departments[d.within].name) if d.within in see.departments else "" for n, d in there.items()}, set()
    boss = {bare(a.name): bare(b.name) if (b := see.boss(i)) is not None else "" for i, a in see.agents.items()}
    coming = {bare(d.get("name")) for d in departments} | {bare(d.get("new_name")) for d in departments} - {""}
    people = [(d, p) for d in departments for p in d.get("people") or []]
    fresh = {bare(p.get("name")) for _, p in people} - kept.keys()
    for d in departments:
        name, new = bare(d.get("name")), bare(d.get("new_name"))
        if name and name in named:
            raise ValueError(f"{d['name']} stands there twice. Write each department once, with everybody in it.")
        named.add(name)
        if len(str(d.get("new_name") or d.get("name") or "")) > 120:
            raise ValueError("The name of a department has 120 signs at most.")
        if new and name not in there:
            raise ValueError(f"There is no department {d.get('name')} to rename. There are: {', '.join(x.name for x in there.values()) or 'none'}.")
        if new and new != name and new in there:
            raise ValueError(f"There is a department {d['new_name']} already. Choose another name, or put its people there.")
        if d.get("within") is not None and name:
            up = bare(d["within"])
            if up and up not in there and up not in coming:
                raise ValueError(f"There is no department {d['within']} for {d['name']} to be in. There are: {', '.join(x.name for x in there.values()) or 'none'}.")
            within[name] = up
    _circle(within, "is within")
    seen: set[str] = set()
    for _, p in people:
        name = bare(p.get("name"))
        if not name:
            raise ValueError("Each of the people needs a name.")
        if name in top:
            raise ValueError("The Overseer stands above all departments and has no place in one.")
        if name in seen:
            raise ValueError(f"{p['name']} stands there twice. Each agent has one place.")
        seen.add(name)
        if name in kept and str(p.get("instructions") or "").strip():
            raise ValueError(f"There is an agent {p['name']} already. To give that one a place, leave the instructions out; for a new one choose another name.")
        if name in fresh and make is None:
            raise ValueError(f"There is no agent {p['name']}. There are: {', '.join(a.name for a in kept.values()) or 'none'}.")
        if name in fresh and not str(p.get("instructions") or "").strip():
            raise ValueError(f"There is no agent {p['name']} yet. To make it, write its instructions: its aim, how it works, what it checks, what it must not do. There are: {', '.join(a.name for a in kept.values()) or 'none'}.")
        if p.get("reports_to") is not None:
            up = bare(p["reports_to"])
            if up and up not in top and up not in kept and up not in fresh:
                raise ValueError(f"{p['name']} cannot report to {p['reports_to']}: there is no such agent. There are: {', '.join(a.name for a in kept.values()) or 'none'}.")
            boss[name] = "" if up in top else up
    _circle(boss, "reports to")
    # ---- done
    for _, p in people:
        if bare(p["name"]) in fresh:
            kept[bare(p["name"])] = made = make(p)
            out["agents_made"].append(made.name)
    for d in departments:
        name = bare(d.get("name"))
        if not name:
            continue
        if (row := there.get(name)) is None:
            row = there[name] = Department(name=" ".join(str(d["name"]).split()), about="")
            db.add(row)
            out["made"].append(row.name)
        elif d.get("new_name") or d.get("about") is not None or d.get("within") is not None:
            out["changed"].append(row.name)
        row.about = str(d["about"]).strip() if d.get("about") is not None else row.about
        if d.get("new_name"):
            was, row.name = paper(row), " ".join(str(d["new_name"]).split())
            if was != paper(row):
                from agentoodle.core import memory

                memory.move(was, paper(row))
            there.setdefault(bare(row.name), row)
    db.flush()
    for d in departments:
        if bare(d.get("name")) and d.get("within") is not None:
            there[bare(d["name"])].within = there[bare(d["within"])].id if bare(d["within"]) else None
    for d, p in people:
        agent = kept[bare(p["name"])]
        row = db.get(Place, agent.id)
        if row is None:
            db.add(row := Place(agent_id=agent.id, level="", position="", duties=""))
        row.department_id = there[bare(d["name"])].id if bare(d.get("name")) else None
        for k, most in (("level", 80), ("position", 120), ("duties", None)):
            if p.get(k) is not None:
                setattr(row, k, str(p[k]).strip()[:most])
        if p.get("reports_to") is not None:
            row.reports_to = kept[bare(p["reports_to"])].id if bare(p["reports_to"]) and bare(p["reports_to"]) not in top else None
        out["placed"].append(f"{agent.name}: {words(row, there.get(bare(d.get('name')))) or 'in no department'}")
    db.flush()
    record_audit(db, "structure.arranged", "structure", "", {"by": by, **out})
    return {k: v for k, v in out.items() if v}


def remove(db: Session, name: str, by: str) -> dict[str, Any]:
    """The department is gone; its agents stay and keep position, level and boss, and its teams move to where it was."""
    from agentoodle.services.audit import record_audit

    d = find(db, name)
    if d is None:
        raise ValueError(f"There is no department {name}. There are: {', '.join(x.name for x in all_of(db)) or 'none'}.")
    see, stay = _Picture(db), []
    for p in see.places.values():
        if p.department_id == d.id:
            p.department_id = None
            stay += [see.agents[p.agent_id].name] if p.agent_id in see.agents else []
    for t in see.departments.values():
        if t.within == d.id:
            t.within = d.within
    record_audit(db, "structure.department_removed", "structure", str(d.id), {"by": by, "name": d.name, "about": d.about, "people": stay})
    db.delete(d)
    db.flush()
    return {"removed": d.name, "agents_that_stay": stay or "nobody was in it"}


def filled(departments: Any) -> list[dict[str, Any]]:
    """As a model writes it: what it left empty is not meant. The Overseer by name puts somebody directly under it."""
    def some(x: dict[str, Any], keep: tuple[str, ...] = ()) -> dict[str, Any]:
        return {k: v for k, v in x.items() if k in keep or v not in (None, "", [])}
    return [{**some(d, ("name",)), **({"people": [some(p, ("name",)) for p in d["people"] if isinstance(p, dict)]} if d.get("people") else {})} for d in departments or [] if isinstance(d, dict)]
