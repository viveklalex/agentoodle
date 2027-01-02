"""The voice of the platform: who sounds how, the switches, and the way to the process on the person's computer that hears and speaks. What is said goes the way of every message (/api/v1/chat)."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from agentoodle.api.routes import desktop, notifications
from agentoodle.config import get_settings
from agentoodle.db import PlatformSession, get_db
from agentoodle.jobs import team
from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.overseer import conversation, invitations, leaders, unasked
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event
from agentoodle.voice import faces, identity, languages, ticket
from agentoodle.voice.models import LeaderWord, Meeting, MeetingWord, VoiceProfile

router = APIRouter(prefix="/api/v1/voice", tags=["voice"], dependencies=[Depends(require_api_key)])
PORT = 8767
_shown: dict[str, bool] = {}


def _host(op: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    if not get_settings().desktop_host_url:
        return {"ok": False, "error": "The voice needs the desktop helper on this computer (scripts/desktop-host.ps1)."}
    said = desktop.host_call("POST", f"/voice/{op}", body or {}, 60 if op == "models" else 10)
    return said if isinstance(said, dict) and "unreachable" not in said else {"ok": False, "error": (said or {}).get("unreachable") if isinstance(said, dict) else "no answer"}


def _person(db: Session, i: dict[str, Any]) -> dict[str, Any]:
    return {**{k: i.get(k) for k in ("key", "name", "role", "description", "tone", "personality", "say", "also", "hue", "leads", "face")}, "voice": i.get("voice") or {}, "sound": identity.sound(db, i)}


def people(db: Session) -> list[dict[str, Any]]:
    identity.ensure(db)
    some = db.scalars(select(Agent).where(Agent.is_system.is_(False), Agent.status != "retired").order_by(Agent.name))
    return [_person(db, identity.overseer(db)), *(_person(db, identity.of(db, a)) for a in some)]


def for_the_service(db: Session) -> dict[str, Any]:
    """What the speaking process has to know: whom one can call by name, how names are said."""
    everybody, now = people(db), identity.settings(db)
    at_work = {str(a.id): t for t in db.scalars(select(Task).where(Task.status.in_(leaders.OPEN)).order_by(Task.created_at)) if (a := leaders.led_by(db, t)) is not None}
    names = [{"key": p["key"], "name": p["name"], "also": p["also"] or []} for p in everybody if p["key"] == "overseer" or p["key"] in at_work]
    return {"wake": now["wake"], "names": names, "say": {p["name"]: p["say"] for p in everybody if p["say"]}, "hints": ", ".join(dict.fromkeys([*(n["name"] for n in names), "Agentoodle"])) + "." + "".join(f" {team.title(t)}." for t in at_work.values()), "keep_audio_days": now["keep_audio_days"], "language": now["language"]}


@router.get("")
def voice(db: Session = Depends(get_db)):
    """The switches of the voice, whether it runs, and the Overseer's name."""
    me = _person(db, identity.overseer(db))
    db.commit()
    return {"settings": identity.settings(db), "me": me, "service": _host("status"), "languages": [{"code": k, "name": v["name"], "hello": v.get("hello", "")} for k, v in languages.LANGUAGES.items()]}


@router.post("/start")
def start(db: Session = Depends(get_db)):
    """The page wants to talk: the speaking process is started, and the page gets a ticket for its door."""
    if not identity.settings(db)["on"]:
        raise HTTPException(409, "The voice is switched off in Profile.")
    said, give = _host("start"), for_the_service(db)
    db.commit()
    if not said.get("ok"):
        raise HTTPException(503, said.get("error") or "The speech service did not start.")
    return {"url": f"ws://127.0.0.1:{said.get('port') or PORT}/", "ticket": ticket.make(os.environ.get("DESKTOP_HOST_TOKEN") or get_settings().desktop_host_token), "service": give, "people": people(db)}


@router.get("/who")
def who_is_there(db: Session = Depends(get_db)):
    """Whom one can call by name just now."""
    give = for_the_service(db)
    db.commit()
    return give


class Switches(BaseModel):
    on: bool | None = None
    wake: bool | None = Field(None, description="listens all the time for the Overseer's name")
    news: bool | None = Field(None, description="important news is spoken without being asked for")
    meeting: bool | None = None
    widget_at_start: bool | None = Field(None, description="the small window opens when Windows starts")
    language: str | None = Field(None, max_length=10, description="in which language one talks: " + ", ".join(f"{k} {v['name']}" for k, v in languages.LANGUAGES.items()))
    keep_audio_days: int | None = Field(None, ge=0, le=3650, description="0: no sound is ever kept")
    keep_words_days: int | None = Field(None, ge=0, le=3650, description="talks with leaders; 0: for good")


