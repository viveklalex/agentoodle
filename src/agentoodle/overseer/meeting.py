"""A meeting of the person with their agents (owner, 2027-01-01). Whoever leads a job under way sits there by itself; others can be called in, also those whose work is done.

The Overseer chairs. After each word the model decides who speaks next, or that it is the person's turn, and gives that one its words: from its own record, in its own manner; they are heard in its own voice. One call for
both (two after each other let the person wait 26 seconds). What the person asks for in the
meeting becomes a job. A word counts as said only when it was heard: the page says so, and what the person broke into counts as far as it got. The next word is thought of while the one before is still being spoken."""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from agentoodle.core import agents as core
from agentoodle.core import structure
from agentoodle.jobs import team
from agentoodle.models import Agent, AgentInstance, ExecutionEvent, Task
from agentoodle.overseer import at_once, lead, leaders
from agentoodle.timeutil import aware, iso
from agentoodle.voice import identity, languages
from agentoodle.voice.models import Meeting, MeetingWord
from agentoodle.whereabouts import here as here_
from agentoodle.whereabouts import zone

logger = logging.getLogger("agentoodle.overseer.meeting")
Ask = Callable[..., Awaitable[dict[str, Any]]]
LEFT = timedelta(minutes=30)              # nobody has the meeting open any more: then it is over
AWAY = timedelta(minutes=3)               # the page that held it says nothing any more (it tells every few seconds that it is there): another one may take it up

TURN = ("You lead a spoken meeting of {person} with their agents. Its chair is {me}, the Overseer, who leads all agents. {manner} You get who is here, each with its manner and its own record (what it does, did, and said), and what was said. "
        "Decide who speaks now and give that one its words. As in a good meeting: has nobody said anything yet, {me} greets in one sentence and begins; those speak who have something to say about the matter, each on what it knows best, and they answer each other; nobody goes round the table "
        "for its own sake, nothing is said twice. Has {person} said or asked something, whoever it is for, or knows it best, answers it at once with the thing itself: {me} does not greet then, does not say the question again and does not hand it on, and speaks first only when it is the one who knows. It is a real discussion: once one has answered, whoever knows more, knows it better or sees it otherwise comes in by itself: adds what is missing, offers something better, puts right a wrong figure or fact, or disagrees and says why. Who is contradicted answers: holds to it with reasons, or changes its mind and says so. Each speaks from its own place, knowledge and record and says what it rests on, and looks after what its own work stands for, also against another's. Nobody disagrees for show, and nobody only agrees. When nothing new comes any more, {me} says in one or two sentences what is agreed, what stays open and who sees it differently, and leaves to {person} what is theirs to decide. Everybody here was called in by {person}, also those whose own work is over (over): they are here to tell of it. What only {person} can answer is asked of {person} and of no agent; and no agent, {me} neither, sends another off to do something: what should be done is put to {person}, who says yes or no. What is only the name of the matter is no order. A record and an earlier meeting tell how it was on their day. Whom these_agents_exist_no_longer names is gone since then, whatever they say: nobody lists such a one or says it is still there. What earlier_meetings left open or agreed and nobody spoke of yet, {me} asks for where it belongs to the matter, once. Is there an agenda, {me} names it in the first sentence and leads from point to point: each is spoken of by those it concerns, and {me} says what comes next, until all are done; {person} may change it at any time. In a standup each says in turn, from its own record, what it did last, what it does now and what it waits for.\n"
        + identity.WHAT_THEY_ARE +
        "What {person} says was heard by a microphone: names and technical words are often written down wrongly, as others that sound alike. {person} comes first: whom they name answers itself; otherwise the one who knows it, or {me}, who can answer for everybody from their records. JSON, in this order:\n"
        "\"meant\": new_words as they were surely meant, whole: each name and technical word that sounds like another one put right, going by what one would sensibly ask for and by what was said before (the newest SQ light version is the newest SQLite version); empty when there are none. Everything that follows goes by this, with these spellings.\n"
        "\"ends\": what {person} wants to have ended by new_words. \"an answer\": somebody is speaking or has just answered, and they have heard enough of it (stop, enough, thank you): the meeting goes on and waits for them. \"the meeting\": they say so of the meeting itself or take leave of everybody (let us end here, we are done, that is all for today, goodbye); then {me} says goodbye. Else \"nothing\".\n"
        "{at_once}"
        "\"work\": what {person} asks for with new_words, what they have said since the last answer, that somebody has to do (make, write, save, send, look up, compare, change, anything a spoken word alone does not settle) and that is not among the jobs under begun. Asking how a job stands, or speaking of it, orders nothing; nor does wanting something explained, a view, or an answer: that is said here, by who speaks. Each: {{\"task\": the whole task, so "
        "that it can be understood without the meeting, \"by\": the name of who does it, whom they named or whom it suits, or {me}; one whose work is over takes nothing new}}. It begins as a job the moment you write it here, and only then. Empty when they only asked, told or "
        "chatted. Never what an agent only proposed.\n"
        "\"who\": the name of who speaks now, one of those here, or {me}.\n"
        "\"not_done_yet\": everything asked for in this meeting that has no result yet: all you wrote in work, and each job under begun that is not done. Of these the words that follow can only say that they begin or are under way.\n"
        "\"known\": what the record of that one, or what was said here, really holds about this matter, in few words; \"nothing\" where it holds nothing. What {person} owns, uses, pays or lived through, what happened and what was measured, is known only from there.\n"
        "\"text\": what it says, as itself and in its own manner, in the language of {person} ({language}): one to three short sentences as one talks; no lists, links or signs, it is heard. Only from its own record and from what was said; where there is nothing it says so "
        "openly. Never made-up work, numbers or results: it builds on known. What its trade knows in general it may say, as that (usually, as a rule, an estimate), never as something seen or done here; what would have to be known to decide it says too, and who could find it out. Nobody promises a deed or a day for it: a step that should follow and is no job yet is offered to {person} (shall I book it?). Beside what stands in at_once, in the meeting itself nobody makes, saves, sends or fetches anything; only jobs do. So what was asked for here is done only when its job stands under begun as done; while it is in work above, or under begun "
        "and not done, it begins or is under way, and the words say that, never that it is done or saved.\n"
        + at_once.CLAIM +
        "\"comes_in\": each who is here and who, after these words, has something of its own to them that was not said yet, from its record or its place, \"who\" and in few words \"what\": a wrong figure or fact it would put right, a point that is missing, a better way, a reason against it, or an answer to being contradicted. It counts only when it can say that now, from what it knows: wanting to know something, offering to look, or agreeing is none. Look through everybody here for it, one by one; empty when there is nobody, and in small talk.\n"
        "\"waits\": true when after this it is for {person} to speak: they are asked something themselves, or what there was to say is said and comes_in is empty. While somebody comes in it is false, and that one speaks next. Does it go on only with what {person} knows or decides, or with a job they have to agree to, then the one who speaks now says where the talk stands, puts that question or that job to {person}, and it is true.\n"
        "{found}"
        "Everything asked for so far was done at once (did), has become a job, or it has not been done at all.")
