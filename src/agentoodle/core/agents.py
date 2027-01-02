"""Agents with a name, a way of working of their own and, where it is wanted so, only certain tools. Each works in the same loop as the main agent.

Whoever makes one chooses four things, and every kind of agent is a choice of these:
  lives      kept (until the person lets it go) | chat (as long as this chat) | job (until this job is over)
  starts     when somebody gives it work, or by a plan of the tool `schedule` with `agent`: at a time, again and again, without end, or when something happens
  remembers  always (a memory of its own) | job (what it did in this job, and nothing afterwards) | never (each piece of work begins empty)
  acts       freely (the platform's guard looks at what is risky, as always) | asks (the person says yes to each change) | reads (it changes nothing)
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.evomind import access
from agentoodle.models import Agent, AgentSchedule, ChatSession, Task
from agentoodle.core import structure

_PERSON = {**structure.PERSON, "properties": {**structure.PERSON["properties"], "description": {"type": "string"}, "instructions": {"type": "string"}, "tools": {"type": "array", "items": {"type": "string"}}}}
_DEPARTMENTS = {"type": "array", "items": {**structure.DEPARTMENTS["items"], "properties": {**structure.DEPARTMENTS["items"]["properties"], "people": {"type": "array", "items": _PERSON}}}}
SPEC = {"type": "function", "function": {
    "name": "agents",
    "description": ("Agents with a name and a way of working of their own, for a kind of work that comes again. Not for a single part of the work at hand: that is what "
                    "helpers are for. Choose an action:\n- create: `name`, its own, like a person's: a first name that is easy to say and to hear, unlike the others; `role`, its position in one to four words (Price Watcher); did the person give it a name themselves, it is that one, with `name_given` true. `description` in one sentence, `instructions` with everything it has to know (its aim, how it works, what it checks, what it "
                    "must not do), and the `tools` it needs, by the names of your own.\n- list: the agents there are. - change: something new for `name`; with `lives` kept a temporary one stays. - remove: `name` is taken out of the platform (no work, no plans, gone from the page); only when the person asked for it. - back: one that was removed is there again.\n"
                    "- arrange: departments, levels and positions, in the person's own words, all in one call: `departments`, each with its `name` and, where wanted, `new_name`, `about` (what it is responsible for), `within` (the department a team is part of) and `people`: each with `name`, `position`, `level`, `duties`, `reports_to` (an agent, or the Overseer). "
                    "Who exists is placed, moved or changed by that; a fitting one is used before a new one is made. For everybody who does not exist yet write the `instructions` at once (and a `description`, and `tools` when it is not to have all of yours), then they are made. Its `name` is its own, like a person's: a first name that is easy to say and to hear, unlike the others; what it does (IT Manager, Security Analyst) is its `position` and never its name, unless the person gives it that very name. A department with several people has one who leads it and whom the others report to. `people` under a department with the name \"\" are in none. What you leave out stays as it is. "
                    "remove_department: `name`; its agents stay.\n"
                    "`lives`: kept (the person asked for an agent, or its work will come again), chat (as long as this chat), job (until this job is over). `remembers`: always, job (only within one job), never (each piece of work begins empty). "
                    "`acts`: freely, asks (the platform itself shows the person each change it makes and waits for their yes; neither its instructions nor its task say that it must ask), reads (it changes nothing). What starts it: you give it work with the tool helpers, its name under `agent`, also a single piece; or a plan does: the tool schedule with `agent`. What you do yourself is not done by it: its rules, its tools and its memory do not hold for you.\n"
                    "`sees`: names of other agents whose memory and jobs it may read, their helpers with them; the whole list each time. Only when the person wants that; by itself each sees its own and that of its helpers."),
    "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["create", "list", "change", "remove", "back", "arrange", "remove_department"]}, "departments": _DEPARTMENTS, "name": {"type": "string"}, "role": {"type": "string"}, "name_given": {"type": "boolean"},
                                                    "description": {"type": "string"}, "instructions": {"type": "string"}, "tools": {"type": "array", "items": {"type": "string"}},
                                                    "sees": {"type": "array", "items": {"type": "string"}}, "lives": {"type": "string", "enum": ["kept", "chat", "job"]},
                                                    "remembers": {"type": "string", "enum": ["always", "job", "never"]}, "acts": {"type": "string", "enum": ["freely", "asks", "reads"]}},
                   "required": ["action"]}}}


LIVES = {"kept": "persistent", "chat": "session", "job": "task"}
REMEMBERS, ACTS = ("always", "job", "never"), ("freely", "asks", "reads")
HOW = {"asks": "\n\nHow you ask: by making the change. Call the tool that makes it; the platform holds the call, shows the person exactly what would change and runs it only after their yes. Nothing is changed before that, so you need no confirmation to make the call, and all that is said above about asking, confirming or approval is done by it. A question in words instead ends your work with nothing done, and they are asked twice.",
       "reads": "\n\nYou only look: nothing you do changes anything, and a tool that would is refused."}
ONLY_FOR = "only_for"              # the number of the job or chat a temporary agent is there for


def remembers(agent: Agent | None) -> str:
    said = str((agent.memory_policy or {}).get("remembers") or "") if agent is not None else ""
    return said if said in REMEMBERS else "always"


def acts(agent: Agent | None) -> str:
    said = str((agent.metadata_json or {}).get("acts") or "") if agent is not None else ""
    return said if said in ACTS else "freely"


def _home(task: Task | None) -> dict[str, str]:
    return {} if task is None else {"job": str(task.id), **({"chat": str(s)} if (s := (task.trigger_json or {}).get("session_id")) else {})}


def here(db: Session, task: Task | None) -> list[Agent]:
    """Those who can be given work in this job: the kept ones, and the temporary ones of this job and this chat."""
    homes = set(_home(task).values())
    some = db.scalars(select(Agent).where(Agent.status == "active", Agent.is_system.is_(False), Agent.lifecycle_type.in_((LIVES["chat"], LIVES["job"]))).order_by(Agent.name)) if homes else ()
    return [*kept(db), *(a for a in some if (a.metadata_json or {}).get(ONLY_FOR) in homes)]


def let_go(db: Session) -> int:
    """Temporary agents whose job is over or whose chat is gone. What they did stays on record."""
    gone = 0
    for a in db.scalars(select(Agent).where(Agent.status == "active", Agent.is_system.is_(False), Agent.lifecycle_type.in_((LIVES["chat"], LIVES["job"])))):
        if not (number := (a.metadata_json or {}).get(ONLY_FOR)):
            continue
        home = db.get(ChatSession if a.lifecycle_type == LIVES["chat"] else Task, UUID(number))
        if home is None or a.lifecycle_type == LIVES["job"] and home.status in ("completed", "failed", "cancelled"):
            a.status, gone = "retired", gone + 1
    db.flush()
    return gone


def back(db: Session, task: Task) -> None:
    """A job that goes on after it had ended has its agents again."""
    for a in db.scalars(select(Agent).where(Agent.status == "retired", Agent.lifecycle_type == LIVES["job"], Agent.is_system.is_(False))):
        if (a.metadata_json or {}).get(ONLY_FOR) == str(task.id):
            a.status = "active"
    db.flush()


def kinds(agent: Agent, plans: list[AgentSchedule]) -> list[str]:
    """What kind of agent it is, in the words people use, from the four choices. `plans`: those that are on."""
    if agent.is_system:
        return ["Persistent", "leads the platform around the clock"]
    out = [{"session": "Session-based", "task": "Ephemeral", "ephemeral": "Ephemeral"}.get(agent.lifecycle_type, "Persistent")]
    mine = [p for p in plans if p.enabled and p.agent_ids and str(p.agent_ids[0]) == str(agent.id)]
    for p in mine:
        kind = str((p.trigger_json or {}).get("kind") or "")
        out.append({"watch": "Event-triggered", "after": "Event-triggered", "continuous": "Long-running", "manual": "On-demand"}.get(kind) or ("Scheduled" if p.cron_expression == "@once" else "Recurring"))
    return list(dict.fromkeys([*out, *([] if mine else ["On-demand"]), *{"job": ["Temporary stateful"], "never": ["Stateless"]}.get(remembers(agent), []), *{"asks": ["asks first"], "reads": ["only reads"]}.get(acts(agent), [])]))


def kept(db: Session) -> list[Agent]:
    """Not the ones a job of earlier days made for itself."""
    return [a for a in db.scalars(select(Agent).where(Agent.status == "active", Agent.is_system.is_(False), Agent.lifecycle_type.in_(("persistent", "permanent"))).order_by(Agent.name))
            if not {"task_id", "agent_key"} & set(a.metadata_json or {})]


def away(db: Session) -> list[Agent]:
    """Kept ones that were taken out, the last one first."""
    return [a for a in db.scalars(select(Agent).where(Agent.status != "active", Agent.is_system.is_(False), Agent.lifecycle_type.in_(("persistent", "permanent"))).order_by(Agent.updated_at.desc()))
            if not {"task_id", "agent_key"} & set(a.metadata_json or {})]


def since_then(gone: list[Agent], text: str, ended: Any) -> list[str]:
    """A job told of two agents that they "still appear in the list"; an hour later they were taken out, and it went on being told. What is otherwise since a job ended, said beside what the job brought."""
    from agentoodle.timeutil import aware
    from agentoodle.whereabouts import here

    bare = lambda n: " ".join(str(n or "").replace("_", " ").lower().split())  # noqa: E731
    told = bare(text)
    return [f"{bare(a.name)} was taken out of the platform {here(a.updated_at)} and exists no longer" for a in gone if ended and aware(a.updated_at) > aware(ended) and bare(a.name) in told]


def find(db: Session, name: str, gone: bool = False) -> Agent | None:
    """By its name as it is written or as one says it ("ai news researcher" is ai_news_researcher), or by its position, where only one has it."""
    some = mean(away(db) if gone else kept(db), positions(db), name)
    return some[0] if len(some) == 1 else None


def positions(db: Session) -> dict[Any, str]:
    """What each does: its position in the structure, else what it was made as."""
    return {a.id: a.role for a in db.scalars(select(Agent).where(Agent.is_system.is_(False))) if a.role} | structure.positions(db)


def mean(some: list[Agent], positions: dict[Any, str], name: Any) -> list[Agent]:
    """Whom a name or a position can mean. A name goes before a position, and that before a name it had earlier."""
    said = structure.bare(name)
    return ([a for a in some if structure.bare(a.name) == said][:1] or [a for a in some if structure.bare(positions.get(a.id)) == said]
            or [a for a in some if said in map(structure.bare, (a.metadata_json or {}).get("called_before") or [])]) if said else []


def nobody(db: Session, name: str, there: list[Agent] | None = None) -> str:
    """What is said when `find` found nobody: several have that position, or there is none."""
    there, its = kept(db) if there is None else there, positions(db)
    if len(some := mean(there, its, name)) > 1:
        return f"Several are {name}: {', '.join(a.name for a in some)}. Say which one, by its name; if the words of the person do not show it, ask them."
    return f"There is no agent {name}. There are: {', '.join(a.name + (f' ({p})' if (p := its.get(a.id)) else '') for a in there) or 'none'}."


def named(db: Session, name: str, task: Task | None = None) -> Agent | None:
    if not (said := structure.bare(name)):
        return None
    if (one := next((a for a in here(db, task) if structure.bare(a.name) == said), None) or find(db, name)) is not None:
        return one
    some = mean(here(db, task), positions(db), name)            # a temporary one by its position or earlier name
    return some[0] if len(some) == 1 else None


def chosen(db: Session, ids: list[Any] | None, task: Task | None = None) -> list[Agent]:
    """The agents a job was given to."""
    wanted = {str(i) for i in ids or []}
    return [a for a in here(db, task) if str(a.id) in wanted] if wanted else []


def caller(db: Session, name: str) -> tuple[Agent | None, str]:
    """Who calls a meeting: one of the agents, or the Overseer, by whichever of its names. (the agent, its name)"""
    from agentoodle.services.agents import main_agent
    from agentoodle.voice import identity

    one, me = find(db, name), identity.overseer(db)["name"]
    if one is not None:
        return one, one.name
    if structure.bare(name) in {"overseer", "the overseer", structure.bare(me), structure.bare(getattr(main_agent(db), "name", ""))}:
        return None, me
    raise ValueError(f"Say who calls the meeting. {nobody(db, name)}")


def own_words(db: Session, agent: Agent) -> str:
    from agentoodle.plugins.service import skills_prompt

    its = f"You are {agent.name}{f' ({agent.role})' if agent.role else ''}, {'an agent the person keeps for this kind of work' if agent.lifecycle_type in ('persistent', 'permanent') else 'made for this work'}. How you work:\n{agent.system_prompt or agent.description or ''}{skills_prompt(db, agent)}"
    from agentoodle.voice import identity

    from agentoodle.overseer import invitations, rooms

    its += "".join(f"\n\n{more}" for more in (structure.own_place(db, agent), rooms.of(db, agent), invitations.of(db, agent)) if more)
    return its + HOW.get(acts(agent), "") + (f"\n\n{tone}" if (tone := identity.words((agent.metadata_json or {}).get("identity") or {})) else "")


def for_this_job(name: str, instructions: Any, position: Any = "") -> str:
    """Nobody the person keeps fits a part: then the one who leads says who does it and how. It is there for this job and gone afterwards."""
    said = str(instructions or "").strip()
    its = " ".join(str(position or "").split())
    return f"You are {name}{f' ({its})' if its else ''}, made for this job. How you work:\n{said}" if said else ""


def there(db: Session, task: Task | None = None) -> str:
    from agentoodle.overseer import trust

    rows = here(db, task)
    record, see = trust.records(db) if rows else {}, structure._Picture(db)
    lines = [f"- {a.name}{f' ({place})' if (place := structure.words(see.place(a.id), see.department(a.id))) else ''}: {a.description or a.role}" + (f" ({w})" if (w := trust.words(record.get(str(a.id)))) else "") + ("" if a.lifecycle_type not in ("session", "task") else " (temporary)") for a in rows]
    led = [f"{d.name}{f' ({d.about})' if d.about else ''}: {', '.join(heads) or 'nobody leads it'}" for d in see.departments.values() if (heads := [a.name for a in see.inside(d) if see.team(a.id)]) or see.inside(d)]
    return "Agents the person keeps, and temporary ones of this work; a helper can be one of them:\n" + "\n".join(lines) + (
        "\nDepartments and who leads them: " + "; ".join(led) + ". You judge who suits the work: what is small you do yourself or give to the one who does such work; what belongs to a department and needs several of its people, or a check, goes as a whole to the one who leads it, as one helper with `leads`, in the words of the person: who of its people does which part, and the check, is settled there and not by you, also when the person says how many of them or who checks." if led else "") if rows else ""


def _let_see(db: Session, agent: Agent, others: list[Agent], by: str) -> None:
    from agentoodle.access import service

    wanted = {str(a.id) for a in others} - {str(agent.id)}
    for g in service.active_grants(db, agent.id, access.SEES):
        if g.resource_name not in wanted:
            service.revoke(db, g.id, by, "it no longer sees this agent")
    for i in sorted(wanted):
        service.grant(db, agent, access.SEES, i, "read", by=by)


def _settle(agent: Agent, args: dict[str, Any], task: Task | None) -> str:
    """The choices, as far as they were made. What is wrong with them comes back."""
    lives, remember, act = (str(args.get(k) or "") for k in ("lives", "remembers", "acts"))
    if lives:
        if lives != "kept" and lives not in _home(task):
            return "This job belongs to no chat: lives is kept or job." if lives == "chat" else f"lives is one of: {', '.join(LIVES)}."
        agent.lifecycle_type = LIVES[lives]
        rest = {k: v for k, v in (agent.metadata_json or {}).items() if k != ONLY_FOR}
        agent.metadata_json = rest if lives == "kept" else {**rest, ONLY_FOR: _home(task)[lives]}
    if remember:
        if remember not in REMEMBERS:
            return f"remembers is one of: {', '.join(REMEMBERS)}."
        agent.memory_policy = {**(agent.memory_policy or {}), "remembers": remember}
    if act:
        if act not in ACTS:
            return f"acts is one of: {', '.join(ACTS)}."
        agent.metadata_json = {**(agent.metadata_json or {}), "acts": act}
    return ""


def make(db: Session, said: dict[str, Any], tools: list[str], by: str) -> Agent:
    """One that is kept, from its name, instructions, description and position."""
    from agentoodle.plugins.service import grant_tools
    from agentoodle.schemas import AgentCreate
    from agentoodle.services.agents import create_agent
    from agentoodle.voice import identity

    name, text = " ".join(str(said["name"]).split())[:120], str(said.get("instructions") or "").strip()
    _free(db, name)
    made = create_agent(db, AgentCreate(name=name, role=str(said.get("position") or said.get("role") or "specialist")[:80], description=str(said.get("description") or said.get("duties") or text.split("\n")[0]), lifecycle_type="persistent", system_prompt=text, metadata={"made_in": "chat", **({"named_by": "person"} if by == "person" else {})}))
    made.memory_policy = {**(made.memory_policy or {}), "remembers": "always"}
    grant_tools(db, made, tools, by, {"via": "structure"})       # what is risky still goes through the gate, each time
    identity.ensure(db)
    return made


def _free(db: Session, name: str) -> Agent | None:
    """One that is gone does not hold its name. Gives back who has it otherwise."""
    if (same := db.scalar(select(Agent).where(Agent.name == name))) is None or same.status != "retired":
        return same
    same.name = f"{name[:100]} ({str(same.id)[:8]})"
    db.flush()
    return None


def run(db: Session, args: dict[str, Any], groups: dict[str, list[str]], by: str, task: Task | None = None, own: frozenset[str] = frozenset()) -> dict[str, Any]:
    """`groups`: what the caller holds itself, each tool with the small ones behind it. It can hand on no more than that. `own`: what every agent has anyway (notes, memory, …): named along, it is no mistake."""
    from agentoodle.plugins.service import grant_tools, revoke_tools
    from agentoodle.schemas import AgentCreate
    from agentoodle.services.agents import create_agent

    action, name = str(args.get("action") or ""), " ".join(str(args.get("name") or "").split())
    if action == "list":
        called, plans = {str(a.id): a.name for a in here(db, task)}, list(db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True))))
        see = structure._Picture(db)
        return {"ok": True, **({"departments": structure.at_hand(db)} if see.departments else {}), "agents": [{"name": a.name, "role": a.role, **({"place": place} if (place := structure.words(see.place(a.id), see.department(a.id))) else {}), "instructions": a.system_prompt, "sees": sorted(called[i] for i in access.given_to_see(db, a) if i in called),
                                        "kind": kinds(a, plans), "remembers": remembers(a), "acts": acts(a), "plans": [p.name for p in plans if p.agent_ids and str(p.agent_ids[0]) == str(a.id)],
                                        "tools": sorted(g for g, small in groups.items() if set(small) & set(a.allowed_tools or []))}
                                       for a in here(db, task)]}
    if action in ("remove", "back", "arrange", "remove_department"):
        if task is not None and (task.trigger_json or {}).get("by") != "user":
            return {"ok": False, "error": "Only the person decides who is taken out or comes back, and which departments there are, and this work did not come from them. Propose it instead."}
        from agentoodle.services import agents as staff

        if action in ("arrange", "remove_department"):
            wanted = structure.filled(args.get("departments"))
            for p in (p for d in wanted for p in d.get("people") or []):
                if p.get("tools"):
                    p["tools"] = [t for t in p["tools"] if t in groups or t not in own]
            if unknown := [str(t) for d in wanted for p in d.get("people") or [] for t in p.get("tools") or [] if t not in groups]:
                return {"ok": False, "error": f"There is no tool {', '.join(unknown)} to hand on. There are: {', '.join(groups)}."}
            try:
                got = structure.remove(db, name, by) if action == "remove_department" else structure.arrange(
                    db, wanted, by, lambda p: make(db, p, [t for g in p.get("tools") or groups for t in groups[g]], by))
                db.commit()
            except ValueError as exc:
                db.rollback()
                return {"ok": False, "error": str(exc)}
            return {"ok": True, **got}
        agent = find(db, name, gone=action == "back")
        if agent is None:
            return {"ok": False, "error": nobody(db, name, away(db) if action == "back" else None)}
        return {"ok": True, **(staff.bring_back if action == "back" else staff.remove)(db, agent)}
    said, tools = str(args.get("instructions") or "").strip(), args.get("tools") and [t for t in args["tools"] if t in groups or t not in own]
    if unknown := [str(t) for t in tools or [] if t not in groups]:
        return {"ok": False, "error": f"There is no tool {', '.join(unknown)} to hand on. There are: {', '.join(groups)}."}
    small = [t for g in tools or [] for t in groups[g]]
    others = {str(n): named(db, n, task) for n in args.get("sees") or []}
    if gone := [n for n, a in others.items() if a is None]:
        return {"ok": False, "error": f"sees: there is no agent {', '.join(gone)}. There are: {', '.join(a.name for a in here(db, task)) or 'none yet'}."}
    if action == "change":
        agent = named(db, name, task)
        if agent is None:
            return {"ok": False, "error": nobody(db, name, here(db, task))}
        if wrong := _settle(agent, args, task):
            db.rollback()
            return {"ok": False, "error": wrong}
        agent.system_prompt = said or agent.system_prompt
        if tools is not None:
            revoke_tools(db, agent, [t for t in agent.allowed_tools or [] if t not in small])
            grant_tools(db, agent, small, by, {"via": "chat"})
        if args.get("sees") is not None:
            _let_see(db, agent, [a for a in others.values()], by)
        db.commit()
        return {"ok": True, "changed": agent.name}
    if action != "create" or not name or not said:
        return {"ok": False, "error": "create needs name, instructions and tools; the other actions are list, change, remove and back."}
    if (wrong := _settle(Agent(metadata_json={}, memory_policy={}), args, task)):
        return {"ok": False, "error": wrong}
    if _free(db, name) is not None:
        return {"ok": False, "error": f"There is an agent {name} already. To give it work, call helpers with \"agent\": \"{name}\"; action change makes it different; another agent needs another name."}
    lives = str(args.get("lives") or "kept")
    small = small if tools is not None or lives == "kept" else [t for some in groups.values() for t in some]          # a temporary one works with what its leader has
    made = create_agent(db, AgentCreate(name=name, role=str(args.get("role") or "specialist"), description=str(args.get("description") or said.split("\n")[0]), lifecycle_type="persistent",
                                        system_prompt=said, metadata={"made_in": "chat", **({"named_by": "person"} if args.get("name_given") else {})}))
    _settle(made, {"remembers": "job" if lives == "job" else "always", **{k: v for k, v in args.items() if v}}, task)
    _let_see(db, made, [a for a in others.values()], by)
    grant_tools(db, made, small, by, {"via": "chat"})             # what is risky still goes through the gate, each time
    db.commit()
    return {"ok": True, "made": made.name, "id": str(made.id), "kind": kinds(made, []), "how_to_use": "It gets work as a helper by its name, or by a plan of schedule with `agent`." + (" The person finds it under Agents." if lives == "kept" else f" It is gone when this {lives} is over; action change with lives kept keeps it.")}