@router.put("/settings")
def set_switches(payload: Switches, db: Session = Depends(get_db)):
    """Change the switches of the voice."""
    given = payload.model_dump(exclude_none=True)
    if given.get("language", languages.USUAL) not in languages.LANGUAGES:
        raise HTTPException(422, f"There is no language {given['language']}. There are: {', '.join(languages.LANGUAGES)}.")
    if "widget_at_start" in given and not (said := _host("at_start", {"on": given["widget_at_start"]})).get("ok"):
        raise HTTPException(503, said.get("error"))
    out = identity.settings(db, given)
    record_audit(db, "voice.settings", "voice", "voice", given)
    db.commit()
    return out


class SpeechModel(BaseModel):
    what: str = Field("list", pattern="^(list|find|fetch|stop|choose|remove)$")
    key: str = Field("", max_length=200)
    repo: str = Field("", max_length=200, description="a model on Hugging Face: who/name")
    words: str = Field("", max_length=200, description="what to look for on Hugging Face")


@router.get("/models")
def speech_models():
    """The speech models of this computer: which hear and speak, how large they are, and what is being fetched."""
    if not (said := _host("models", {"what": "list"})).get("ok"):
        raise HTTPException(503, said.get("error") or "The desktop helper did not answer.")
    return said


@router.post("/models")
def change_speech_models(payload: SpeechModel, db: Session = Depends(get_db)):
    """Look for recognizers on Hugging Face, fetch one, stop fetching, choose the one that reads what is said, or delete one from this computer."""
    said = _host("models", payload.model_dump())
    if not said.get("ok"):
        raise HTTPException(409, said.get("error") or "That did not work.")
    if payload.what in ("fetch", "choose", "remove"):
        record_audit(db, f"voice.model_{payload.what}", "voice", payload.key or payload.repo, {})
        db.commit()
    return said


@router.get("/people")
def everybody(db: Session = Depends(get_db)):
    """The Overseer and every agent with its voice, its tone and how its name is said."""
    out = people(db)
    db.commit()
    return out


class Person(BaseModel):
    name: str | None = Field(None, max_length=60)
    tone: str | None = Field(None, max_length=300)
    personality: str | None = Field(None, max_length=2000)
    say: str | None = Field(None, max_length=120, description="how the name is said, written as it sounds: vih vake")
    also: list[str] | None = Field(None, description="what the recogniser writes when it hears the name")
    hue: int | None = Field(None, ge=0, le=359)
    face: dict[str, Any] | None = Field(None, description="how its face looks; only what changes, in words: {looks: woman|man, skin, hair, colour (of the hair), eyes, beard, glasses, hat, headset, top, mouth, ground}. GET /api/v1/faces/people/{who} tells what there is and gives six other faces")
    voice: dict[str, Any] | None = Field(None, description="{mix, speed, pitch, pause, accent}, or {profile} for one of the kept voices")
    described: str | None = Field(None, max_length=1000, description="how the voice is to be, in words: deeper, slower, a calm older man")
    another: bool | None = Field(None, description="draw a new voice by chance; it stays from then on")


@router.put("/people/{who}")
async def change(who: str, payload: Person, db: Session = Depends(get_db)):
    """Give the Overseer ("overseer") or an agent (its name or number) another name, voice, tone or personality. Nothing else of it changes."""
    from agentoodle.activities import ask

    what, cannot = payload.model_dump(exclude_none=True), ""
    try:
        now = identity.of(db, identity.find(db, who))
        if what.pop("another", None):
            what["voice"] = identity.another([p["sound"] for p in people(db)])
        if words := what.pop("described", None):
            sound = identity.sound(db, now)
            db.commit()
            what["voice"], cannot = await identity.described(words, sound, ask)
        out = identity.change(db, who, what)
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0])) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    record_audit(db, "voice.identity", "agent", out["key"], {k: v for k, v in what.items() if k != "also"})
    db.commit()
    if what.keys() & {"face", "name", "hue"}:
        faces.tell()
    return {**_person(db, out), **({"cannot": cannot} if cannot else {})}


