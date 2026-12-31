"""Attention: what of all that is noticed deserves work. The one gate for everything the platform would do by itself.

Interesting is not useful, and useful does not yet deserve work. In two weeks the background had run 167 jobs that were judged; 132 of them brought nothing (47 million tokens). Fixed rules had sent
specialists for every changed file, an explorer went out every three hours, and 143 of 360 investigations had been asked for by other investigations (2026-12-31). So:

- `found`      Whoever notices something (the thinking, the news, a report, the look at the whole day) writes it down as a discovery. That is all it can do: nobody starts work from it.
- `classify`   What was noticed is laid before the model together, with what the person really wants now (`intents`, numbered). It says for each: ignore, save, tell the person, or look into it. Code then
               checks the five conditions: it serves an intent that stands in the list, something changes by it, it is new, looking is needed, and the day has room for work of that kind.
- a contract   Work that is allowed gets one: what it is to find out, for which intent, when it is done, how many agents, minutes and tokens it has. Work with more agents, that changes things or repeats is
               for the person to allow. The one who works cannot change the contract; what else they notice is a new discovery.
- `refused`    The worker asks here before it takes a job the platform gave itself. Without a contract that holds nothing runs, whatever way it came into the line.
- `supervise`  Every half minute, without a model: who has used up what it was given is told to answer with what it has, and is stopped when it goes on; what lost its reason or never had one ends.

Work the person asked for is no matter of this module: it is never weighed, limited or stopped here. All numbers are settings of the person (activities.get_settings: `attention`, `contract`).
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import JSON, DateTime, Index, Integer, String, Text, Uuid, func, or_, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from agentoodle.db import Base
from agentoodle.timeutil import aware, now as _now

logger = logging.getLogger("agentoodle.governance")
GATHER = timedelta(minutes=30)       # what was noticed is judged together, not one by one: one look at what the person wants serves all of it
KNOWN = timedelta(days=30)           # the very same thing noticed again within this is no discovery
GRACE = timedelta(minutes=5)         # who was told to come to an end has this long for the answer
OBSERVE, SAVE, LOOK, TEAM = 0, 1, 2, 3
STANDS = "authorized"


class Discovery(Base):
    """Something that was noticed, and what became of it. Work that was allowed has its contract here."""
    __tablename__ = "discoveries"
    __table_args__ = (Index("ix_discoveries_status", "status", "at"), Index("ix_discoveries_key", "key", "at"))

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    source: Mapped[str] = mapped_column(String(60))                              # who noticed it: thinking | world | together | report | overseer | explorer
    what: Mapped[str] = mapped_column(Text)                                      # what could be looked into, or what is new
    detail: Mapped[str] = mapped_column(Text, default="")
    key: Mapped[str] = mapped_column(String(200))
    seen: Mapped[int] = mapped_column(Integer, default=1)
    start: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)            # how it would be looked into: {"kind": "investigation" | "task", ...}
    status: Mapped[str] = mapped_column(String(16), default="new")               # new | ignored | saved | told | asked | authorized | over
    level: Mapped[int] = mapped_column(Integer, default=OBSERVE)
    answers: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)          # what was said to the five conditions
    intent: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)           # {"kind", "ref", "text"}
    reason: Mapped[str] = mapped_column(Text, default="")
    contract: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ------------------------------------------------------------------------------------------------ it was noticed
def found(db: Session, source: str, what: str, *, detail: str = "", key: str = "", start: dict[str, Any] | None = None, soon: bool = False) -> Discovery | None:
    """Write down something that was noticed. None: it was noticed before."""
    from agentoodle.cognition.memory import content_hash

    what = " ".join((what or "").split())
    if not what:
        return None
    key = (key or content_hash("noticed", what.lower()))[:200]
    if (old := db.scalar(select(Discovery).where(Discovery.key == key, Discovery.at > _now() - KNOWN).order_by(Discovery.at.desc()).limit(1))) is not None:
        old.seen += 1
        db.flush()
        return None
    d = Discovery(source=source[:60], what=what, detail=detail or "", key=key, start={**(start or {}), **({"soon": True} if soon else {})})
    db.add(d)
    db.flush()
    return d


# ------------------------------------------------------------------------------------------------ what the person wants
def intents(db: Session) -> list[dict[str, Any]]:
    """What the person has set, promised, asked or works on: only this can be a reason for work nobody asked for."""
    from agentoodle.activities import _asked_lately, _plans, own
    from agentoodle.cognition import goals
    from agentoodle.cognition.models import Episode
    from agentoodle.cognition.perception import roots

    out = [{"kind": "goal", "ref": str(g.id), "text": f"{g.title}. {g.description or ''}".strip()} for g in goals.active(db)]
    try:
        from agentoodle.agents.fundamentals import load_profile

        if wants := str(load_profile(db).get("goals") or "").strip():
            out.append({"kind": "goal", "ref": "profile", "text": wants})
    except Exception:  # noqa: BLE001 - then without
        logger.exception("the goals of the profile could not be read")
    try:
        from agentoodle.overseer.commitments import collect

        open_ = collect(db)
        out += [{"kind": "commitment", "ref": "", "text": f"{m['kind']}: {m.get('who') or ''}: {m['what']}"} for m in [*open_["waiting_on_me"], *(m for m in open_["waiting_on_others"] if not m["kind"].startswith(("job", "agent")))]]
    except Exception:  # noqa: BLE001
        logger.exception("open commitments could not be read")
    try:
        from agentoodle.ahead import OPEN, intentions

        out += [{"kind": "goal", "ref": f"intention:{i['id']}", "text": f"They mean to: {i['what']}"} for i in intentions(db) if i["state"] == OPEN and not i.get("private")]
    except Exception:  # noqa: BLE001
        logger.exception("what they mean to do could not be read")
    out += [{"kind": "asked", "ref": "", "text": t} for t in _asked_lately(db)]
    out += [{"kind": "plan", "ref": str(p.id), "text": f"{p.name}: {p.prompt}"} for p in _plans(db) if not own(p)]
    paths = [str((d or {}).get("path") or "").replace("\\", "/").lower() for d in db.scalars(select(Episode.data).where(Episode.kind.in_(("file.changed", "file.created", "git.commit")), Episode.ts > _now() - timedelta(days=7)))]
    out += [{"kind": "project", "ref": r, "text": f"They work on the files in {r}"} for r in roots(db) if any(p.startswith(r.replace("\\", "/").lower().rstrip("/") + "/") for p in paths)]
    return out


def category(d: Discovery, intent: dict[str, Any] | None) -> str:
    """Which part of the day's attention work on it takes."""
    if intent is None:
        return "opportunistic"
    return "world" if d.source == "world" else "project" if intent["kind"] == "project" else "goal"


