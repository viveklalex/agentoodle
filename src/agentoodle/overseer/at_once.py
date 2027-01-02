"""What the Overseer does itself, on the spot, while it talks: who is there, who sits in the meeting, which page is shown. Told to remove two agents, it gave the work to a job whose tool could not do it; told to send them out of the
meeting, it said "they are gone" and had no way to (owner, 2027-01-01: "the Overseer is the controller of our platform"). So the deed comes before the word: it is carried out as soon as it is decided, and when it fails the words are found anew.
Everything here can be undone in a moment; what cannot, and what touches safety, access and keys, goes its own way (itself.py)."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from uuid import UUID

from sqlalchemy.orm import Session

from agentoodle.core import agents, structure
from agentoodle.services import agents as staff
from agentoodle.voice.models import Meeting, PlannedMeeting

ALWAYS = ("open_page", "meet_now", "plan_meeting", "move_meeting", "cancel_meeting", "remind", "cancel_reminder", "stop_job", "be_quiet", "stop_listening", "remove_agent", "bring_back_agent", "arrange", "remove_department", "accept_invitation", "decline_invitation", "write_in_room")
MEETING = ("call_in", "send_out")
ABOUT_NOBODY = ("write_in_room", "open_page", "meet_now", "plan_meeting", "remind", "be_quiet", "stop_listening", "arrange")          # names nobody in `which`, so nobody else can be meant
_WORDS = ("\"at_once\": what {person} wants of the platform itself that you do with your own hands, now; else empty. It is carried out the moment you write it, before your words are heard: so your words say it is done, and name whom or what and when, so that a mistake is heard. Only what they clearly asked for. Each: "
          "{{\"what\": one of these, \"which\": the exact name or number it is about, \"could_also_be\": everybody else at hand whom these words may mean just as well, going by what was said before and by how a name sounds (names are often misheard, and a garbled one is not sure); empty only when it can be nobody else, and title, with, when, minutes, agenda, repeats, only, departments: filled where a line below names them, else empty}}. That one, "
          "both, it mean whom you two just spoke of; spoke you of nobody, it can be any of them. Where could_also_be names somebody it is not carried out, and you ask who is meant.\n"
          "- open_page: shows them a page, `which`: {pages}.\n"
          "{now}"
          "- plan_meeting: puts one in the calendar. `title`; `with`: names of agents, of departments, of levels or positions (managers, HR managers); all agents, every agent, or nobody named is [\"everybody\"] and never a list of their names, because others may come; `when` (their local time as YYYY-MM-DDTHH:MM, worked out from now; an hour said without morning or night is the one at which one is awake for it: a meeting at three is 15:00), `minutes`, `agenda`, `repeats` (a cron expression, only when it is to be held again and again). They are told 15 minutes before by themselves. Set it up as a good assistant does: title and "
          "agenda (two to five short points) you work out from what was said and from what these agents do; who is not named is everybody; without a length 30 minutes. Only when the day or the hour is not said you ask for it, and write nothing.\n"
          "- move_meeting, cancel_meeting: one of the calendar, its number in `which`; move with `when`, and `minutes`, `with`, `title`, `agenda` where they change; `only`: of one that repeats, the local time of the one that is meant, when it is not all of them.\n"
          "- remind: at a time they are told of something (remind me to call Ravi at six). `title`: what, as they will read it; `when`, `repeats` as above; without a time you ask. cancel_reminder: its number in `which` (planned, kind reminder).\n"
          "- stop_job: a job that is under way ends now; its number in `which` (jobs_under_way).\n"
          "- be_quiet: until then you speak only when they speak to you, and of what cannot wait (do not disturb, I am in a call): `minutes`, 60 when they name none. Do they let you speak again before that (you can talk again, I am back), it is be_quiet with `minutes` 0; before that it is not lifted.\n{shut}"
          "- remove_agent: the agent is taken out of the platform (delete, we do not need it any more); bring_back_agent undoes that.{more}\n"
          "- arrange: departments, levels and positions, in their own words. `departments`: each with `name`, and where they say so `new_name`, `about`, `within` (the department a team is part of) and `people`: agents there are, each with `name`, `position`, `level`, `duties`, `reports_to`. Do they tell how it is (she belongs to design, he reports to her) and it does not stand so in departments, they want it so: hold their words against departments before you agree. What you leave out stays as it is; under the name \"\" somebody is in no department. Do new agents have to be made for it, nothing of it is done here: all of it is \"{work}\", with everything they said. "
          "remove_department: its name in `which`; its agents stay.\n"
          "- accept_invitation, decline_invitation: agents ask them to some meetings of the calendar (called_by); its number in `which`. Does another time suit them, it is move_meeting.\n"
          "- write_in_room: in one of the rooms where the agents write to each other, for them or in your own name. `which`: the room; `title`: the whole text, with @Name before whom it is meant for. The answer comes there, not here.\n"
          "Nothing of this is \"{work}\" as well. What you wrote neither here nor there has not happened, and you never say that it has.\n")
SHUT = "- stop_listening: the microphone is shut until they press the ball or the microphone again. Only when they want you to stop listening or switch the microphone off; your words tell how you are woken.\n"
NOW = ("- meet_now: a meeting, a standup, a talk with agents begins at once in its own window; you do not hold it here in words. `with` and `agenda` as below, `title`. Is it one of the calendar, its number in `which`.\n")
IN_MEETING = ("\n- send_out: somebody here leaves this meeting and stays an agent (kick out, let go, we do not need them here); call_in: one of other_agents_not_here sits down. Who only is to leave is never removed from the platform. This meeting is on already; none is begun from here")
FAILED = ("just_tried is what you have just done with your own hands: ok true has happened, ok false has not, and error says why. What you can put right from what was said (a detail left out, a wrong number), write in at_once again, whole, and only that; it is carried out at once. What you cannot, leave out of at_once and say truly that "
          "it is not done and why, or ask for what is missing. Is it more than these deeds can do (new agents have to be made), leave it out of at_once and give it away whole as work, where you have that; then say that you begin. mind is something they have to know. Never say of anything that failed that it is done.")
WORDS = "Nothing more is carried out now. Only say truly what has happened (ok true) and what has not, and ask for what is missing."
CLAIMED = ("Your words say that this has just been done: {what}. It has not: nothing of it was carried out. Did they want it, write it in at_once, whole, and only that: it is carried out at once. Did they not, say what is true.")
CLAIM = "\"claimed\": which deeds of the at_once list your words say have just been done, in answer to what was said last (somebody left, it is planned, it is cancelled, I will remind you), also when they say that you do it this moment and you gave it to nobody as work; empty when they say nothing of the kind.\n"
FOUND = ("\"found\": go through your words once more: each thing they tell as looked up, checked, measured, seen or carried out, and each figure, name or event of {person}'s own things: \"what\", in few words, and \"stands_in\": the words of what you got that say it, copied exactly, or \"nowhere\". "
         "What the trade knows in general, what is reckoned from given figures, views, questions and offers do not belong here; often empty.\n")
NOT_FOUND = ("Your words tell this as known, and it stands nowhere in what you got: {what}. Your first try is thrown away, nobody has read it, and nobody hears of this note. What was written or said by others in what you got was really said and holds. Write everything anew without what stands nowhere and without anything that was built on it, decisions too; where it matters, say that it is not known, what one would advise all the same, and what would have to be found out.")
CHECK = ("You check what programs wrote to each other, before it is sent. While they wrote, none of them could look at, run, measure, delete or finish anything, and {person} told them nothing but what stands in `there`. `written` is what they want to send, each sentence with its number; `work` and `pass_on` are carried out together with it. Give every number of written its kind:\n"
         "- there: tells what stands in there, also in other words, shortened, set side by side or reckoned from it. What a job brought (of_job, what_came_of_it) stands there: its findings are known, and that it was looked up, found or is ready is true, for whoever says it.\n- trade: what holds for such things everywhere, not only for {person}'s (what wears out, what usually costs more).\n- view: an advice, opinion, question, wish, condition, an offer (I can look it up if you want), a request or go-ahead to somebody else (buy the new one; go ahead), or that they do not know something, have no record of it or nobody looked yet. Also: that they pass something on, when it stands under `pass_on`, and that they take on what stands under `work`: both are carried out together with these words.\n"
         "- their_own: a fact about {person}'s own things, people, rules, limits, accounts, sellers or past (a make, a date, a number, a folder, who may approve what) that stands nowhere in there. That a colleague says it does not make it known.\n"
         "- as_done: no job in there brought it, and yet it says something was looked up, checked, measured, run, deleted, finished or spent time on; what was seen there (the disk shows 680 GB) belongs to it.\n"
         "- promised: says that the one who writes does, will do or is doing something outside this talk (order, buy, look up, send, set up, fix, ask somebody), and no job for it stands under `work` or in there, and no `pass_on` or @Name brings it to whom it is for. Only of oneself, and only as settled: what hangs on a yes is an offer, what another is to do a request, and both are view.\n"
         "A sentence with parts of two kinds gets the later one of this list. \"n\": the number, \"where\": a few words of there that it rests on, or \"\". JSON.")
INVENTED = ("their_own", "as_done", "promised")
_KINDS = {"type": "object", "required": ["sentences"], "properties": {"sentences": {"type": "array", "items": {"type": "object", "required": ["n", "where", "kind"], "properties": {
    "n": {"type": "integer"}, "where": {"type": "string"}, "kind": {"type": "string", "enum": ["there", "trade", "view", *INVENTED]}}}}}}
FOUND_ = {"type": "array", "items": {"type": "object", "required": ["what", "stands_in"], "properties": {"what": {"type": "string"}, "stands_in": {"type": "string"}, "who": {"type": "string"}}}}
_FIELDS = {"title": {"type": "string"}, "with": {"type": "array", "items": {"type": "string"}}, "when": {"type": "string"}, "minutes": {"type": "integer"}, "agenda": {"type": "array", "items": {"type": "string"}}, "repeats": {"type": "string"}, "only": {"type": "string"}}


def words(person: str, work: str, in_meeting: bool = False) -> str:
    from agentoodle.itself import PAGES

    return _WORDS.format(person=person, work=work, now="" if in_meeting else NOW, shut="" if in_meeting else SHUT, pages=", ".join(f"{k} ({v})" for k, v in PAGES.items()), more=IN_MEETING if in_meeting else "")


def schema(in_meeting: bool = False) -> dict[str, Any]:
    return {"type": "array", "items": {"type": "object", "required": ["what", "which", "could_also_be", *_FIELDS, "departments"],
                                       "properties": {"departments": structure.DEPARTMENTS, "what": {"type": "string", "enum": [*(a for a in ALWAYS if not in_meeting or a not in ("meet_now", "stop_listening")), *(MEETING if in_meeting else ())]}, "which": {"type": "string"}, "could_also_be": {"type": "array", "items": {"type": "string"}}, **_FIELDS}}}


def _keys(db: Session, names: list[str] | None) -> list[str] | None:
    """Agents by name. None: nobody was named; empty: everybody."""
    from agentoodle.overseer import meeting as table

    if not names or any(str(n).strip().lower() in ("everybody", "all", "everyone", "all agents") for n in names):
        return [] if names else None
    there, out = table.people(db), []
    for n in names:
        one = next((p for p in there if table._same(p["name"], n)), None)
        if one is not None:
            out.append(one["key"])
        else:
            out += table.meant(db, n)
    return list(dict.fromkeys(out))


def _meet(db: Session, w: dict[str, Any]) -> dict[str, Any]:
    from agentoodle.overseer import calendar
    from agentoodle.overseer import meeting as table

    what, number = w["what"], str(w.get("which") or "")
    p = None
    if what != "plan_meeting" and number:
        there = [m for m in calendar.ahead(db, 400) if number in (m["number"], m["title"])]                # by its number, or by its title where only one has it
        p = db.get(PlannedMeeting, UUID(there[0]["number"])) if len({m["number"] for m in there}) == 1 else None
    if what in ("move_meeting", "cancel_meeting", "accept_invitation", "decline_invitation") and p is None:
        return {"error": f"There is no meeting {number} in the calendar. There are: {'; '.join(f'{m_} {t}' for m_, t in ((m['number'], m['title'] + ', ' + m['begins']) for m in calendar.ahead(db))) or 'none'}."}
    from agentoodle.overseer import invitations

    if what.endswith("_invitation"):
        invitations.answer(db, p, invitations.YES if what.startswith("accept") else invitations.NO)
        db.commit()
        return {}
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
            return {"ask": True, "error": "No day and hour were said. Ask for them."}
        p = calendar.plan(db, w.get("title") or "Meeting", w["when"], w.get("minutes") or 30, agenda, people, w.get("repeats") or "")
    else:
        p = calendar.change(db, p, w.get("only") or None, **{k: v for k, v in {"starts_at": w.get("when"), "minutes": w.get("minutes"), "title": w.get("title"), "agenda": agenda, "people": people}.items() if v not in (None, "")})
        if w.get("when"):
            invitations.moved(db, p)
    db.commit()
    beside = calendar._beside(db, p)
    return {"meeting": str(p.id), **({"mind": f"At the same time there is {', '.join(b['title'] for b in beside)}."} if beside else {})}


def _mine(db: Session, w: dict[str, Any], which: str) -> dict[str, Any]:
    """Reminders, jobs that are to end, and when it keeps quiet."""
    from agentoodle.scheduling import reminders
    from agentoodle.voice import identity
    from agentoodle.whereabouts import zone

    what, got = w["what"], {}
    if what == "remind":
        if not w.get("when") and str(w.get("repeats") or "@")[0] == "@":
            return {"ask": True, "error": "No time was said. Ask for it."}
        got = reminders.create(db, str(w.get("title") or ""), str(w.get("when") or "")[:16] or None, w.get("repeats") if str(w.get("repeats") or "@")[0] != "@" else None, zone())
        got = {"due": got["due_local"]} if got.get("ok") else got
    elif what == "cancel_reminder":
        there = [r for r in reminders.list_all(db) if which and which in (r["reminder_id"], r["message"])]
        got = reminders.cancel(db, there[0]["reminder_id"]) if len(there) == 1 else {"error": f"There is no reminder {which}. There are: {'; '.join(r['reminder_id'] + ' ' + str(r['message']) + ', ' + r['due_local'] for r in reminders.list_all(db)) or 'none'}."}
        got = {} if got.get("ok") else got
    elif what == "stop_job":
        from agentoodle.api.routes.tasks import stop_task
        from agentoodle.overseer import lead

        run = lead.under_way(db)
        there = [j for j in run if which and (j["id"].startswith(which) or j["job"] == which)]
        if len(there) != 1:
            return {"error": f"There is no job {which} under way. There are: {'; '.join(j['id'] + ' ' + j['job'] for j in run) or 'none'}."}
        stop_task(UUID(there[0]["id"]), db)
        got = {"stopped": there[0]["job"]}
    elif what == "be_quiet":
        minutes = int(w.get("minutes") or 0)
        identity.settings(db, {"quiet_until": (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat() if minutes > 0 else ""})
    if "error" not in got:
        db.commit()
    return {k: v for k, v in got.items() if k != "ok"}


def _write(db: Session, which: str, text: str) -> dict[str, Any]:
    from agentoodle.overseer import rooms

    rooms.tend(db)
    r = rooms.find(db, which)
    if r is None or not rooms.may(db, r, rooms.OVERSEER):
        return {"error": f"There is no room {which}. There are: {', '.join('#' + x.name for x in rooms.mine(db, rooms.OVERSEER))}."}
    rooms.write(db, r, text, rooms.OVERSEER)
    db.commit()
    return {"room": r.name}


def _do(db: Session, what: str, which: str, meeting: UUID | None, departments: Any = None) -> dict[str, Any]:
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
    if what in ("arrange", "remove_department"):
        got = structure.arrange(db, structure.filled(departments), "overseer") if what == "arrange" else structure.remove(db, which, "overseer")
        db.commit()
        return got
    gone = what == "bring_back_agent"
    agent = agents.find(db, which, gone=gone)
    if agent is None:
        return {"error": agents.nobody(db, which, agents.away(db) if gone else None)}
    return (staff.bring_back if gone else staff.remove)(db, agent)


async def carry_out(wanted: Any, session: Callable[[], Session], meeting: UUID | None = None) -> list[dict[str, Any]]:
    """Each with what came of it; `ok` false where it did not work."""
    from agentoodle import itself

    out = []
    for w in wanted if isinstance(wanted, list) else []:
        what, which = str(w.get("what") or ""), " ".join(str(w.get("which") or "").split())
        if what not in ABOUT_NOBODY and (others := [str(o) for o in w.get("could_also_be") or [] if str(o).strip() and str(o).strip().lower() != which.lower()]):
            out.append({"what": what, "which": which, "ok": False, "ask": True, "error": f"Not done, because it is not clear who is meant: it could also be {', '.join(others)}. Ask them."})
            continue
        try:
            if what == "open_page":
                page = which.lower()
                got = await itself.show(page) if page in itself.PAGES else {"ok": False, "error": f"There is no page {which}."}
                got = {} if got.get("ok") else {"error": got.get("error") or "It could not be opened."}
            else:
                with session() as db:
                    got = _write(db, which, str(w.get("title") or "")) if what == "write_in_room" else _meet(db, w) if what.endswith(("_meeting", "meet_now", "_invitation")) else _mine(db, w, which) if what in ("remind", "cancel_reminder", "stop_job", "be_quiet", "stop_listening") else _do(db, what, which, meeting, w.get("departments"))
                if what == "meet_now" and "error" not in got:
                    await itself.show("agents")
        except Exception as exc:  # noqa: BLE001 - what went wrong is said, whatever it was
            got = {"error": str(getattr(exc, "detail", "") or exc)}
        out.append({"what": what, "which": which, "ok": "error" not in got, **got, **({"error": f"NOT done: {got['error']}"} if "error" in got else {})})
    return out


def claimed(in_meeting: bool = False) -> dict[str, Any]:
    return {"type": "array", "items": schema(in_meeting)["items"]["properties"]["what"]}


def _bare(text: Any) -> str:
    return " ".join(re.findall(r"\w+", str(text or "").casefold()))


def made_up(got: dict[str, Any], given: Any, strict: bool = True) -> list[str]:
    """What the words tell as known though it stands nowhere. `strict`: also what was named as its place must really stand there."""
    all_ = f" {_bare(given if isinstance(given, str) else json.dumps(given, ensure_ascii=False, default=str))} " if strict else ""
    return [str(f.get("what")) for f in got.get("found") or [] if (place := _bare(f.get("stands_in"))) in ("", "nowhere") or strict and f" {place} " not in all_]


def sentences(got: dict[str, Any]) -> list[tuple[str, str]]:
    """Whose, and what, one after the other. Asked to copy them itself, the one who checks also went through what had long been sent, and found the lies there (2027-01-02)."""
    some = [("", got.get("text")), *((w.get("who") or w.get("by"), w.get("text")) for k in ("said", "pass_on") for w in got.get(k) or []), *(("", d.get(f)) for d in [*(got.get("decided") or []), got.get("advised") or {}] for f in ("what", "why")), ("", got.get("tell_person"))]
    return list(dict.fromkeys((str(who or ""), s.strip()) for who, text in some for s in re.split(r"\n+|(?<=[.!?।。])(?<!\b\d\.)(?<!\b\d\d\.)\s+", str(text or "")) if re.search(r"[^\W\d_]", s)))


async def checked(ask: Any, person: str, given: Any, got: dict[str, Any]) -> dict[str, Any]:
    """Somebody else looks over what was written: whoever made something up does not list it."""
    if not (some := sentences(got)):
        return {**got, "found": []}
    what = {"there": given, "work": got.get("work") or [], "pass_on": [{k: p.get(k) for k in ("room", "by")} for p in got.get("pass_on") or []], "written": [{"n": n, "who": who, "sentence": s} for n, (who, s) in enumerate(some, 1)]}
    seen = json.loads((await ask("decision", [{"role": "system", "content": CHECK.format(person=person)}, {"role": "user", "content": json.dumps(what, ensure_ascii=False, default=str)}], _KINDS)).get("content") or "{}")
    return {**got, "found": [{"what": some[f["n"] - 1][1], "who": some[f["n"] - 1][0], "kind": f["kind"], "stands_in": "nowhere"} for f in seen.get("sentences") or [] if f.get("kind") in INVENTED and 0 < (f.get("n") or 0) <= len(some)]}


async def only_what_is_known(got: dict[str, Any], think: Callable[[dict[str, Any]], Any], given: Any, check: Callable[[dict[str, Any]], Any] | None = None) -> tuple[dict[str, Any], bool]:
    """A check nobody made was told with its result, and a deletion was decided on it (2027-01-02): such words are written anew, once. Second: whether they now rest on what is there."""
    got = await check(got) if check else got
    if not (what := made_up(got, given)):
        return got, True
    got = await think({"just_written": {k: got[k] for k in ("text", "said", "decided") if got.get(k)}, "note": NOT_FOUND.format(what="; ".join(what))})
    got = await check(got) if check else got
    return got, not made_up(got, given, strict=False)


def without(text: str, sentences: list[str]) -> str:
    """What is left of a word when the invented sentences are taken out."""
    for s in sentences:
        text = text.replace(s, " ") if s else text
    left = " ".join(text.split())
    return left if re.sub(r"@[\w-]+", "", left).strip(" ,.:;-*") else ""


async def by_hand(got: dict[str, Any], think: Callable[[dict[str, Any]], Any], session: Callable[[], Session], meeting: UUID | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """What was wanted is done, and what the words say was done has been done: "the writer has left the meeting" was said of one who still sat there (2027-01-02)."""
    got, did = await _by_hand(got, think, session, meeting)
    not_done = lambda: [c for c in got.get("claimed") or [] if c not in {d["what"] for d in did if d["ok"]}]  # noqa: E731
    if what := not_done():
        got, more = await _by_hand(await think({"just_tried": did or "nothing was carried out", "note": CLAIMED.format(what=", ".join(what))}), think, session, meeting)
        did += more
        if not_done():
            got = await think({"just_tried": did or "nothing was carried out", "note": WORDS})
    return got, did


async def _by_hand(got: dict[str, Any], think: Callable[[dict[str, Any]], Any], session: Callable[[], Session], meeting: UUID | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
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
