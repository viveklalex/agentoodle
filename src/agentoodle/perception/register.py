"""All sources there are, in one list: what each gives, whether it is on, and when it last delivered. One that falls silent is said once; one that fails never stops the others."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.cognition.models import Episode
from agentoodle.models import IntegrationConnection, IntegrationSyncState
from agentoodle.overseer.models import SensorStatus
from agentoodle.timeutil import aware, now

SILENT = timedelta(days=1)            # a source that is asked all day and has not answered for so long is silent
GROUPS = {"personal": "Personal", "digital": "Digital", "professional": "Professional", "external": "External", "agents": "Agents", "environment": "Environment"}


@dataclass(frozen=True)
class Source:
    key: str                          # with a switch: the name of its row in SensorStatus
    group: str
    name: str
    gives: str
    privacy: str = "personal"         # the class of what comes from it, at least
    origin: str = "experienced"
    on: bool = False                  # as long as nobody has said otherwise
    switch: bool = True
    asked: bool = True                # it is asked regularly, so that silence means something
    needs: str = ""
    open: str = ""                    # the page where it is set up


SOURCES = [
    Source("conversations", "personal", "Conversations", "what you write to Agentoodle", on=True, switch=False, asked=False, origin="told", open="#/chat"),
    Source("voice", "personal", "Voice", "voice messages you send to your Telegram bot, written down on this computer", asked=False, origin="told",
           needs="Switching it on fetches the language model of Whisper once (about 145 MB). The sound stays on this computer."),
    Source("calendar", "personal", "Calendar", "what is planned in the next two weeks", on=True, needs="Give it the secret iCal link of your calendar. Google Calendar: Settings, your calendar, \"Secret address in iCal format\"."),
    Source("notes", "personal", "Notes and diary", "what you wrote down yourself", on=True, switch=False, asked=False, origin="told", open="#/together?tab=diary"),
    Source("browser", "digital", "Browser", "the titles of the pages you looked at in your own browser; the address without its private part stays locked in the vault",
           needs="Private windows are never seen. The program on your computer has to be the newest one."),
    Source("files", "digital", "Files", "what is new or changed in your folders", "internal", on=True, switch=False, asked=False, open="#/workspace"),
    Source("repositories", "digital", "Repositories", "what is committed in your projects", "internal", on=True, switch=False, asked=False, open="#/workspace"),
    Source("rss", "external", "News feeds", "what the newspapers and blogs you follow write", "public", on=True),
    Source("gdelt", "external", "World news", "news of the world about the topics you follow", "public", on=True),
    Source("bluesky", "external", "Bluesky", "public posts about the topics you follow", "public", on=True),
    Source("github", "external", "Releases", "new versions of the projects you follow", "public", on=True, asked=False),
    Source("markets", "external", "Markets", "exchange rates and prices", "public", on=True),
    Source("weather", "external", "Weather", "the weather where you are, today and in the next days", needs="It needs Location access (Profile). The weather service open-meteo.com is asked for an area of about 10 km, never for the exact place."),
    Source("own_agents", "agents", "Agentoodle's agents", "their research and finished work", "internal", on=True, switch=False, asked=False, open="#/jobs"),
    Source("coding_agents", "agents", "Coding agents", "your sessions with Claude Code, Codex, Gemini, Cursor and others", "internal", on=True, switch=False, asked=False, open="#/memory"),
    Source("agents", "agents", "Other agents", "what agents outside of Agentoodle tell it over MCP; it is marked as theirs and never becomes a rule by itself", "internal", on=True, asked=False, origin="told"),
    Source("system", "environment", "This computer", "how the computer is doing", "internal", on=True),
    Source("activitywatch", "environment", "Time in programs", "how long which program was used"),
    Source("screen", "environment", "Screen", "in one sentence what kind of work is on the screen; no picture is kept"),
    Source("place", "environment", "Place", "the area you are in", "highly_sensitive", switch=False, asked=False, open="#/profile"),
]
BY_KEY = {s.key: s for s in SOURCES}
# what leaves its mark in the event log: kinds of events
LOGGED = {"conversations": ("chat.message",), "files": ("file.changed", "file.created"), "repositories": ("git.commit",), "own_agents": ("job.finished", "investigation.finding"), "coding_agents": ("conversation.turn",)}


def is_on(db: Session, key: str) -> bool:
    row = db.get(SensorStatus, key)
    return row.enabled if row is not None else key == "connect" or key in BY_KEY and BY_KEY[key].on


def alive(db: Session, key: str, ok: bool, detail: str) -> None:
    """The sign of life. When it fails, the time of the last delivery stays."""
    row = db.get(SensorStatus, key)
    if row is None:
        row = SensorStatus(name=key, enabled=is_on(db, key))
        db.add(row)
    row.healthy, row.detail = ok, detail[:500]
    if ok:
        row.last_seen = now()


def _silent(row: SensorStatus) -> bool:
    return row.enabled and row.last_seen is not None and aware(row.last_seen) < now() - SILENT


def listing(db: Session) -> list[dict[str, Any]]:
    rows = {r.name: r for r in db.scalars(select(SensorStatus))}
    kinds = [k for ks in LOGGED.values() for k in ks]
    last = dict(db.execute(select(Episode.kind, func.max(Episode.ts)).where(Episode.kind.in_(kinds)).group_by(Episode.kind)).all())
    out = []
    for s in SOURCES:
        row, on = rows.get(s.key), is_on(db, s.key)
        at, state, detail = None, "quiet", row.detail if row is not None else ""
        if s.key in LOGGED:
            at = max((aware(last[k]) for k in LOGGED[s.key] if last.get(k)), default=None)
        elif s.key == "notes":
            from agentoodle.together import DiaryEntry

            at = db.scalar(select(func.max(DiaryEntry.at)).where(DiaryEntry.by == "you"))
        elif s.key == "place":
            from agentoodle import whereabouts

            known = whereabouts.position(db)
            on, at, detail = known["on"] is True, known.get("at"), str(known.get("error") or "")
        elif row is not None:
            at = row.last_seen
        if not on:
            state = "off"
        elif s.switch and row is not None and not row.healthy:
            state = "failing"
        elif s.asked and row is not None and _silent(row):
            state = "silent"
        elif at:
            state = "alive"
        out.append({"key": s.key, "group": s.group, "name": s.name, "gives": s.gives, "on": on, "switch": s.switch, "state": state, "last": at if isinstance(at, str) else aware(at).isoformat() if at else None,
                    "detail": detail, "needs": s.needs, "open": s.open})
    synced = {st.connection_id: st for st in db.scalars(select(IntegrationSyncState))}
    for c in db.scalars(select(IntegrationConnection).where(IntegrationConnection.status != "disconnected").order_by(IntegrationConnection.name)):
        st = synced.get(c.id)
        at = getattr(st, "last_success_at", None) or getattr(st, "last_run_at", None)
        out.append({"key": f"app:{c.namespace}", "group": "professional", "name": c.name, "gives": "what is new in this app", "on": c.status != "paused", "switch": False,
                    "state": "off" if c.status == "paused" else "failing" if c.status == "error" else "alive" if at else "quiet", "last": aware(at).isoformat() if at else None, "detail": str(c.last_error or "") if c.status == "error" else "", "needs": "", "open": "#/integrations"})
    return out


def watch(db: Session) -> list[str]:
    """One that falls silent raises an alarm: once, until it delivers again."""
    from agentoodle.overseer.events import emit

    said = []
    for row in db.scalars(select(SensorStatus).where(SensorStatus.enabled.is_(True))):
        source, told = BY_KEY.get(row.name), (row.config or {}).get("silence_told")
        if (source is not None and not source.asked) or not _silent(row):
            if told:
                row.config = {k: v for k, v in row.config.items() if k != "silence_told"}
            continue
        since = aware(row.last_seen).isoformat()
        if told != since:
            name = source.name if source else row.name
            row.config = {**(row.config or {}), "silence_told": since}
            emit(db, source=row.name[:40], kind="source.silent", severity=2, message=f"{name} is switched on but has delivered nothing since {datetime.fromisoformat(since):%d %B %Y}. {row.detail}".strip(), commit=False)
            said.append(name)
    return said