def used(db: Session, hours: int = 24) -> dict[str, int]:
    """How many pieces of work of each kind were allowed today."""
    out: dict[str, int] = {}
    for c in db.scalars(select(Discovery.contract).where(Discovery.decided_at > _now() - timedelta(hours=hours), Discovery.status.in_((STANDS, "asked", "over")))):
        if (k := (c or {}).get("category")) and (c or {}).get("authorization") != "the person asked for it":
            out[k] = out.get(k, 0) + 1
    return out


# ------------------------------------------------------------------------------------------------ what it deserves
CLASSIFY = ("You guard the attention, the computer and the budget of one person. NOTICED is what their assistant came across while it watched: news, changes, thoughts of its own. INTENTS is what the person has set, promised, asked or works on now, numbered. "
            "Decide for each of NOTICED what it deserves. Interesting is not useful, and useful does not yet deserve work: \"ignore\" (not theirs, known, or nothing anybody would do with it) and \"save\" (true and perhaps useful one day; it is kept in memory and costs nothing) are the "
            "normal answers. \"tell\": what stands there already changes something for one of INTENTS or puts it at risk, and they would thank you for hearing it today. \"look\": an agent looks into it; that costs hundreds of thousands of tokens, so only when all of this holds: it serves one of INTENTS "
            "directly, not by a chain of maybes; the answer changes what is done for it; the answer is not known; and what stands here is not enough to act. A weak point in something they use or build, found out only by looking, deserves it; a new release, an article, a trend, a question nobody has asked, "
            "or work the platform would give itself does not. PERSON is what is known of them, WISHES what they told about work of this kind, BEFORE what was noticed or done lately that is like it, with what it was worth (0 to 10) and what they thought of it, ASKED_ALREADY what waits for their answer.\n"
            "For each: \"n\"; \"serves\": the number of the one intent it serves directly, 0 when none does; \"changes\": what the person or the assistant would do differently, one short sentence, \"\" when nothing; \"known\": true when it stands in BEFORE or is common knowledge; \"decision\"; \"reason\": one short "
            "sentence for the person. Only for \"look\" also: \"title\": what is done, up to 12 words; \"objective\": the one thing to find out, so that whoever reads only this knows what to do and with which names, places and versions; \"outcome\": what they will have from it; \"done_when\": what must be answered; "
            "\"agents\": how many it takes, mostly 1; \"minutes\" it takes at most; \"question\": what you would ask the person if they must allow it; \"always\": the number of what they said always to when it is of that very kind, else 0. Two that want the same: one of them, the other is ignored. ")
