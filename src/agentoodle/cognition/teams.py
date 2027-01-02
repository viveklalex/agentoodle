"""The same kind of work keeps coming: would an agent of its own, or a department, do it better (docs/ORGANIZATION_REQUIREMENTS.md, 5)? Once a day the main model looks at what the person asked for and who did it how well, and may
propose one thing. Nothing is made before the person says yes; what they turned down it sees and leaves alone. The proposals stand with all others on the pages, where they can be seen and answered."""
from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.cognition import memory as mem
from agentoodle.cognition.models import Suggestion, utcnow
from agentoodle.models import Agent, Task

KIND = "team.offer"
LOOK = ("You lead a platform on which agents work for one person. You get what the person asked for in the last 30 days, each with its day and who did it; the agents they keep, each with its place and how often its work was right; the departments; "
        "and what was proposed to them before with their answer. Is there work that comes back again and again, and would be done better by an agent kept for it, or by a department with a manager and its people, which is not there yet? "
        "Most days there is none. Tries and tests of the platform itself are no such work, nor are small questions that are answered at once. An agent that is there already and suits is given the work, not doubled: then there is nothing to propose. "
        "What they turned down is not proposed again in other words. JSON in the language of the person: \"offer\": true or false. \"title\": a short question to them, as \"Shall I make an agent for your weekly invoices?\". "
        "\"why\": two or three sentences: which work, how often it came, what gets better. \"make\": what exactly is made once they say yes: names, what each is responsible for, who reports to whom.")
SCHEMA = {"type": "object", "required": ["offer", "title", "why", "make"], "properties": {"offer": {"type": "boolean"}, "title": {"type": "string"}, "why": {"type": "string"}, "make": {"type": "string"}}}


def _seen(db: Session) -> dict[str, Any]:
    from agentoodle.core import structure
    from agentoodle.core.agents import kept
    from agentoodle.overseer import trust
    from agentoodle.whereabouts import here

    names = {str(i): n for i, n in db.execute(select(Agent.id, Agent.name))}
    asked = [{"asked": t.prompt, "on": here(t.created_at), "done_by": [names[str(a)] for a in t.agent_ids or [] if str(a) in names]}
             for t in db.scalars(select(Task).where(Task.created_at > utcnow() - timedelta(days=30), Task.trigger_json["by"].as_string() == "user").order_by(Task.created_at))]
    record, see = trust.records(db), structure._Picture(db)
    return {"asked": asked, "agents": [{"name": a.name, "for": a.description or a.role, "place": structure.words(see.place(a.id), see.department(a.id)), "work": trust.words(record.get(str(a.id)))} for a in kept(db)],
            "departments": structure.at_hand(db), "proposed_before": [{"title": s.title, "answer": s.status} for s in db.scalars(select(Suggestion).where(Suggestion.kind == KIND).order_by(Suggestion.created_at))]}


async def step(db: Session, chat: Any) -> dict[str, Any]:
    """`chat(role, messages, schema)` is the kernel's budgeted model call."""
    from agentoodle.cognition import proactive

    seen = _seen(db)
    if not seen["asked"]:
        return {"note": "nobody asked for anything"}
    if db.scalar(select(Suggestion.id).where(Suggestion.kind == KIND, Suggestion.status == "open").limit(1)):
        return {"note": "one waits for its answer"}
    db.commit()                                            # the model takes its time: nothing is held meanwhile
    said = json.loads((await chat("decision", [{"role": "system", "content": LOOK}, {"role": "user", "content": json.dumps(seen, ensure_ascii=False)}], SCHEMA)).get("content") or "{}")
    if not said.get("offer") or not str(said.get("title") or "").strip() or not str(said.get("make") or "").strip():
        return {"note": "nothing to propose"}
    proactive.offer(db, proactive.Candidate(KIND, said["title"].strip(), f"{said.get('why') or ''}\n\n{said['make'].strip()}".strip(), 0.9, f"team:{mem.content_hash(said['title'].lower())[:40]}"))
    return {"proposed": said["title"]}


def make(s: Suggestion) -> str:
    """They said yes: the Overseer makes it, as if they had asked for it in these words, with everything that is looked at then."""
    from agentoodle.overseer import hands

    hands.start(f"Yes, make what you proposed to me: {s.title}\n{s.body}\nUse an agent that is there already where one suits.", "discoveries")
    return "Good, I am making it now and tell you when it is there."