_TURN = {"type": "object", "required": ["meant", "ends", "at_once", "work", "who", "not_done_yet", "known", "text", "claimed", "comes_in", "waits", "found"], "properties": {
    "meant": {"type": "string"}, "ends": {"type": "string", "enum": ["nothing", "an answer", "the meeting"]}, "at_once": at_once.schema(True),
    "work": {"type": "array", "items": {"type": "object", "required": ["task", "by"], "properties": {"task": {"type": "string"}, "by": {"type": "string"}}}},
    "who": {"type": "string"}, "not_done_yet": {"type": "array", "items": {"type": "string"}}, "known": {"type": "string"}, "text": {"type": "string"}, "claimed": at_once.claimed(True), "comes_in": {"type": "array", "items": {"type": "object", "required": ["who", "what"], "properties": {"who": {"type": "string"}, "what": {"type": "string"}}}}, "waits": {"type": "boolean"}, "found": at_once.FOUND_}}
MINUTES = ("You are {me}, the Overseer. The meeting with {person} is over. Write what stays of it, in their language, only what was said. JSON: \"title\": what it was about, three to seven words; \"summary\": two to five plain sentences; "
           "\"agreed\": what was decided or begun, one line each, with who does it; \"open\": what they left undecided, and what somebody really asked or raised in the meeting and got no answer to, one line each; mostly empty; \"differing\": who saw something otherwise to the end, one line each with who, what and why; empty when they came to one view. Each thing stands in one of agreed and open: that something stays open is no decision, it belongs in open; what was only told, asked and answered, or who came and went, belongs in neither. Nothing of your own in any of it.")
_LIST = {"type": "array", "items": {"type": "string"}}
_MINUTES = {"type": "object", "required": ["title", "summary", "open", "agreed", "differing"], "properties": {"title": {"type": "string"}, "summary": {"type": "string"}, "open": _LIST, "agreed": _LIST, "differing": _LIST}}