# ------------------------------------------------------------------ voices that are kept
class Kept(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    about: str = Field("", max_length=2000)
    recipe: dict[str, Any] | None = None
    described: str | None = Field(None, max_length=1000)
    random: bool = False


def _voice(v: VoiceProfile, used: dict[str, list[str]] | None = None) -> dict[str, Any]:
    return {"id": str(v.id), "name": v.name, "kind": v.kind, "engine": v.engine, "recipe": v.recipe, "about": v.about, "version": v.version, "versions": v.versions or [], "used_by": (used or {}).get(str(v.id), []), "created_at": v.created_at}


@router.get("/voices")
def voices(q: str = "", offset: int = 0, limit: int = 100, db: Session = Depends(get_db)):
    """The registry of voices: those that come with the model, and every one that was kept."""
    of = select(VoiceProfile).order_by(VoiceProfile.name)
    if q:
        of = of.where(VoiceProfile.name.ilike(f"%{q}%"))
    used: dict[str, list[str]] = {}
    for p in people(db):
        if n := (p["voice"] or {}).get("profile"):
            used.setdefault(str(n), []).append(p["name"])
    return {"built_in": identity.VOICES, "tones": identity.TONES, "voices": [_voice(v, used) for v in db.scalars(of.offset(max(0, offset)).limit(max(1, min(limit, 500))))],
            "cannot": "A voice cloned from a recording, and feelings in a voice, need a larger model than this computer has room for."}


@router.post("/voices", status_code=201)
async def keep_voice(payload: Kept, db: Session = Depends(get_db)):
    """Keep a voice: mixed by hand, by chance, or described in words."""
    from agentoodle.activities import ask

    cannot, kind = "", "random" if payload.random else "described" if payload.described else "mixed"
    recipe = identity.another([p["sound"] for p in people(db)]) if payload.random else payload.recipe
    if payload.described:
        db.commit()
        recipe, cannot = await identity.described(payload.described, None, ask)
    v = VoiceProfile(name=payload.name.strip(), about=payload.about or payload.described or "", recipe=identity.clean(recipe), kind=kind)
    db.add(v)
    db.commit()
    return {**_voice(v), **({"cannot": cannot} if cannot else {})}


@router.put("/voices/{voice_id}")
def change_voice(voice_id: UUID, payload: Kept, db: Session = Depends(get_db)):
    """A new version of a voice; whoever uses it sounds like that from now on. The earlier version stays."""
    v = db.get(VoiceProfile, voice_id)
    if v is None:
        raise HTTPException(404, "There is no such voice.")
    new = identity.clean(payload.recipe) if payload.recipe else v.recipe
    if new != v.recipe:
        v.versions = [*(v.versions or []), {"version": v.version, "recipe": v.recipe, "until": datetime.now(timezone.utc).isoformat()}]
        v.version, v.recipe = v.version + 1, new
    v.name, v.about = payload.name.strip(), payload.about
    db.commit()
    return _voice(v)


@router.delete("/voices/{voice_id}", status_code=204)
def drop_voice(voice_id: UUID, db: Session = Depends(get_db)):
    """Take a voice out of the registry. Who used it keeps its sound as it is now."""
    v = db.get(VoiceProfile, voice_id)
    if v is None:
        raise HTTPException(404, "There is no such voice.")
    for p in people(db):
        if str((p["voice"] or {}).get("profile")) == str(v.id):
            identity.change(db, p["key"], {"voice": v.recipe})
    db.delete(v)
    db.commit()


# ------------------------------------------------------------------ on the screen
class Show(BaseModel):
    open: str = Field(pattern=r"^#/[\w?=&:.-]*$", max_length=200)
    id: str = Field("", max_length=40)


@router.post("/show")
def show(payload: Show):
    """Opens a page of the platform in front of the person, on the page they have open."""
    from agentoodle.live import ear, tell

    while len(_shown) > 200:
        _shown.pop(next(iter(_shown)))
    _shown[payload.id] = False
    ear.heard({"k": "ui", "open": payload.open, "id": payload.id}) if ear.pages else tell({"k": "ui", "open": payload.open, "id": payload.id})
    return {"ok": True}


@router.post("/shown/{number}")
def it_was_shown(number: str):
    if number in _shown:
        _shown[number] = True
    return {"ok": True}


@router.get("/shown/{number}")
def was_it_shown(number: str):
    return {"shown": _shown.get(number, False)}


@router.post("/window")
def window(payload: Show):
    """Opens the platform in the person's browser when no page of it is open."""
    said = _host("show", {"open": payload.open})
    if not said.get("ok"):
        raise HTTPException(503, said.get("error") or "It could not be opened.")
    return said


class Widget(BaseModel):
    what: str = Field("open", pattern="^(open|close|off)$")


@router.post("/widget")
async def widget(payload: Widget):
    """The small window that floats over the others: open it, close it, or off: close it and end listening altogether."""
    said = await asyncio.to_thread(_host, "widget", {"what": "close" if payload.what == "off" else payload.what})
    if payload.what == "off":
        await asyncio.to_thread(_host, "stop")
    if not said.get("ok"):
        raise HTTPException(503, said.get("error") or "The small window is not available.")
    return said


# ------------------------------------------------------------------ news that may be spoken, and the record
def _rank(n: dict[str, Any]) -> str:
    """What is critical may come between, what is important waits for a pause, and the rest is only shown."""
    if n["kind"] in {"approval.pending", "hitl.requested", "task.failed"} or n["urgent"]:
        return "critical"
    return "important" if n["kind"] == "task.completed" or n["question"] else "informational"


@router.get("/news")
def news(later: BackgroundTasks, since: datetime | None = None, db: Session = Depends(get_db)):
    """What happened since then, with who tells it and how much it matters. An answer somebody waits for is not among it: it is spoken as the answer.
    What has no rank of its own is weighed by the Overseer (overseer/unasked.py); is it worth saying, it comes with one of the next answers."""
    from agentoodle.activities import ask

    now = datetime.now(timezone.utc)
    rows = db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type.in_({*notifications.KINDS, unasked.KIND}), ExecutionEvent.created_at > (since or now - timedelta(seconds=10))).order_by(ExecutionEvent.created_at).limit(50))
    out, me, quiet, weigh, on = [], identity.overseer(db), identity.quiet(db), [], identity.settings(db)["news"]
    for e in rows:
        if e.event_type == unasked.KIND:
            if (say := (e.details or {}).get("say")) and not quiet:
                out.append({"id": str(e.id), "at": e.created_at.isoformat(), "rank": "important", "who": me["name"], "key": me["key"], "voice": identity.sound(db, me), "text": say, "task_id": None, "open": None})
            continue
        if invitations.settled(db, e):
            continue
        task = db.get(Task, e.task_id) if e.task_id else None
        trigger = (task.trigger_json or {}) if task else {}
        if e.event_type == "notify" and (e.details or {}).get("source") == "agent" or trigger.get("type") == "overseer" and e.event_type.startswith("task."):
            continue
        if e.event_type in ("task.completed", "task.failed") and trigger.get("spoken") and not trigger.get("led_by"):
            continue
        who = identity.of(db, leaders.led_by(db, task)) if task else me
        title = team.title(task).rstrip(" .!?…") if task else ""
        n = notifications.describe(e, title)
        text = {"task.completed": f"{title} is done.", "task.failed": f"{title} did not work out.", "approval.pending": f"I need your yes for {title}.", "hitl.requested": f"I need your yes for {title}."}.get(e.event_type) or n["body"]
        out.append({"id": n["id"], "at": n["at"], "rank": _rank(n) if not quiet or _rank(n) == "critical" else "informational", "who": who["name"], "key": who["key"], "voice": identity.sound(db, who), "text": text, "task_id": n["task_id"], "open": n["open"]})
        if e.event_type == "notify" and _rank(n) == "informational":
            weigh.append(e.id)
    if on and not quiet:
        if away := unasked.heard_until(db, now):              # nobody listened for a while: all of that time as one
            weigh = [e.id for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type.in_(notifications.KINDS), ExecutionEvent.created_at > away).order_by(ExecutionEvent.created_at)) if (e.details or {}).get("source") != "agent"]
        if weigh := unasked.new(weigh):
            later.add_task(unasked.weigh, weigh, away, ask)
    db.commit()
    return {"now": now.isoformat(), "items": out}