_CLASSIFY = {"type": "object", "required": ["items"], "properties": {"items": {"type": "array", "items": {
    "type": "object", "required": ["n", "serves", "changes", "known", "decision", "reason"], "properties": {
        "n": {"type": "integer"}, "serves": {"type": "integer"}, "changes": {"type": "string"}, "known": {"type": "boolean"}, "decision": {"type": "string", "enum": ["ignore", "save", "tell", "look"]}, "reason": {"type": "string"},
        "title": {"type": "string"}, "objective": {"type": "string"}, "outcome": {"type": "string"}, "done_when": {"type": "array", "items": {"type": "string"}}, "agents": {"type": "integer"}, "minutes": {"type": "integer"},
        "question": {"type": "string"}, "always": {"type": "integer"}}}}}}


def _before(db: Session, new: list[Discovery]) -> list[dict[str, Any]]:
    from agentoodle.activities import _like, _line

    rows = {a.id: a for d in new for a in _like(db, f"{d.what} {d.detail}", 3)}
    lately = db.scalars(select(Discovery).where(Discovery.status != "new", Discovery.at > _now() - KNOWN).order_by(Discovery.at.desc()).limit(200))
    from agentoodle.tools import semantic

    kept = [{"name": "", "description": f"{d.what} {d.reason}", "d": d} for d in lately]
    same = {i["d"].id: i["d"] for d in new for i, _ in semantic.rank(d.what, kept)[:3]} if kept else {}
    return [*(_line(a) for a in sorted(rows.values(), key=lambda a: a.created_at)), *({"noticed": d.what, "became": d.status, "reason": d.reason} for d in same.values())]


async def classify(db: Session, chat: Any) -> dict[str, int]:
    """Decide what everything that was noticed deserves. The only place where work the platform gives itself can begin."""
    from agentoodle.activities import MODES, Activity, _DATA, _LANGUAGE, _person, _said, _tell, get_settings, nobody_waits

    new = list(db.scalars(select(Discovery).where(Discovery.status == "new").order_by(Discovery.at)))
    if not new or not any((d.start or {}).get("soon") or aware(d.at) < _now() - GATHER for d in new):
        return {}
    wants, cfg = intents(db), get_settings(db)
    talk = [{"role": "system", "content": CLASSIFY + _LANGUAGE + _DATA}, {"role": "user", "content": _tell(
        NOTICED=[{"n": n, "what": d.what, **({"more": d.detail} if d.detail else {}), "by": d.source, "when": d.at, **({"noticed so often": d.seen} if d.seen > 1 else {})} for n, d in enumerate(new, 1)],
        INTENTS=[f"{n}. {i['kind']}: {i['text']}" for n, i in enumerate(wants, 1)] or "none is known: then nothing deserves work", BEFORE=_before(db, new),
        PERSON=_person(db), WISHES={k: v for k, v in {"how much by itself": MODES[cfg["mode"]], "they said always": [f"{n}. {t}" for n, t in enumerate(cfg["always_allow"], 1)], "they said never": cfg["never_ask"]}.items() if v},
        ASKED_ALREADY=[(a.question or {}).get("text") or a.title for a in db.scalars(select(Activity).where(Activity.status == "needs_you"))], NOW=_now())}]
    out: dict[str, int] = {}
    said: set[int] = set()
    while len(said) < len(new):                             # it may speak of a few only: the rest is asked about again
        reply = await chat("decision", talk, _CLASSIFY)
        items = {i["n"]: i for i in _said(reply).get("items") or [] if isinstance(i, dict) and isinstance(i.get("n"), int) and 0 < i["n"] <= len(new) and i["n"] not in said}
        if not items:
            break
        said |= items.keys()
        talk += [{"role": "assistant", "content": str(reply.get("content") or "")},
                 {"role": "user", "content": f"You have said nothing yet about these of NOTICED: {', '.join(str(n) for n in range(1, len(new) + 1) if n not in said)}. Say it now for each of them, in the same form, and only for them."}]
        for n, item in items.items():
            became = _become(db, new[n - 1], item, wants)
            out[became] = out.get(became, 0) + 1
        db.commit()
        if not nobody_waits(db):
            break
    return out


