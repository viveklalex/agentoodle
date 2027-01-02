"""Leaders with a name. A short question is answered by the Overseer itself; work that takes longer gets a leader the person can talk to (docs/VOICE_PRD.md, 6.2 and 7.2).

A leader is an agent that is kept: it has a name, a manner, a voice and a memory of its own, and leads again when fitting work comes. Who leads what, and who a new one is, the model decides. The work itself
goes on as it was begun: the leader's name is put over it (`led_by`), nothing in it is begun anew.

Talking to one (`talk`): it answers beside its work from what it has in front of it, as for a standup. What the person wants changed becomes a new version of the plan, with what it touches and what stays
(`versions`), and reaches the work at its next step."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from agentoodle.jobs import team
from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.timeutil import aware, iso
from agentoodle.voice import identity, languages
from agentoodle.voice.models import LeaderWord, Meeting, MeetingWord

logger = logging.getLogger("agentoodle.overseer.leaders")
LONGER = timedelta(seconds=45)           # what takes longer is work somebody leads
ROUND = 10.0
OPEN = ("running", "queued", "planning", "awaiting_approval", "needs_configuration", "blocked")
Ask = Callable[..., Awaitable[dict[str, Any]]]

CHOOSE = ("You lead all jobs of one person. This job takes longer and gets a leader the person can talk to. `free` are your leaders who lead nothing now. If one of them fits this kind of work, take that one: \"take\" is its name "
          "and the rest stays \"\"; who has a place in a department leads what belongs there, before anybody else. `at_work` have parts of it already: does one of them lead it, take that one. Is it only about the platform itself (making or changing agents, departments, "
          "meetings, reminders, settings), you do it yourself: \"take\" is \"nobody\". Otherwise \"take\" is \"\" and you make a new one: \"name\", one first name that is easy to say and to hear, from any part of the world, and sounds unlike each of `names`; \"role\", two or three words; "
          "\"voice\", \"woman\" or \"man\", as people expect with that name; \"description\", one sentence on the kind of work it leads, not only this job; \"personality\", one or two sentences on how it is and talks, unlike the others. \"title\": this job in two to five words, in the language `job` is written in.")
_CHOOSE = {"type": "object", "required": ["take", "name", "voice", "role", "description", "personality", "title"], "properties": {k: {"type": "string"} for k in ("take", "voice", "name", "role", "description", "personality", "title")}}


def led_by(db: Session, task: Task) -> Agent | None:
    """Whom the person talks to about this job: who was put over it, or the agent it was given to."""
    for number in ((task.trigger_json or {}).get("led_by"), *(task.agent_ids or [])[:1]):
        if number and (a := db.get(Agent, UUID(str(number)))) is not None and not a.is_system:
            return a
    return None


def _busy(db: Session, but: UUID | None = None) -> set[str]:
    return {str((t.trigger_json or {}).get("led_by") or "") for t in db.scalars(select(Task).where(Task.status.in_(OPEN))) if t.id != but}


def all_of(db: Session) -> list[Agent]:
    return [a for a in db.scalars(select(Agent).where(Agent.status == "active", Agent.is_system.is_(False)).order_by(Agent.created_at)) if (a.metadata_json or {}).get("leads")]


def managers(db: Session) -> list[Agent]:
    """Who leads people in the structure. They can lead several jobs at a time, as their people do the work."""
    from agentoodle.core import structure

    see = structure._Picture(db)
    return [a for i, a in see.agents.items() if see.team(i)]


def waiting(db: Session, now: datetime | None = None) -> list[Task]:
    """Jobs of the person that take longer and have nobody over them yet."""
    now, out = now or datetime.now(timezone.utc), []
    for t in db.scalars(select(Task).where(Task.status.in_(("running", "awaiting_approval"))).order_by(Task.created_at)):
        began = db.scalar(select(ExecutionEvent.created_at).where(ExecutionEvent.task_id == t.id, ExecutionEvent.event_type == "task.started").order_by(ExecutionEvent.created_at).limit(1))
        if (t.trigger_json or {}).get("type") != "overseer" and began is not None and now - aware(began) >= LONGER and led_by(db, t) is None and not (t.trigger_json or {}).get("nobody_leads"):
            out.append(t)
    return out


def _made(db: Session, said: dict[str, Any]) -> Agent | None:
    from agentoodle.plugins.service import grant_tools
    from agentoodle.schemas import AgentCreate
    from agentoodle.services.agents import create_agent

    name = " ".join(str(said.get("name") or "").split()[:1])[:40]
    if len(name) < 2 or name.lower() in {a.lower() for a in db.scalars(select(Agent.name).where(Agent.status != "retired"))} or name.lower() == identity.overseer(db)["name"].lower():
        return None
    from agentoodle.core import agents

    agents._free(db, name)                                     # of one that is gone
    main = db.scalar(select(Agent).where(Agent.is_system.is_(True), Agent.status == "active").order_by(Agent.created_at).limit(1))
    made = create_agent(db, AgentCreate(name=name, role=str(said.get("role") or "job leader")[:80], description=str(said.get("description") or ""), lifecycle_type="persistent",
                                        system_prompt=str(said.get("description") or "You lead jobs."), metadata={"leads": True, "identity": {"personality": str(said.get("personality") or ""), "sounds": str(said.get("voice") or "")}}))
    made.memory_policy = {**(made.memory_policy or {}), "remembers": "always"}
    if main is not None and main.allowed_tools:
        grant_tools(db, made, list(main.allowed_tools), "overseer", {"via": "leads a job"})
    identity.ensure(db)
    return made


async def appoint(db: Session, task: Task, ask: Ask) -> Agent | None:
    """Puts a leader over a job. None when nobody could be found or made; then it is tried again at the next look."""
    busy, mine = _busy(db, task.id), all_of(db)
    from agentoodle.core import structure

    see, first = structure._Picture(db), managers(db)
    free = [*first, *(a for a in mine if str(a.id) not in busy and a not in first)]
    at_work = [h["name"] for h in team.of(db, [task])[task.id]["helpers"]]
    asked = {"job": task.prompt, **({"at_work": at_work} if at_work else {}), "free": [{"name": a.name, "role": a.role, "leads": a.description, **({"place": p} if (p := structure.words(see.place(a.id), see.department(a.id))) else {})} for a in free], "names": [identity.overseer(db)["name"], *db.scalars(select(Agent.name).where(Agent.status != "retired"))]}
    number = task.id
    db.commit()                                                # nothing is held while it thinks
    said: dict[str, Any] = {}
    try:
        said = json.loads((await ask("decision", [{"role": "system", "content": CHOOSE}, {"role": "user", "content": json.dumps(asked, ensure_ascii=False)}], _CHOOSE)).get("content") or "{}")
    except Exception as exc:  # noqa: BLE001 - the model is away: one of those who are there
        logger.warning("no leader could be chosen: %s: %s", type(exc).__name__, str(exc)[:200])
    said = said if isinstance(said, dict) else {}
    nobody = str(said.get("take") or "").strip().lower() == "nobody"
    who = None if nobody else next((a for a in free if a.name.lower() == str(said.get("take") or "").strip().lower()), None) or (_made(db, said) if said else None) or (free[0] if free and not said else None)
    task = db.get(Task, number, with_for_update=True)
    if nobody and task is not None:
        task.trigger_json = {**(task.trigger_json or {}), "nobody_leads": True}
        db.commit()
        return None
    if who is None or task is None or task.status not in OPEN:
        db.rollback()
        return None
    title = team._short(said.get("title"), 60)
    task.trigger_json = {**(task.trigger_json or {}), "led_by": str(who.id), **({"lead_as": title} if title and not (task.trigger_json or {}).get("lead_as") else {})}
    _event(db, "job.leader", f"{who.name} leads this job", number, {"agent_id": str(who.id), "name": who.name})
    db.commit()
    return who


def _event(db: Session, kind: str, text: str, task_id: UUID, details: dict[str, Any]) -> None:
    from agentoodle.services.execution_events import add_execution_event

    add_execution_event(db, kind, text, task_id=task_id, details=details)


def forget_old(db: Session) -> int:
    """What was said with leaders, and what was read out, is kept as many days as the person set in Profile; 0 keeps it for good."""
    days = identity.settings(db)["keep_words_days"]
    if not days:
        return 0
    before = datetime.now(timezone.utc) - timedelta(days=days)
    gone = db.execute(delete(LeaderWord).where(LeaderWord.created_at < before)).rowcount
    gone += db.execute(delete(MeetingWord).where(MeetingWord.created_at < before)).rowcount
    db.execute(delete(Meeting).where(Meeting.ended_at < before))
    gone += db.execute(delete(ExecutionEvent).where(ExecutionEvent.event_type == "voice.spoken", ExecutionEvent.created_at < before)).rowcount
    db.commit()
    return gone


async def forever() -> None:
    from agentoodle.activities import ask
    from agentoodle.db import PlatformSession
    from agentoodle.overseer import killswitch

    names = 0.0
    while True:
        try:
            if not killswitch.is_engaged():
                with PlatformSession() as db:
                    for number in [t.id for t in waiting(db)]:
                        if (task := db.get(Task, number)) is not None:
                            await appoint(db, task, ask)
                    forget_old(db)
                if time.monotonic() >= names:
                    names = time.monotonic() + 20
                    await identity.name_them(PlatformSession, ask)
        except Exception:  # noqa: BLE001 - the work goes on without a name over it
            logger.exception("the leaders could not be looked after")
        await asyncio.sleep(ROUND)


# ------------------------------------------------------------------------------------------------ the plan, and how it changed
def versions(db: Session, task: Task) -> list[dict[str, Any]]:
    """Every version of the plan, the first one first. The leader's notes are its plan; a change the person asked for begins a new version, and what was there before stays readable."""
    out: list[dict[str, Any]] = []
    for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == task.id, ExecutionEvent.event_type.in_(("agent.notes", "job.plan"))).order_by(ExecutionEvent.created_at, ExecutionEvent.id)):
        d = e.details or {}
        if e.event_type == "job.plan":
            out.append({"version": len(out) + 1, "at": iso(e.created_at), "why": d.get("why") or "", "plan": d.get("plan") or "", "affected": d.get("affected") or [], "stays": d.get("stays") or [], "void": d.get("void") or []})
        elif d.get("notes") and d.get("lead", True):
            if out:
                out[-1].update(plan=d["notes"], written_on=iso(e.created_at))             # it gets on with the same plan
            else:
                out.append({"version": 1, "at": iso(e.created_at), "why": "", "plan": d["notes"], "affected": [], "stays": [], "void": []})
    return out