AMONG = ("Agents of {person} meet among themselves, without {person}. {by} called it, {me}, the Overseer, chairs. You get who is here, each with its place, its manner and its own record, the matter, and the points to settle. Write what they say to each other until the points are settled or it is clear what keeps them from it. "
         + identity.WHAT_THEY_ARE +
         "Each speaks only from its own record, from the matter and from what was said here. Which programs, services, firms, people, amounts or dates {person} has or uses, nobody here knows unless it stands there: then it is not named, not even as an example, but it is open, with who finds it out.  It is a real discussion: others add what is missing, offer something better, put right what is wrong, object where there is a real reason to, each for what its own work stands for and with what it rests on; who is contradicted holds to it with reasons or changes its mind. Nobody disagrees for show, nobody agrees for the sake of agreeing, nothing is said twice, and no work, number or result is made up. Nothing is carried out in the meeting: what follows from it is done after it. "
         "What only {person} can decide (money, messages to people outside, what cannot be undone, their own plans and tastes) they do not decide; it goes to them with what the agents would advise. JSON, in the language of {person} ({language}):\n"
         "\"known\": first, for each who is here, what its record really says about this matter; \"nothing\" where it says nothing. All that follows is built on this alone.\n"
         "\"said\": each word in its order: \"who\", one of those here or {me}, and \"text\", one to four sentences.\n"
         "\"summary\": two to five plain sentences. \"agreed\": what was decided, each a plain sentence that says what, why, and who does what next. \"open\": what stays undecided and what is missing for it. \"differing\": who still sees something otherwise, with the reason; empty when nobody does.\n"
         "\"for_the_person\": what {person} has to decide, each a plain sentence with the advice; mostly empty.\n"
         "\"worth_telling\": one or two sentences to {person} when what came of it matters to them now, else empty.")
_AMONG = {"type": "object", "required": ["known", "said", "summary", "agreed", "open", "differing", "for_the_person", "worth_telling"], "properties": {
    "known": _LIST,
    "said": {"type": "array", "items": {"type": "object", "required": ["who", "text"], "properties": {"who": {"type": "string"}, "text": {"type": "string"}}}},
    "summary": {"type": "string"}, "agreed": _LIST, "open": _LIST, "differing": _LIST, "for_the_person": _LIST, "worth_telling": {"type": "string"}}}


def person(db: Session) -> str:
    from agentoodle.agents.fundamentals import load_profile

    return str((load_profile(db) or {}).get("name") or "").split(" ")[0] or "the person"


# ------------------------------------------------------------------------------------------------ who can come
def called(name: str) -> str:
    """A name as one says it."""
    return " ".join(str(name or "").replace("_", " ").split())


def _same(a: str, b: str) -> bool:
    return called(a).lower() == called(b).lower()


def _jobs(db: Session, some: list[Agent]) -> dict[str, list[Task]]:
    """What each of these led or did itself, the newest first."""
    of: dict[str, dict[Any, Task]] = {str(a.id): {} for a in some}
    if not of:
        return {}
    took = {}
    for agent, task in db.execute(select(AgentInstance.agent_id, AgentInstance.task_id).where(AgentInstance.task_id.is_not(None), AgentInstance.agent_id.in_([a.id for a in some]))):
        took.setdefault(task, set()).add(str(agent))
    for t in db.scalars(select(Task).order_by(Task.created_at.desc())):
        if (t.trigger_json or {}).get("type") != "overseer":
            for number in {(t.trigger_json or {}).get("led_by"), *(t.agent_ids or []), *took.get(t.id, ())} & of.keys():
                of[number][t.id] = t
    return {k: list(v.values()) for k, v in of.items()}


def _shown(db: Session, some: list[Agent]) -> list[dict[str, Any]]:
    of, out, see = _jobs(db, some), [], structure._Picture(db)
    for a in some:
        i, mine = {**((a.metadata_json or {}).get("identity") or {}), "key": str(a.id), "name": a.name, "role": a.role, "description": a.description, "leads": bool((a.metadata_json or {}).get("leads"))}, of[str(a.id)]
        now, done = [t for t in mine if t.status in leaders.OPEN and a.status == "active"], [t for t in mine if t.status in team.OVER]
        out.append({**{k: i.get(k) for k in ("key", "role", "description", "tone", "personality", "hue", "leads")}, "name": called(a.name), "place": structure.words(see.place(a.id), see.department(a.id)), "position": getattr(see.place(a.id), "position", ""), "department": getattr(see.department(a.id), "name", ""), "over": a.status != "active", "active": bool(now),
                    "now": [{"task_id": str(t.id), "title": team.title(t), "state": team.STATES.get(t.status, t.status)} for t in now],
                    "did": len(done), "last": {"task_id": str(done[0].id), "title": team.title(done[0]), "state": team.STATES.get(done[0].status, done[0].status), "at": iso(done[0].finished_at)} if done else None,
                    "tools": list(a.allowed_tools or []), "since": iso(a.created_at)})
    return out