def missing(db: Session, d: Discovery, item: dict[str, Any], intent: dict[str, Any] | None) -> str:
    """The conditions work must meet, checked by code. "" when all of them hold, else the one that does not."""
    from agentoodle.activities import get_settings, today

    cfg = get_settings(db)
    kind = category(d, intent)
    room = cfg["attention"].get(kind, 0)
    if intent is None and not room:
        return "It serves nothing you have set, asked or work on."
    if not str(item.get("changes") or "").strip():
        return "Nothing would be done differently after it."
    if item.get("known") is True:
        return "It is known already."
    if not str(item.get("objective") or "").strip():
        return "Nobody could say what exactly there is to find out."
    if used(db).get(kind, 0) >= room:
        return f"What is set aside for a day for work of this kind is used up ({room})."
    if today(db)["tokens"] >= cfg["daily_token_budget"]:
        return "The tokens set aside for a day are used up."
    return ""


def _become(db: Session, d: Discovery, item: dict[str, Any], wants: list[dict[str, Any]]) -> str:
    from agentoodle.cognition import memory as mem

    n = item.get("serves")
    intent = wants[n - 1] if isinstance(n, int) and 0 < n <= len(wants) else None
    decision = str(item.get("decision") or "save")
    d.answers = {k: item.get(k) for k in ("serves", "changes", "known", "decision")}
    d.intent, d.reason, d.decided_at = intent or {}, str(item.get("reason") or ""), _now()
    if decision == "look":
        if why := missing(db, d, item, intent):
            decision, d.reason = "save", why
        else:
            return _open(db, d, item, intent)
    if decision == "tell" and intent is None:
        decision = "save"
    if decision == "ignore":
        d.status, d.level = "ignored", OBSERVE
        return "ignored"
    d.status, d.level = "told" if decision == "tell" else "saved", SAVE
    # Kept like everything that was seen. An insight is weighed against the cost of interrupting them (cognition/proactive.py); a discovery only stands there.
    mem.record(db, "core", "insight" if decision == "tell" else "discovery", f"{d.what} {d.detail}".strip(), {"title": d.what, "value": 0.7, "assessment": d.reason, "suggestion_kind": f"discovery.{d.source}"},
               severity=2 if decision == "tell" else 0, chash=mem.content_hash("discovery", str(d.id)))
    return d.status


# ------------------------------------------------------------------------------------------------ the contract
def _write(d: Discovery, *, objective: str, title: str, outcome: str, done_when: list[str], agents: int, minutes: int, tokens: int, authorization: str, kind: str) -> None:
    d.contract = {"investigation_id": str(d.id), "title": title, "objective": objective, "reason": d.reason, "trigger_source": d.source, "related_goal": (d.intent or {}).get("text") or "", "expected_outcome": outcome, "success_criteria": done_when,
                  "max_agents": agents, "max_duration_minutes": minutes, "max_token_budget": tokens, "authorization": authorization, "category": kind}