class Said(BaseModel):
    text: str = Field(min_length=1)
    called: bool = False                                   # by its name; without it, it may have been meant for somebody else in the room
    session_id: UUID | None = None
    timezone: str | None = Field(None, max_length=80)
    flow: bool = Field(False, description="the answer comes as lines of JSON while it is written: {say}, each time all that can be heard so far; {busy} when the service of the model refuses and it takes longer; at the end {done}")


@router.post("/talk/ahead", status_code=202)
async def talk_ahead(payload: Said):
    """What the open microphone heard so far, in a moment of silence. Thinking begins; nothing is done or kept until the same sentence comes to /talk."""
    from agentoodle.activities import ask

    conversation.ahead(payload.text.strip(), payload.called, payload.session_id, payload.timezone, ask)
    return {"ok": True}


_talks: set[asyncio.Task] = set()


@router.post("/talk")
async def talk(payload: Said):
    """What the open microphone heard. Answered as one talks; what was not meant for it comes back with for_me: false and is not kept."""
    from agentoodle.activities import ask
    from agentoodle.api.routes.chat import _chat
    from agentoodle.schemas import ChatRequest

    async def work(words: str, do: str, session: UUID | None) -> dict[str, Any]:
        with PlatformSession() as db:
            got = await _chat(ChatRequest(prompt=words, session_id=session, spoken=True, **({"timezone": payload.timezone} if payload.timezone else {}), context=f"What you understood it as, and told them you go and do: {do}"), db)
        return {"session_id": got["session_id"], "task": got["task"]}
    said = (payload.text.strip(), payload.called, payload.session_id, payload.timezone, ask, work)
    if not payload.flow:
        return await conversation.turn(*said)
    comes: asyncio.Queue[dict[str, str] | None] = asyncio.Queue()
    with PlatformSession() as db:
        wait = languages.of(identity.settings(db)["language"])["wait"]
    run = asyncio.create_task(conversation.turn(*said, tell=lambda say: comes.put_nowait({"say": say}), busy=lambda: comes.put_nowait({"busy": wait})))
    _talks.add(run)                                           # it goes on to its end, also when the page is closed
    run.add_done_callback(lambda r: (_talks.discard(r), comes.put_nowait(None)))

    async def lines():
        while (line := await comes.get()) is not None:
            yield json.dumps(line, ensure_ascii=False) + "\n"
        try:
            yield json.dumps({"done": jsonable_encoder(run.result())}, ensure_ascii=False) + "\n"
        except Exception as exc:  # noqa: BLE001 - the page says it
            yield json.dumps({"error": str(getattr(exc, "detail", "") or exc)}, ensure_ascii=False) + "\n"
    return StreamingResponse(lines(), media_type="application/x-ndjson")