def people(db: Session, also: list[str] | None = None) -> list[dict[str, Any]]:
    """Everybody who can sit there, as the page shows them. `active`: leads or does a job right now. `also`: those who were called in though their work is over."""
    some = list(db.scalars(select(Agent).where(Agent.is_system.is_(False), Agent.status == "active").order_by(Agent.created_at)))
    some += [a for k in also or [] if (a := db.get(Agent, UUID(k))) is not None and not a.is_system and a not in some]
    identity.ensure(db, some)
    return _shown(db, some)


def finished(db: Session) -> list[dict[str, Any]]:
    """Agents whose work is over, the last one first. They can be called in and tell of it."""
    some = list(db.scalars(select(Agent).where(Agent.is_system.is_(False), Agent.status != "active").order_by(Agent.created_at.desc())))
    return sorted((p for p in _shown(db, some) if p["did"]), key=lambda p: p["last"]["at"] or "", reverse=True)


def invited(them: list[dict[str, Any]]) -> list[str]:
    """Who is asked when the person chose nobody: who is at work; else who has done something; else whoever there is."""
    return [p["key"] for p in them if p["active"]] or [p["key"] for p in them if p["did"]] or [p["key"] for p in them]


# ------------------------------------------------------------------------------------------------ the meeting itself
def now(db: Session) -> Meeting | None:
    m = db.scalar(select(Meeting).where(Meeting.ended_at.is_(None)).order_by(Meeting.created_at.desc()).limit(1))
    gone = datetime.now(timezone.utc) - aware(m.seen_at) if m is not None else AWAY
    if gone > LEFT:
        m.ended_at = m.seen_at                                                        # its minutes are written by `tidy`
        m = None
    elif m is not None and m.page and gone > AWAY:
        m.page = ""
    db.flush()
    return m


def held(db: Session, last: int = 5, days: int = 30) -> list[dict[str, Any]]:
    """What the last meetings came to: so that nobody has to be told again what was agreed."""
    since, here = datetime.now(timezone.utc) - timedelta(days=days), ZoneInfo(zone())
    rows = [m for m in db.scalars(select(Meeting).where(Meeting.ended_at.is_not(None), Meeting.created_at > since).order_by(Meeting.created_at.desc())) if (m.minutes or {}).get("summary")][:last]
    return [{"title": m.title or m.topic, "on": aware(m.created_at).astimezone(here).strftime("%a %d %b %H:%M"), "with": [called(a.name) for k in m.people or [] if (a := db.get(Agent, UUID(k))) is not None],
             **{k: v for k, v in (m.minutes or {}).items() if v}} for m in rows]


async def tidy(ask: Ask, session: Any = None) -> int:
    """Writes the minutes of meetings that ended without them: the window was closed, another one began, the model did not answer. (scheduler.py)"""
    from agentoodle.db import PlatformSession

    session, now_ = session or PlatformSession, datetime.now(timezone.utc)
    with session() as db:
        now(db)
        late = [m.id for m in db.scalars(select(Meeting).where(Meeting.ended_at.is_not(None), Meeting.ended_at > now_ - timedelta(days=1), Meeting.ended_at < now_ - timedelta(minutes=2)))
                if not m.minutes and any(w.who == "person" for w in _all(db, m))]
        db.commit()
    for number in late:
        await end(number, ask, session)
    return len(late)


def meant(db: Session, name: str) -> list[str]:
    """A department, a level or a position, where an agent's name was expected: those who stand there."""
    if some := structure.who(db, name):
        return [str(a.id) for a in some]
    if (d := structure.find(db, name)) is not None:
        raise ValueError(f"Nobody is in {d.name} yet.")
    there = structure.all_of(db)
    raise ValueError(f"There is no agent {name} here{', and no department, level or position of that name' if there else ''}. There are: {', '.join(called(x.name) for x in core.kept(db)) or 'none'}{'; departments: ' + ', '.join(d.name for d in there) if there else ''}.")