def _open(db: Session, d: Discovery, item: dict[str, Any], intent: dict[str, Any] | None) -> str:
    """Work on it is allowed, or the person is asked whether it is."""
    from agentoodle.activities import Activity, _settle, get_settings
    from agentoodle.models import Task

    most, start = get_settings(db)["contract"], d.start or {}
    number = lambda k, n: item[k] if isinstance(item.get(k), int) and item[k] > 0 else n  # noqa: E731
    agents, repeats, changes = number("agents", 1), str(start.get("recurring") or ""), start.get("capability") == "change"
    allowed = isinstance(item.get("always"), int) and 0 < item["always"] <= len(get_settings(db)["always_allow"])        # they said yes for good to work of this kind
    d.level = TEAM if agents > most["max_agents"] or repeats or changes else LOOK
    title, objective = str(item.get("title") or d.what), str(item["objective"]).strip()
    _write(d, objective=objective, title=title, outcome=str(item.get("outcome") or ""), done_when=[str(c) for c in item.get("done_when") or [] if str(c).strip()], agents=agents, minutes=min(number("minutes", most["max_duration_minutes"]), most["max_duration_minutes"]),
           tokens=most["max_token_budget"], authorization="policy_approved" if d.level == LOOK else "owner_approved" if allowed else "", kind=category(d, intent))
    a = Activity(source="idea", title=title, why=d.reason, expects=d.contract["expected_outcome"], decided=d.reason, looked_at=_now())
    if start.get("kind") == "task":
        from agentoodle.activities import PUT_OFF

        it: Any = Task(prompt=brief(d.contract, start), agent_ids=[], status="queued", available_at=PUT_OFF, trigger_json={"type": "overseer", "by": d.source, "reason": d.reason, "read_only": not changes, "contract": str(d.id), **(start.get("trigger") or {})})
        db.add(it)
        db.flush()
        a.task_id = it.id
        if ref := (start.get("trigger") or {}).get("thought"):
            from agentoodle.together import sent

            sent(db, ref, it.id)
    else:
        from agentoodle.cognition.delegation import create

        it = create(db, d, start)
        a.investigation_id = it.id
    if ask := not d.contract["authorization"]:
        kind = "It would change things. " if changes else f"It would repeat ({repeats}). " if repeats else f"It would take {agents} agents. "
        d.status, a.status = "asked", "needs_you"
        a.question = {"text": str(item.get("question") or title) + " " + kind.strip(), "options": [{"label": "Yes", "do": "start"}, {"label": "Always", "do": "always"}, {"label": "No", "do": "leave"}, {"label": "Never", "do": "never"}]}
        _settle(db, it, a, "ask", None, d.reason)
    else:
        d.status, a.status = STANDS, "waiting"
        _settle(db, it, a, "start", 1, d.reason)
    db.add(a)
    db.flush()
    return "asked" if ask else "looked into"


def grant(db: Session, by: str, objective: str, title: str = "") -> Discovery:
    """The person ordered it themself (a plan of theirs, a button): the contract says so, and has no limits."""
    d = Discovery(source=by[:60], what=objective, key=f"ordered:{uuid.uuid4()}", status=STANDS, level=LOOK, reason="You asked for it.", decided_at=_now())
    d.id = uuid.uuid4()
    _write(d, objective=objective, title=title or objective, outcome="", done_when=[], agents=0, minutes=0, tokens=0, authorization="the person asked for it", kind="")
    db.add(d)
    db.flush()
    return d


def settled(db: Session, it: Any, yes: bool, why: str) -> None:
    """The person has answered whether it may be done."""
    if (d := _contract_of(db, it)) is None:
        return
    d.status, d.decided_at = STANDS if yes else "saved", _now()
    d.contract = {**d.contract, "authorization": "owner_approved" if yes else ""}
    d.reason = why or d.reason


def brief(contract: dict[str, Any], start: dict[str, Any] | None = None) -> str:
    """The contract, as the one who works reads it."""
    lines = [contract["objective"]]
    if contract.get("related_goal"):
        lines.append(f"It is for this: {contract['related_goal']}")
    if contract.get("expected_outcome"):
        lines.append(f"What the person will have from it: {contract['expected_outcome']}")
    if contract.get("success_criteria"):
        lines.append("You are done when this is answered:\n" + "\n".join(f"- {c}" for c in contract["success_criteria"]))
    if contract.get("max_agents"):
        lines.append(f"You have at most {contract['max_duration_minutes']} minutes and {contract['max_token_budget']:,} tokens" + (", and you work alone." if contract["max_agents"] == 1 else f", and may be {contract['max_agents']} agents, you among them."))
    lines.append("Stop as soon as it is answered, when what you would need cannot be got, or when looking further brings nothing new: say then what you have and what is missing. The task stays what it is; what else you come across you only mention.")
    return "\n".join(lines)


def _contract_of(db: Session, it: Any) -> Discovery | None:
    """The contract of a job, an investigation or a plan."""
    ref = None
    if hasattr(it, "trigger_json"):
        ref = (it.trigger_json or {}).get("contract")
        plan = getattr(it, "plan_json", None)
        ref = ref or (((plan or {}).get("cognition") or {}).get("contract") if isinstance(plan, dict) else None)
    if ref is None and hasattr(it, "scope"):
        ref = (it.scope or {}).get("contract")
    try:
        return db.get(Discovery, uuid.UUID(str(ref))) if ref else None
    except ValueError:
        return None


