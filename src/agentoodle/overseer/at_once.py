"""What the Overseer does itself, on the spot, while it talks: who is there, who sits in the meeting, which page is shown. Told to remove two agents, it gave the work to a job whose tool could not do it; told to send them out of the
meeting, it said "they are gone" and had no way to (owner, 2027-01-01: "the Overseer is the controller of our platform"). So the deed comes before the word: it is carried out as soon as it is decided, and when it fails the words are found anew.
Everything here can be undone in a moment; what cannot, and what touches safety, access and keys, goes its own way (itself.py)."""
from __future__ import annotations

from typing import Any, Callable
from uuid import UUID

from sqlalchemy.orm import Session

from agentoodle.core import agents
from agentoodle.services import agents as staff
from agentoodle.voice.models import Meeting, PlannedMeeting

ALWAYS = ("open_page", "meet_now", "plan_meeting", "move_meeting", "cancel_meeting", "remove_agent", "bring_back_agent")
MEETING = ("call_in", "send_out")
ABOUT_NOBODY = ("open_page", "meet_now", "plan_meeting")          # names nobody in `which`, so nobody else can be meant
_WORDS = ("\"at_once\": what {person} wants of the platform itself that you do with your own hands, now; else empty. It is carried out the moment you write it, before your words are heard: so your words say it is done, and name whom or what and when, so that a mistake is heard. Only what they clearly asked for. Each: "
          "{{\"what\": one of these, \"which\": the exact name or number it is about, \"could_also_be\": everybody else at hand whom these words may mean just as well, going by what was said before and by how a name sounds (names are often misheard, and a garbled one is not sure); empty only when it can be nobody else, and title, with, when, minutes, agenda, repeats, only: filled where a line below names them, else empty}}. That one, "
          "both, it mean whom you two just spoke of; spoke you of nobody, it can be any of them. Where could_also_be names somebody it is not carried out, and you ask who is meant.\n"
          "- open_page: shows them a page, `which`: {pages}.\n"
          "{now}"
          "- plan_meeting: puts one in the calendar. `title`; `with`: names of agents; all agents, every agent, or nobody named is [\"everybody\"] and never a list of their names, because others may come; `when` (their local time as YYYY-MM-DDTHH:MM, worked out from now), `minutes`, `agenda`, `repeats` (a cron expression, only when it is to be held again and again). They are told 15 minutes before by themselves. Set it up as a good assistant does: title and "
          "agenda (two to five short points) you work out from what was said and from what these agents do; who is not named is everybody; without a length 30 minutes. Only when the day or the hour is not said you ask for it, and write nothing.\n"
          "- move_meeting, cancel_meeting: one of the calendar, its number in `which`; move with `when`, and `minutes`, `with`, `title`, `agenda` where they change; `only`: of one that repeats, the local time of the one that is meant, when it is not all of them.\n"
          "- remove_agent: the agent is taken out of the platform (delete, we do not need it any more); bring_back_agent undoes that.{more}\n"
          "Nothing of this is \"{work}\" as well. What you wrote neither here nor there has not happened, and you never say that it has.\n")
NOW = ("- meet_now: a meeting, a standup, a talk with agents begins at once in its own window; you do not hold it here in words. `with` and `agenda` as below, `title`. Is it one of the calendar, its number in `which`.\n")
IN_MEETING = ("\n- send_out: somebody here leaves this meeting and stays an agent (kick out, let go, we do not need them here); call_in: one of other_agents_not_here sits down. Who only is to leave is never removed from the platform. This meeting is on already; none is begun from here")
FAILED = ("just_tried is what you have just done with your own hands: ok true has happened, ok false has not, and error says why. What you can put right from what was said (a detail left out, a wrong number), write in at_once again, whole, and only that; it is carried out at once. What you cannot, leave out of at_once and say truly that "
          "it is not done and why, or ask for what is missing. mind is something they have to know. Never say of anything that failed that it is done.")
WORDS = "Nothing more is carried out now. Only say truly what has happened (ok true) and what has not, and ask for what is missing."
_FIELDS = {"title": {"type": "string"}, "with": {"type": "array", "items": {"type": "string"}}, "when": {"type": "string"}, "minutes": {"type": "integer"}, "agenda": {"type": "array", "items": {"type": "string"}}, "repeats": {"type": "string"}, "only": {"type": "string"}}


def words(person: str, work: str, in_meeting: bool = False) -> str:
    from agentoodle.itself import PAGES

    return _WORDS.format(person=person, work=work, now="" if in_meeting else NOW, pages=", ".join(f"{k} ({v})" for k, v in PAGES.items()), more=IN_MEETING if in_meeting else "")


def schema(in_meeting: bool = False) -> dict[str, Any]:
    return {"type": "array", "items": {"type": "object", "required": ["what", "which", "could_also_be", *_FIELDS],
                                       "properties": {"what": {"type": "string", "enum": [*(a for a in ALWAYS if not in_meeting or a != "meet_now"), *(MEETING if in_meeting else ())]}, "which": {"type": "string"}, "could_also_be": {"type": "array", "items": {"type": "string"}}, **_FIELDS}}}


def _keys(db: Session, names: list[str] | None) -> list[str] | None:
    """Agents by name. None: nobody was named; empty: everybody."""
    from agentoodle.overseer import meeting as table

    if not names or any(str(n).strip().lower() in ("everybody", "all", "everyone", "all agents") for n in names):
        return [] if names else None
    there, out = table.people(db), []
    for n in names:
        one = next((p for p in there if table._same(p["name"], n)), None)
        if one is None:
            raise ValueError(f"There is no agent {n}. There are: {', '.join(p['name'] for p in there) or 'none'}.")
        out.append(one["key"])
    return out