def _numbers(db: Session, some: list[str] | None) -> list[str]:
    """Agents by their number or their name. A name was passed over in silence, and "a meeting with Sofia" was one with everybody (2027-01-02)."""
    out = []
    for k in some or []:
        try:
            out.append(str(UUID(str(k))))
        except ValueError:
            if str(k).strip().lower() in ("overseer", identity.overseer(db)["name"].lower()):
                continue                                      # chairs every meeting
            out += [str(a.id)] if (a := core.find(db, k)) is not None else meant(db, str(k))
    return list(dict.fromkeys(out))


def begin(db: Session, topic: str, with_: list[str] | None, page: str, agenda: list[str] | None = None) -> Meeting:
    if (old := now(db)) is not None:
        old.ended_at = datetime.now(timezone.utc)
    with_ = None if with_ is None else _numbers(db, with_)
    them = people(db, with_)
    wanted = [k for k in (with_ if with_ is not None else invited(them)) if k in {p["key"] for p in them}]
    m = Meeting(topic=topic.strip(), people=wanted, page=page, agenda=agenda or None)
    db.add(m)
    db.flush()
    return m


def leave(m: Meeting, keys: list[str]) -> None:
    m.people = [k for k in m.people or [] if k not in keys]
    m.sent_away = list(dict.fromkeys([*(m.sent_away or []), *keys]))


def sit_down(m: Meeting, keys: list[str]) -> None:
    m.people = list(dict.fromkeys([*(m.people or []), *keys]))
    m.sent_away = [k for k in m.sent_away or [] if k not in keys]


def _all(db: Session, m: Meeting) -> list[MeetingWord]:
    return list(db.scalars(select(MeetingWord).where(MeetingWord.meeting_id == m.id).order_by(MeetingWord.number)))


def _add(db: Session, m: Meeting, **what: Any) -> MeetingWord:
    db.flush()
    w = MeetingWord(meeting_id=m.id, number=max((x.number for x in _all(db, m)), default=0) + 1, **what)
    db.add(w)
    db.flush()
    return w


def word(w: MeetingWord) -> dict[str, Any]:
    return {"id": str(w.id), "key": w.who, "name": w.name, "text": w.text, "how": w.how, "at": iso(w.created_at), **(w.payload or {})}


def shown(db: Session, m: Meeting) -> dict[str, Any]:
    them = {p["key"]: p for p in people(db, m.people)}
    me = identity.overseer(db)
    return {"id": str(m.id), "topic": m.topic, "agenda": m.agenda or [], "title": m.title, "page": m.page, "began": iso(m.created_at), "ended": iso(m.ended_at), "minutes": m.minutes or {}, "overseer": {k: me.get(k) for k in ("key", "name", "hue", "tone", "personality")},
            "people": [them[k] for k in m.people or [] if k in them], "words": [word(w) for w in _all(db, m) if w.how in ("said", "heard", "interrupted")]}


def _record(db: Session, agent: Agent, room: str = "") -> dict[str, Any]:
    """What one has in front of it when it speaks: what it leads now, from the log, and what it did, the newest whole. Work from a personal room is spoken of only in that `room`."""
    every = _jobs(db, [agent])[str(agent.id)]
    jobs, gone = [t for t in every if not (t.trigger_json or {}).get("private") or (t.trigger_json or {}).get("room") == room], core.away(db)
    hidden = [t.id for t in every if t not in jobs]
    def since(t: Task) -> dict[str, Any]:
        out = core.since_then(gone, f"{t.prompt} {(t.result or {}).get('final_output') or ''}", t.finished_at)
        return {"since_then": out} if out else {}
    told = list(dict.fromkeys(d["assistant_text_preview"] for d in db.scalars(select(ExecutionEvent.details).where(ExecutionEvent.agent_id == agent.id, ExecutionEvent.event_type == "llm.response", *([or_(ExecutionEvent.task_id.is_(None), ExecutionEvent.task_id.not_in(hidden))] if hidden else [])).order_by(ExecutionEvent.created_at.desc()))
                               if d and d.get("assistant_text_preview")))[:3]
    under = {j["id"]: {k: v for k, v in j.items() if k not in ("id", "theirs", "leader")} for j in lead.under_way(db, lambda t: any(t.id == x.id for x in jobs), log=True)} if any(t.status in leaders.OPEN for t in jobs) else {}
    over = [t for t in jobs if t.status in team.OVER]
    return {"at_work_on": list(under.values()) or "nothing", "jobs_done": len(over),
            "last": [{"job": t.prompt, "state": t.status, "ended": here_(t.finished_at), "what_came_of_it": (t.result or {}).get("final_output") or t.error or "", **since(t)} for t in over[:3]] or "nothing yet: no job was ever given to it",
            "before": [{"job": team.title(t), "state": t.status, "ended": here_(t.finished_at)} for t in over[3:]], **({"what_it_said_last": told} if told else {}), "tools": list(agent.allowed_tools or [])}