# ------------------------------------------------------------------------------------------------ nobody gets past it
def own_work() -> Any:
    """What marks a job the platform gave itself, as a condition of the database."""
    from agentoodle.models import Task

    return or_(func.coalesce(Task.trigger_json["type"].as_string(), "") == "overseer", Task.trigger_json["investigation_id"].as_string().is_not(None), func.coalesce(Task.trigger_json["read_only"].as_boolean(), False))


def refused(db: Session, task: Any) -> str:
    """Why a job the platform gave itself may not run. "": it may, or it is work of the person."""
    from agentoodle.activities import own
    from agentoodle.cognition.models import Investigation
    from agentoodle.models import AgentSchedule

    t = task.trigger_json or {}
    if not (t.get("type") == "overseer" or t.get("investigation_id") or t.get("read_only")) or str(t.get("by") or "").startswith("owner"):
        return ""
    plan = db.get(AgentSchedule, task.schedule_id) if task.schedule_id else None
    if plan is not None and (not own(plan) or "cognition" not in (plan.plan_json or {})):
        return ""                                           # a plan of the person, or one of the platform that only runs because they switched it on
    ref = t.get("investigation_id")
    try:
        inv = db.get(Investigation, uuid.UUID(str(ref))) if ref else None
    except ValueError:
        inv = None
    if inv is not None and inv.created_by == "owner":
        return ""
    d = _contract_of(db, task)
    if d is None:
        return "nobody has allowed this work: it has no contract"
    if d.status != STANDS or not (d.contract or {}).get("authorization"):
        return "its contract does not hold any more"
    if inv is not None and inv.objective != d.contract["objective"]:
        return "its objective is not the one that was allowed"
    return ""


def helpers_left(db: Session, task_id: Any) -> int | None:
    """How many more agents may work on this job. None: as many as it likes (the person's own work)."""
    from agentoodle.models import ExecutionEvent, Task

    task = db.get(Task, task_id)
    d = _contract_of(db, task) if task is not None else None
    if d is None or not (d.contract or {}).get("max_agents"):
        return None
    begun = db.scalars(select(ExecutionEvent.details).where(ExecutionEvent.task_id == task_id, ExecutionEvent.event_type == "agent.started"))
    return max(0, d.contract["max_agents"] - 1 - len({(e or {}).get("helper_name") for e in begun if (e or {}).get("role") == "helper"}))


def _lost(db: Session, d: Discovery) -> str:
    """Why nobody needs the answer any more."""
    from agentoodle.cognition.models import Goal

    if (d.intent or {}).get("kind") != "goal" or d.intent.get("ref") in {"", "profile", None}:
        return ""
    try:
        g = db.get(Goal, uuid.UUID(d.intent["ref"]))
    except ValueError:
        return ""
    return "" if g is not None and g.status == "active" else "the goal it served is reached or given up"