@router.get("/talk/{task_id}")
async def talk_result(task_id: UUID):
    """What came of something that was looked up or done in a talk, as one tells it."""
    from agentoodle.activities import ask

    return {"say": await conversation.told(task_id, ask)}


class Spoken(BaseModel):
    message_id: UUID | None = None
    who: str = Field(max_length=120)
    text: str = ""
    how: str = Field("heard", pattern="^(heard|interrupted)$")
    task_id: UUID | None = None


@router.post("/spoken")
def spoken(payload: Spoken, db: Session = Depends(get_db)):
    """For the record: who was heard with what, and whether the person broke in."""
    add_execution_event(db, "voice.spoken", f"{payload.who} {'was heard' if payload.how == 'heard' else 'was interrupted'}", task_id=payload.task_id, details={"who": payload.who, "text": payload.text, "how": payload.how})
    if payload.message_id:
        conversation.heard(db, payload.message_id, payload.text if payload.how == "interrupted" else "")
    db.commit()
    return {"ok": True}


@router.get("/records")
def records(db: Session = Depends(get_db)):
    """What is kept of talking: words, and sound if the person wants that."""
    return {"words": len(list(db.scalars(select(LeaderWord.id)))) + len(list(db.scalars(select(MeetingWord.id)))), "spoken": len(list(db.scalars(select(ExecutionEvent.id).where(ExecutionEvent.event_type == "voice.spoken")))), "audio": _host("status").get("audio") or {"files": 0, "bytes": 0},
            "settings": identity.settings(db)}


@router.delete("/records")
def delete_records(what: str = "audio", db: Session = Depends(get_db)):
    """Delete for good what was kept of talking: audio, words (talks with leaders, meetings, and what was read out), or all."""
    if what not in ("audio", "words", "all"):
        raise HTTPException(400, "what is audio, words or all.")
    out: dict[str, Any] = {}
    if what in ("audio", "all"):
        if not (said := _host("delete_audio")).get("ok"):
            raise HTTPException(503, said.get("error"))
        out["audio"] = "deleted"
    if what in ("words", "all"):
        out["words"] = db.execute(delete(LeaderWord)).rowcount
        out["words"] += db.execute(delete(MeetingWord)).rowcount
        db.execute(delete(Meeting))
        out["spoken"] = db.execute(delete(ExecutionEvent).where(ExecutionEvent.event_type == "voice.spoken")).rowcount
    record_audit(db, "voice.records_deleted", "voice", what, {})
    db.commit()
    return out