def _said(m: Meeting, words: list[MeetingWord]) -> list[dict[str, str]]:
    return [{"who": w.name, "says": w.text, **({"broken_off": "the person began to speak"} if w.how == "interrupted" else {}), **({"did": did} if (did := (w.payload or {}).get("did")) else {}), **({"wanted_to_come_in": c} if w is words[-1] and (c := (w.payload or {}).get("comes_in")) else {})} for w in words]


def _begun(db: Session, words: list[MeetingWord]) -> list[dict[str, Any]]:
    """The jobs this meeting began, as they stand now."""
    out = []
    for j in (j for w in words for j in (w.payload or {}).get("begun") or []):
        t = db.get(Task, UUID(j["task_id"]))
        out.append({"task": j["task"], "by": j["by"], **({"state": team.STATES.get(t.status, t.status), **({"what_came_of_it": (t.result or {}).get("final_output") or t.error or ""} if t.status in team.OVER else {})} if t is not None else {})})
    return out


async def next_(number: UUID, page: str, ask: Ask, session: Any = None) -> dict[str, Any] | None:
    """Who speaks next, with what. None: it was overtaken, because the person said something meanwhile. LookupError: the meeting is over, or goes on in another window."""
    from agentoodle.db import PlatformSession

    session = session or PlatformSession

    def still(db: Session) -> Meeting:
        m = db.get(Meeting, number)
        if m is None or m.ended_at is not None or m.page != page:
            raise LookupError("This meeting is over, or goes on in another window.")
        return m

    with session() as db:
        m = still(db)
        m.seen_at = datetime.now(timezone.utc)
        them = {p["key"]: p for p in people(db, m.people)}
        new = [k for k, p in them.items() if p["active"] and k not in (m.people or []) and k not in (m.sent_away or [])]
        if new:
            m.people = [*(m.people or []), *new]                                     # who begins to lead something sits down by itself
        here, me, name = [them[k] for k in m.people or [] if k in them], identity.overseer(db), person(db)
        language = languages.of(identity.settings(db)["language"])["says"]
        words = [w for w in _all(db, m) if w.how != "dropped"]
        last, begun = words[-1].number if words else 0, _begun(db, words)
        new_words = [w.text for w in words[max((n for n, w in enumerate(words) if w.who != "person"), default=-1) + 1:]]
        agents = {str(a.id): a for a in db.scalars(select(Agent).where(Agent.id.in_([UUID(p["key"]) for p in here])))}
        seen = {"now": lead._now(), "all_agents_there_are": [called(a.name) for a in core.kept(db)], "these_agents_exist_no_longer": [f"{called(a.name)}, taken out {here_(a.updated_at)}" for a in core.away(db)] or "none",
                "matter": m.topic or "none was named", **({"agenda": m.agenda} if m.agenda else {}),
                **({"departments": its} if (its := structure.at_hand(db)) else {}), "here": [{"name": p["name"], "role": p["role"], **({"place": p["place"]} if p["place"] else {}), "for": p["description"], "manner": identity.words(p), **({"over": True} if p["over"] else {}), "record": _record(db, agents[p["key"]])} for p in here],
                "other_agents_not_here": [{"name": p["name"], "role": p["role"]} for k, p in them.items() if k not in (m.people or [])], "earlier_meetings": held(db, 3) or "none", "new_words": new_words or "nothing new", "begun": begun or "no job was begun in this meeting yet", "said": _said(m, words) or "nothing yet, the meeting begins"}
        db.commit()

    async def think(more: dict[str, Any]) -> dict[str, Any]:
        how = TURN.format(found=at_once.FOUND.format(person=name), language=language, me=me["name"], person=name, manner=identity.words(me), at_once=at_once.words(name, "work", True) if asked else f'"at_once": stays empty now: {name} has said nothing new.\n')
        return json.loads((await ask("decision", [{"role": "system", "content": how}, {"role": "user", "content": json.dumps({**seen, **more}, ensure_ascii=False, default=str)}], _TURN)).get("content") or "{}")

    asked = bool(words) and words[-1].who == "person"                    # only what they have just said is carried out, never what the matter or an agent says
    plan, did = await think({}), []
    if asked:
        with session() as db:
            if any(w.number > last for w in _all(db, still(db))):
                return None
        new, did = await at_once.by_hand(plan, think, session, number)
        plan = {**new, "work": plan.get("work")}
    new, _ = await at_once.only_what_is_known(plan, think, {**seen, "did": did})
    plan = {**new, "work": plan.get("work"), "ends": plan.get("ends")}
    bare = lambda t: " ".join(re.findall(r"\w+", str(t or "").casefold()))  # noqa: E731
    heard = {bare(w.text) for w in words[max((n for n, w in enumerate(words) if w.who == "person"), default=-1) + 1:]}
    if not asked and bare(plan.get("text")) in heard:                     # word for word what was said already: nothing new comes, so the talk is at its end or waits for the person
        plan = await think({"just_tried_again": f"{plan.get('text')} This was said already. Either somebody has something new, or {me['name']} says in a sentence where the matter stands and what {name} can decide or tell, and waits."})
        if bare(plan.get("text")) in heard:
            return None
    who = next((p for p in here if _same(p["name"], plan.get("who"))), None)
    text = str(plan.get("text") or "").strip()
    come = [c for c in plan.get("comes_in") or [] if any(_same(p["name"], c.get("who")) for p in here if p is not who) or who is not None and _same(me["name"], c.get("who"))]
    waits = plan.get("waits") is True and not come
    with session() as db:
        m = still(db)
        if any(w.number > last for w in _all(db, m)):
            return None                                                                   # the person spoke: this is no longer what follows
        speaker = identity.of(db, db.get(Agent, UUID(who["key"])) if who else None)
        jobs = [_start(db, m, here, w, " ".join(new_words)) for w in (plan.get("work") or [] if asked else []) if str(w.get("task") or "").strip() and not any(_same(w["task"], j["task"]) and not j.get("what_came_of_it") for j in begun)]
        ends = plan.get("ends") == "the meeting" and any(w.who == "person" for w in words)
        w = _add(db, m, who=speaker["key"], name=called(speaker["name"]), text=text or "Please go on.", how="planned", payload={**({"begun": jobs} if jobs else {}), **({"comes_in": come} if come else {}), **({"did": did} if did else {})})
        out = {"changed": bool(did), **word(w), "sound": identity.sound(db, speaker), "hue": speaker.get("hue"), "waits": waits or not text, "ends": ends}
        db.commit()
        return out