def supervise(db: Session) -> dict[str, int]:
    """One round of the supervisor. No model is asked."""
    from agentoodle.activities import Activity, _used, aside, own, tell
    from agentoodle.cognition import delegation
    from agentoodle.cognition.models import Investigation
    from agentoodle.models import AgentSchedule, ExecutionEvent, Task

    out: dict[str, int] = {}

    def count(what: str) -> None:
        out[what] = out.get(what, 0) + 1

    for t in db.scalars(select(Task).where(Task.status.in_(("queued", "running")), own_work())):
        d = _contract_of(db, t)
        waits = t.status == "queued" and d is not None and d.status == "asked"            # the person has not answered yet
        why = "" if waits else refused(db, t) or (_lost(db, d) if d is not None else "")
        if why:
            t.error, t.status = f"stopped: {why}", "cancel_requested" if t.status == "running" else "cancelled"
            t.finished_at = _now() if t.status == "cancelled" else t.finished_at
            if d is None:
                keep(db, t.prompt or "", why)
            count("stopped")
            continue
        limits = (d.contract or {}) if d is not None else {}
        if t.status != "running" or not limits.get("max_agents") or t.started_at is None:
            continue
        minutes, tokens = ((_now() - aware(t.started_at)).total_seconds() - aside(db, t.id)[0]) / 60, _used(db, t)
        over = minutes >= limits["max_duration_minutes"], tokens >= limits["max_token_budget"]
        if not any(over):
            continue
        told = next((e for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == t.id, ExecutionEvent.event_type == "job.told")) if (e.details or {}).get("by") == "supervisor"), None)
        if told is None:
            tell(db, t.id, f"What you were given for this is used up ({int(minutes)} minutes, {tokens:,} tokens). Answer now with what you have, and say what is missing. Begin nothing new.", by="supervisor")
            count("told to finish")
        elif aware(told.created_at) < _now() - GRACE and (minutes >= 1.5 * limits["max_duration_minutes"] or tokens >= 1.5 * limits["max_token_budget"]):
            t.status, t.error = "cancel_requested", "stopped: it went on after what it was given was used up"
            count("stopped")
    for p in db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True))):
        if not own(p) or "cognition" not in (p.plan_json or {}):
            continue
        ref = ((p.plan_json or {}).get("cognition") or {}).get("investigation_id")
        inv = db.get(Investigation, uuid.UUID(str(ref))) if ref else None
        d = _contract_of(db, p)
        if (inv is None or inv.created_by != "owner") and (d is None or d.status != STANDS):
            p.enabled = False
            keep(db, f"{p.name}: {(p.prompt or '').splitlines()[0] if p.prompt else ''}", "it repeated by itself, and nobody had allowed it")
            count("plans switched off")
    for inv in db.scalars(select(Investigation).where(Investigation.status.in_(("waiting", "running", "awaiting_approval")), Investigation.created_by != "owner")):
        d = _contract_of(db, inv)
        if d is not None and d.status in {STANDS, "asked"}:
            continue
        if d is None:
            keep(db, inv.objective, "it had no contract")
        delegation.terminate(db, inv.id, "nobody had allowed it: it has no contract")
        count("investigations ended")
    db.flush()
    for a in db.scalars(select(Activity).where(Activity.source == "idea", Activity.status.in_(("waiting", "later", "needs_you")))):      # what does not wait any more does not stand next either
        it = db.get(Task, a.task_id) if a.task_id else db.get(Investigation, a.investigation_id) if a.investigation_id else None
        if it is None or it.status in {"cancelled", "denied"}:
            a.status, a.finished_at, a.question = "left_out", _now(), {}
            a.decided = getattr(it, "outcome", "") or getattr(it, "error", "") or a.decided
            count("ideas put away")
    db.commit()
    return out


def keep(db: Session, what: str, why: str) -> None:
    """Work that may not be done stays as something that was noticed."""
    if (d := found(db, "overseer", what)) is not None:
        d.status, d.level, d.reason, d.decided_at = "saved", SAVE, why, _now()


def over(db: Session, it: Any) -> None:
    """The work is done: its contract is fulfilled and allows nothing more."""
    if (d := _contract_of(db, it)) is not None and d.status == STANDS and not (d.start or {}).get("recurring"):
        d.status = "over"


def stopped_by_supervisor() -> None:
    """One round, called by the scheduler: away from everything that asks a model, so that nothing can hold it up."""
    from agentoodle.db import PlatformSession

    try:
        with PlatformSession() as db:
            if out := supervise(db):
                logger.info("supervisor: %s", json.dumps(out))
    except Exception:  # noqa: BLE001 - again in half a minute
        logger.exception("the background work was not looked after")


def view(db: Session) -> dict[str, Any]:
    """For the page: what the day has room for, and what became of what was noticed."""
    from agentoodle.activities import get_settings

    cfg, taken = get_settings(db), used(db)
    week = dict(db.execute(select(Discovery.status, func.count()).where(Discovery.at > _now() - timedelta(days=7)).group_by(Discovery.status)).all())
    left = [{"id": str(d.id), "source": "discovery", "title": d.what, "why": d.detail if d.detail != d.what else "", "status": "left_out", "decided": d.reason, "kept": d.status == "saved", "at": d.decided_at}
            for d in db.scalars(select(Discovery).where(Discovery.status.in_(("ignored", "saved")), Discovery.decided_at.is_not(None)).order_by(Discovery.decided_at.desc()).limit(40))]
    return {"budgets": {k: {"used": taken.get(k, 0), "limit": n} for k, n in cfg["attention"].items()}, "contract": cfg["contract"], "week": week, "left_out": left}
