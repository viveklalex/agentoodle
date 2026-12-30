"""Says so when an app the person connected is no longer reached, before a planned job runs into it, and says so when it is back.
Until now a dropped account was found out the next morning, by a job that had failed (2026-12-26)."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import DateTime, String, Text, Uuid, delete, or_, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from agentoodle.db import Base
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.integrations.signin import AGAIN
from agentoodle.models import AgentSchedule, ExecutionEvent, IntegrationConnection, PluginInstall, Task
from agentoodle.overseer.models import OverseerMessage
from agentoodle.services.execution_events import add_execution_event

SETTLES = timedelta(minutes=15)                  # a line that breaks and comes back by itself is nobody's news; a sign-in that has ended never comes back by itself
LOOKS = timedelta(hours=1)                       # how often an app that is only used on demand is asked whether it still knows us
_looked: dict[uuid.UUID, datetime] = {}


class Drop(Base):
    __tablename__ = "app_drops"

    name: Mapped[str] = mapped_column(String(120), primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    why: Mapped[str] = mapped_column(Text, default="")
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    message_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


_INTERNAL_DISCOVERY_ERRORS = ("no model could be asked how this app is read", "no model could be asked")


def away(db: Session) -> dict[str, dict[str, Any]]:
    """What is connected, wanted, and not reached at the moment: name -> title, why, the servers behind it, whether only the person can mend it."""
    out: dict[str, dict[str, Any]] = {}
    spoken_for = set()
    for conn in db.scalars(select(IntegrationConnection)):
        spoken_for.add(conn.namespace)
        if conn.status == "error":
            why = conn.last_error or "It does not answer."
            # Internal LLM discovery timeouts mean our classifier was busy, NOT that the user's app disconnected.
            if any(marker in why.lower() for marker in _INTERNAL_DISCOVERY_ERRORS):
                continue
            out[conn.namespace] = {"title": conn.name, "why": why, "servers": [conn.namespace], "person": AGAIN in why, "open": f"#/integrations/{conn.namespace}"}
    titles = {p.name: p.title or p.name for p in db.scalars(select(PluginInstall).where(PluginInstall.enabled.is_(True)))}
    for name, config in mcp_bridge.servers.items():
        wrong = str((mcp_bridge.external_tools.get(f"__error__{name}") or {}).get("error") or "")
        if not wrong or name in spoken_for or name in mcp_bridge.disabled_servers:
            continue
        place = urlsplit(str(config.get("url") or ""))
        if name not in titles and place.hostname == "host.docker.internal":          # one helper on the computer stands behind several of them
            helper = out.setdefault("this computer", {"title": "Your computer", "why": "The helper on your computer does not answer, so I cannot use your files, screen, browser or terminal.",
                                                      "servers": [], "person": False, "open": "#/tools"})
            helper["servers"].append(name)
        else:
            out[name] = {"title": titles.get(name, name), "why": wrong, "servers": [name], "person": False, "open": "#/tools"}
    return out


def planned_with(db: Session, servers: list[str]) -> list[str]:
    """The planned jobs whose earlier runs used it."""
    if not servers:
        return []
    tool = ExecutionEvent.details["tool"].as_string()
    used = select(Task.schedule_id).join(ExecutionEvent, ExecutionEvent.task_id == Task.id).where(
        Task.schedule_id.is_not(None), ExecutionEvent.event_type == "tool.completed",
        or_(*[tool.startswith(f"{kind}__{s}__", autoescape=True) for s in servers for kind in ("mcp", "int")]))
    return list(db.scalars(select(AgentSchedule.name).where(AgentSchedule.enabled.is_(True), AgentSchedule.id.in_(used)).order_by(AgentSchedule.next_run_at)))


def _say(db: Session, title: str, text: str, level: str, opens: str) -> uuid.UUID:
    message = OverseerMessage(thread="job-updates", role="overseer", text=text, initiated=False, refs={"open": opens})
    db.add(message)
    db.flush()
    add_execution_event(db, "notify", text[:900], level=level, details={"title": title, "message": text, "source": "apps", "open": opens, "message_id": str(message.id)})
    return message.id


def look(db: Session) -> dict[str, list[str]]:
    """One look at everything that is connected. What is gone is told once, together, and once more when it is back."""
    now, gone, known = _now(), away(db), {d.name: d for d in db.scalars(select(Drop))}
    for name, a in gone.items():
        if name not in known:
            known[name] = Drop(name=name, title=a["title"], why=a["why"], since=now)
            db.add(known[name])
        else:
            known[name].title, known[name].why = a["title"], a["why"]
    fresh = [n for n, a in gone.items() if known[n].told_at is None and (a["person"] or now - _utc(known[n].since) >= SETTLES)]
    if fresh:
        lines = []
        for n in fresh:
            jobs = planned_with(db, gone[n]["servers"])
            lines.append(f"{gone[n]['title']}: {gone[n]['why']}" + (f" These planned jobs use it: {', '.join(jobs)}." if jobs else ""))
        text = "\n\n".join(lines) + ("" if any(gone[n]["person"] for n in fresh) else "\n\nI keep trying and tell you when it is back.")
        said = _say(db, f"{gone[fresh[0]]['title']} is not connected" if len(fresh) == 1 else f"{len(fresh)} connections dropped", text, "warning", gone[fresh[0]]["open"])
        for n in fresh:
            known[n].told_at, known[n].message_id = now, said
    back = [d for n, d in known.items() if n not in gone]
    if told := [d.title for d in back if d.told_at]:
        _say(db, "Connected again", f"{', '.join(told)} {'is' if len(told) == 1 else 'are'} connected again.", "info", "#/tools")
    if back:
        db.execute(delete(Drop).where(Drop.name.in_([d.name for d in back])))
    db.commit()
    return {"told": fresh, "back": [d.name for d in back]}


def listed(db: Session) -> list[dict[str, Any]]:
    """What the person can see: only what they were told, or what waits for them."""
    now = _now()
    return [{"name": d.name, "title": d.title, "why": d.why, "since": _utc(d.since).isoformat(), "sign_in": AGAIN in d.why,
             "open": f"#/integrations/{d.name}" if AGAIN in d.why else "#/tools"}
            for d in db.scalars(select(Drop).order_by(Drop.since)) if d.told_at or now - _utc(d.since) >= SETTLES]


async def ask_the_quiet_ones(db: Session) -> None:
    """An app that is only used on demand is never read by itself, so nobody would notice that it is gone."""
    from agentoodle.integrations.platform import service

    for conn in list(db.scalars(select(IntegrationConnection).where(IntegrationConnection.provider == "telegram", IntegrationConnection.status.in_(["connected", "error"]), IntegrationConnection.mode != "sync"))):
        if conn.id in _looked and _now() - _looked[conn.id] < (LOOKS if conn.status == "connected" else SETTLES):
            continue
        _looked[conn.id] = _now()
        try:
            await service._api(db, conn, "getMe")
        except Exception as exc:  # noqa: BLE001 - why it is not reached is what is told
            db.refresh(conn)
            conn.status, conn.last_error = "error", str(getattr(exc, "detail", None) or exc)[:500]
        else:
            conn.status, conn.last_error = "connected", None
        db.commit()