# ------------------------------------------------------------------------------------------------ talking to a leader
ASIDE = ("The person speaks to you about this job{aloud}. {me} Your work is not interrupted by it; answer only this, then it goes on. What you say about the work is from what really happened above and from the record: what stands under "
         "running there has given no result yet. JSON:\n"
         "\"answer\": what you say to them, in their language: short and natural, as one talks{ear}. Do not promise what you cannot do, and do not say of a change they ask for now that it is done: it begins with your next step.\n"
         "\"change\": only when they want the work itself to be different or more: what changes, complete, as an instruction to yourself. \"\" for a question, an opinion, small talk, a word to go on, or what they asked for before and you know already.\n"
         "Only with a change: \"plan\": the plan as it stands after it, one part a line, those that are done marked so; \"affected\": the parts it touches; \"stays\": what is done and stays good; \"void\": what was done and is of no use any more "
         "(say that in the answer too); \"helpers\": for each of your helpers still at work whose part changes: its name, and \"what\", the new word for it, or \"stop\" when its part is not needed any more.\n"
         "\"control\": \"pause\", \"resume\" or \"stop\", only when they ask for just that, \"stop\" only when they clearly want the whole job ended; otherwise \"\".\n"
         "\"others\": what leaders of other jobs must know because of this: {{job, what}}, mostly empty. The other jobs: {others}\n\nFrom the record, {now}: {record}\n\nThey say: {text}")