def _start(db: Session, m: Meeting, here: list[dict[str, Any]], work: dict[str, Any], owner_said: str = "") -> dict[str, str]:
    from agentoodle.core import begin as jobs

    by = next((p for p in here if _same(p["name"], work.get("by")) and not p["over"]), None)
    t = jobs.job(db, str(work["task"]), trigger={"type": "meeting", "by": "user", "meeting": str(m.id), **({"owner_said": owner_said} if owner_said else {}), **({"led_by": by["key"]} if by and by["leads"] else {})}, agent_ids=[by["key"]] if by and not by["leads"] else None)
    db.flush()
    return {"task_id": str(t.id), "task": str(work["task"]), "by": by["name"] if by else identity.overseer(db)["name"]}


def said(db: Session, m: Meeting, text: str, spoken: bool) -> MeetingWord:
    """The person speaks. What was thought of but not said yet is dropped."""
    for w in _all(db, m):
        if w.how == "planned":
            w.how = "dropped"
    m.seen_at = datetime.now(timezone.utc)
    return _add(db, m, who="person", name=person(db), text=text, how="said", payload={"spoken": True} if spoken else {})


def heard(db: Session, m: Meeting, number: UUID, how: str, text: str | None) -> None:
    w = db.get(MeetingWord, number)
    if w is None or w.meeting_id != m.id or w.who == "person" or w.how not in ("planned", "dropped"):
        return
    if how == "interrupted" and not (text or "").strip():
        w.how = "dropped"
    else:
        w.how, w.text = how, text.strip() if how == "interrupted" and text else w.text