def _meet(db: Session, w: dict[str, Any]) -> dict[str, Any]:
    from agentoodle.overseer import calendar
    from agentoodle.overseer import meeting as table

    what, number = w["what"], str(w.get("which") or "")
    p = None
    if what != "plan_meeting" and number:
        there = [m for m in calendar.ahead(db, 400) if number in (m["number"], m["title"])]                # by its number, or by its title where only one has it
        p = db.get(PlannedMeeting, UUID(there[0]["number"])) if len({m["number"] for m in there}) == 1 else None
    if what in ("move_meeting", "cancel_meeting") and p is None:
        return {"error": f"There is no meeting {number} in the calendar. There are: {'; '.join(f'{m_} {t}' for m_, t in ((m['number'], m['title'] + ', ' + m['begins']) for m in calendar.ahead(db))) or 'none'}."}
    agenda, people = w.get("agenda") or None, _keys(db, w.get("with"))
    if what == "meet_now":
        m = calendar.begin(db, p) if p is not None else table.begin(db, w.get("title") or "", people or [x["key"] for x in table.people(db)], "", agenda)
        db.commit()
        return {"meeting": str(m.id)}
    if what == "cancel_meeting":
        calendar.cancel(db, p, w.get("only") or None)
        db.commit()
        return {}
    if what == "plan_meeting":
        if not w.get("when"):
            return {"error": "No day and hour were said. Ask for them."}
        p = calendar.plan(db, w.get("title") or "Meeting", w["when"], w.get("minutes") or 30, agenda, people, w.get("repeats") or "")
    else:
        p = calendar.change(db, p, w.get("only") or None, **{k: v for k, v in {"starts_at": w.get("when"), "minutes": w.get("minutes"), "title": w.get("title"), "agenda": agenda, "people": people}.items() if v not in (None, "")})
    db.commit()
    beside = calendar._beside(db, p)
    return {"meeting": str(p.id), **({"mind": f"At the same time there is {', '.join(b['title'] for b in beside)}."} if beside else {})}


def _do(db: Session, what: str, which: str, meeting: UUID | None) -> dict[str, Any]:
    from agentoodle.overseer import meeting as table

    m = db.get(Meeting, meeting) if meeting else None
    if what in MEETING and m is not None:
        them = table.people(db, m.people)
        one = next((p for p in them if table._same(p["name"], which)), None)
        if one is None or what == "send_out" and one["key"] not in (m.people or []):
            return {"error": f"{which} is not here. There are: {', '.join(p['name'] for p in them if what == 'call_in' or p['key'] in (m.people or [])) or 'nobody'}."}
        if what == "send_out":
            table.leave(m, [one["key"]])
        else:
            table.sit_down(m, [one["key"]])
        db.commit()
        return {}
    gone = what == "bring_back_agent"
    agent = agents.find(db, which, gone=gone)
    if agent is None:
        there = agents.away(db) if gone else agents.kept(db)
        return {"error": f"There is no agent {which}. There are: {', '.join(table.called(a.name) for a in there) or 'none'}."}
    return (staff.bring_back if gone else staff.remove)(db, agent)


async def carry_out(wanted: Any, session: Callable[[], Session], meeting: UUID | None = None) -> list[dict[str, Any]]:
    """Each with what came of it; `ok` false where it did not work."""
    from agentoodle import itself

    out = []
    for w in wanted if isinstance(wanted, list) else []:
        what, which = str(w.get("what") or ""), " ".join(str(w.get("which") or "").split())
        if what not in ABOUT_NOBODY and (others := [str(o) for o in w.get("could_also_be") or [] if str(o).strip() and str(o).strip().lower() != which.lower()]):
            out.append({"what": what, "which": which, "ok": False, "error": f"Not done, because it is not clear who is meant: it could also be {', '.join(others)}. Ask them."})
            continue
        try:
            if what == "open_page":
                page = which.lower()
                got = await itself.show(page) if page in itself.PAGES else {"ok": False, "error": f"There is no page {which}."}
                got = {} if got.get("ok") else {"error": got.get("error") or "It could not be opened."}
            else:
                with session() as db:
                    got = _meet(db, w) if what.endswith(("_meeting", "meet_now")) else _do(db, what, which, meeting)
                if what == "meet_now" and "error" not in got:
                    await itself.show("agents")
        except Exception as exc:  # noqa: BLE001 - what went wrong is said, whatever it was
            got = {"error": str(getattr(exc, "detail", "") or exc)}
        out.append({"what": what, "which": which, "ok": "error" not in got, **got, **({"error": f"NOT done: {got['error']}"} if "error" in got else {})})
    return out


async def by_hand(got: dict[str, Any], think: Callable[[dict[str, Any]], Any], session: Callable[[], Session], meeting: UUID | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Carries out what was wanted, lets it put right what did not work, and gives back the thought whose words fit what has really happened, with everything that was done."""
    did: list[dict[str, Any]] = []
    tried: list[Any] = []
    while new := [w for w in got.get("at_once") or [] if w not in tried]:
        tried += new
        now = await carry_out(new, session, meeting)
        did += now
        if all(d["ok"] and not d.get("mind") for d in now):
            return got, did
        failed = not all(d["ok"] for d in now)
        got = await think({"just_tried": did, "note": FAILED if failed else WORDS})
        if not failed:
            return got, did
    if did and got.get("at_once"):                          # it wants the same again that did not work
        got = await think({"just_tried": did, "note": WORDS})
    return got, did