OVER = ("You are {name}{role} and led a job that is over. {me} The person speaks to you about it{aloud}. What was asked:\n{asked}\n\nWhat came of it ({state}):\n{result}\n\nJSON: \"answer\": what you say, in their language, short and natural as one talks{ear}, "
        "from what stands here. \"new_job\": only when they want something done that is not done here: the whole task, so that it can be understood without this talk; else \"\". It begins only now: then the answer says that you are on it, and nothing of it is done or shown yet.\n\nTheir words: {text}")
_LIST = {"type": "array", "items": {"type": "string"}}
_ASIDE = {"type": "object", "required": ["answer", "change", "plan", "affected", "stays", "void", "helpers", "control", "others"], "properties": {
    "answer": {"type": "string"}, "change": {"type": "string"}, "plan": {"type": "string"}, "affected": _LIST, "stays": _LIST, "void": _LIST, "control": {"type": "string", "enum": ["", "pause", "resume", "stop"]},
    "helpers": {"type": "array", "items": {"type": "object", "required": ["name", "what"], "properties": {"name": {"type": "string"}, "what": {"type": "string"}}}},
    "others": {"type": "array", "items": {"type": "object", "required": ["job", "what"], "properties": {"job": {"type": "string"}, "what": {"type": "string"}}}}}}