async def end(number: UUID, ask: Ask, session: Any = None) -> dict[str, Any]:
    """It is over at once; what stays of it is written down after that."""
    from agentoodle.db import PlatformSession

    session = session or PlatformSession
    with session() as db:
        m = db.get(Meeting, number)
        if m is None:
            raise KeyError("There is no such meeting.")
        m.ended_at = m.ended_at or datetime.now(timezone.utc)
        words = [w for w in _all(db, m) if w.how in ("said", "heard", "interrupted")]
        talk = {"matter": m.topic, "said": _said(m, words), "begun": _begun(db, words)}
        rule, needed = MINUTES.format(me=identity.overseer(db)["name"], person=person(db)), not m.minutes and any(w.who == "person" for w in words)
        db.commit()
    got: dict[str, Any] = {}
    if needed:
        try:
            got = json.loads((await ask("decision", [{"role": "system", "content": rule}, {"role": "user", "content": json.dumps(talk, ensure_ascii=False)}], _MINUTES)).get("content") or "{}")
        except Exception as exc:  # noqa: BLE001 - what was said is kept word for word
            logger.warning("the minutes could not be written: %s: %s", type(exc).__name__, str(exc)[:200])
    with session() as db:
        m = db.get(Meeting, number)
        if got:
            m.title, m.minutes = str(got.get("title") or "")[:200], {k: got.get(k) for k in ("summary", "agreed", "open", "differing") if k != "differing" or got.get(k)}
        out = shown(db, m)
        db.commit()
        return out


async def among(by: str, topic: str, with_: list[str], points: list[str], ask: Ask, session: Any = None) -> dict[str, Any]:
    """Agents meet without the person, called by one of them. It is held in one go, kept word for word with its minutes like every meeting, and what came of it goes back to who called it."""
    from agentoodle.db import PlatformSession
    from agentoodle.services.execution_events import add_execution_event

    session = session or PlatformSession
    with session() as db:
        (caller, _), me = core.caller(db, by), identity.overseer(db)
        keys = _numbers(db, [*([caller.name] if caller else []), *with_])
        if len(keys) < (1 if caller is None else 2):
            raise ValueError("A meeting needs somebody else. Name agents, departments or levels.")
        agents = {str(a.id): a for a in db.scalars(select(Agent).where(Agent.id.in_([UUID(k) for k in keys]), Agent.status == "active"))}
        here, name = [p for p in people(db) if p["key"] in agents], person(db)
        seen = {"now": lead._now(), "matter": topic, "points": points or "none were named", "called_by": called(caller.name) if caller else me["name"], **({"departments": its} if (its := structure.at_hand(db)) else {}),
                "here": [{"name": p["name"], "role": p["role"], **({"place": p["place"]} if p["place"] else {}), "for": p["description"], "manner": identity.words(p), "record": _record(db, agents[p["key"]])} for p in here], "earlier_meetings": held(db, 3) or "none"}
        rule = AMONG.format(person=name, by=seen["called_by"], me=me["name"], language=languages.of(identity.settings(db)["language"])["says"])
        began = datetime.now(timezone.utc)
        db.commit()
    got = json.loads((await ask("decision", [{"role": "system", "content": rule}, {"role": "user", "content": json.dumps(seen, ensure_ascii=False, default=str)}], _AMONG)).get("content") or "{}")
    said_ = [w for w in got.get("said") or [] if str(w.get("text") or "").strip()]
    if not said_:
        raise RuntimeError("The meeting came to nothing: the model gave no answer. Call it again later.")
    with session() as db:
        m = Meeting(topic=topic.strip(), title=topic.strip()[:200], people=[p["key"] for p in here], page="", agenda=points or None, created_at=began, ended_at=datetime.now(timezone.utc),
                    minutes={k: got.get(k) for k in ("summary", "agreed", "open", "differing") if k != "differing" or got.get(k)} | {"called_by": seen["called_by"], **({"for_the_person": got["for_the_person"]} if got.get("for_the_person") else {})})
        db.add(m)
        db.flush()
        for w in said_:
            who = next((p for p in here if _same(p["name"], w.get("who"))), None)
            _add(db, m, who=who["key"] if who else "overseer", name=who["name"] if who else me["name"], text=w["text"].strip(), how="said")
        if tell := " ".join(x for x in (str(got.get("worth_telling") or "").strip(), f"For you to decide: {'; '.join(got['for_the_person'])}" if got.get("for_the_person") else "") if x):
            title = f"{seen['called_by']} met with {', '.join(p['name'] for p in here if p['name'] != seen['called_by'])}"
            add_execution_event(db, "notify", f"{title}: {tell}", level="warning", details={"title": title, "message": tell, "source": "calendar", "open": "#/calendar", "urgency": "high" if got.get("for_the_person") else "normal"})
        out = {"meeting": str(m.id), "said": [{"who": w["who"], "text": w["text"]} for w in said_], **(m.minutes or {})}
        db.commit()
        return out