_OVER = {"type": "object", "required": ["answer", "new_job"], "properties": {"answer": {"type": "string"}, "new_job": {"type": "string"}}}
EAR = ", two or three sentences: they hear it read out, so no lists, tables, links or signs; details stand on the screen"


def words(db: Session, task_id: UUID) -> list[dict[str, Any]]:
    return [{"id": str(w.id), "who": w.who, "name": w.name, "text": w.text, "spoken": w.spoken, "at": iso(w.created_at), **(w.payload or {})}
            for w in db.scalars(select(LeaderWord).where(LeaderWord.task_id == task_id).order_by(LeaderWord.created_at, LeaderWord.id))]


def _apply(db: Session, task: Task, said: dict[str, Any], who: dict[str, Any], text: str) -> dict[str, Any]:
    """What the leader understood becomes so. Returns what was done, for the page."""
    from agentoodle import activities
    from agentoodle.jobs import service as jobs

    did: dict[str, Any] = {}
    if change := str(said.get("change") or "").strip():
        _event(db, "job.plan", "The plan was changed", task.id, {"why": text, "change": change, **{k: said.get(k) for k in ("plan", "affected", "stays", "void")}})
        activities.tell(db, task.id, f"{text}\n\n(You understood it so, when they said it to you beside your work: {change})", by="person")
        db.flush()
        did["version"] = len(versions(db, task))
        did["change"] = change
        at_work = {h["name"].lower(): h for h in team.of(db, [task])[task.id]["helpers"] if h["state"] in ("at work", "waiting")}
        for h in said.get("helpers") or []:
            if (its := at_work.get(str(h.get("name") or "").lower())) and (what := str(h.get("what") or "").strip()):
                _event(db, "helper.told", f"{its['name']} was told of the change", task.id, {"key": its["key"], "text": what})
                did.setdefault("helpers", []).append({"name": its["name"], "what": what})
    if (control := said.get("control")) in ("pause", "resume", "stop"):
        done = {"pause": jobs.pause, "resume": jobs.resume, "stop": jobs.end}[control](db, task)
        did["control"] = control if done else ""
    there = {str(t.id): t for t in db.scalars(select(Task).where(Task.status == "running")) if t.id != task.id}
    for o in said.get("others") or []:
        other = next((n for n in there if len(str(o.get("job") or "")) >= 8 and n.startswith(str(o.get("job")))), None)
        if other and str(o.get("what") or "").strip():
            activities.tell(db, UUID(other), f"From the job \"{team.title(task)}\", led by {who['name']}: {o['what']}", by="overseer")
            did["passed_on"] = did.get("passed_on", 0) + 1
    return did


async def talk(task_id: UUID, text: str, spoken: bool, ask: Ask, session: Any = None) -> dict[str, Any]:
    """The person says something to the leader of a job. {answer, who, did}"""
    from agentoodle.db import PlatformSession
    from agentoodle.overseer import lead

    session = session or PlatformSession
    with session() as db:
        task = db.get(Task, task_id)
        if task is None:
            raise KeyError("There is no such job.")
        agent = led_by(db, task)
        who = identity.of(db, agent)
        db.add(LeaderWord(task_id=task_id, who="person", text=text, spoken=spoken))
        db.commit()
        earlier = [{"role": "user" if w["who"] == "person" else "assistant", "content": w["text"]} for w in words(db, task_id)[:-1]]
        over, me = task.status in team.OVER, identity.words(who)
        aloud, ear = (", aloud", f"{EAR} ({languages.of(identity.settings(db)['language'])['says']})") if spoken else ("", "")
        if over:
            messages = [*earlier, {"role": "user", "content": OVER.format(name=who["name"], role=f", {who.get('role')}" if who.get("role") else "", me=me, aloud=aloud, ear=ear, asked=task.prompt, state=task.status,
                                                                         result=(task.result or {}).get("final_output") or task.error or "nothing was kept", text=text)}]
        else:
            mine = next((j for j in lead.under_way(db, log=True) if j["id"] == str(task_id)), {})
            others = [{k: j[k] for k in ("id", "job", "leader")} for j in lead.under_way(db, but=task_id) if j["theirs"]]
            before = lead._talk(task_id) or [{"role": "user", "content": task.prompt or ""}]
            aside = ASIDE.format(aloud=aloud, ear=ear, me=f"You are {who['name']}. {me}".strip(), others=json.dumps(others, ensure_ascii=False) if others else "none", now=lead._now(), text=text,
                                 record=json.dumps({k: v for k, v in mine.items() if k not in ("id", "theirs", "leader")}, ensure_ascii=False, default=str))
            messages = [*before, *([{"role": "user", "content": "What you and the person said to each other beside the work so far:\n" + "\n".join(f"{'They' if m['role'] == 'user' else 'You'}: {m['content']}" for m in earlier)}] if earlier else []),
                        {"role": "user", "content": aside}]
        db.commit()
    said = json.loads((await ask("decision" if over else "agent", messages, _OVER if over else _ASIDE)).get("content") or "{}")
    said = said if isinstance(said, dict) else {}
    with session() as db:
        task, did = db.get(Task, task_id), {}
        if over and str(said.get("new_job") or "").strip():
            from agentoodle.core import begin

            new = begin.job(db, str(said["new_job"]), trigger={"type": "leader", "by": "user", "after_job": str(task_id), **({"led_by": str(agent.id)} if agent is not None else {})})
            db.flush()
            did["new_job"] = str(new.id)
        elif not over and task is not None and task.status not in team.OVER:
            did = _apply(db, task, said, who, text)
        answer = str(said.get("answer") or "").strip() or "I did not get that. Please say it again."
        db.add(LeaderWord(task_id=task_id, who="leader", name=who["name"], text=answer, spoken=spoken, payload={"did": did} if did else {}))
        db.commit()
        return {"answer": answer, "who": who["name"], "key": who["key"], "voice": identity.sound(db, who), "did": did}
