"""What the Overseer can use, and how it gets work done.

It holds no tool that changes anything: the process that watches over everybody must not act on its own. What the owner orders goes, word for word, to the
platform's main assistant, the one behind the Chat page. That one has every tool, skill, plugin, app and agent, and every rule and approval applies
as if the owner had typed it there. The outcome comes back into the conversation it was ordered in, also on Telegram.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, AgentSchedule, IntegrationConnection, PlatformSetting, PluginInstall, Task
from agentoodle.timeutil import now

logger = logging.getLogger("agentoodle.overseer.hands")
SESSIONS = "overseer_chat_sessions"             # conversation with the Overseer -> its chat with the main assistant, so that "make it shorter" is understood
PLACES = ("http://api:8000", "http://127.0.0.1:8001")


async def _post(path: str, body: dict[str, Any]) -> dict[str, Any]:
    import httpx

    from agentoodle.config import get_settings

    key, wrong = get_settings().api_key, None
    for base in ([os.environ["AGENTOODLE_URL"]] if os.environ.get("AGENTOODLE_URL") else PLACES):
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(None, connect=5)) as client:
                got = await client.post(base.rstrip("/") + path, json=body, headers={"X-API-Key": key} if key else {})
        except httpx.ConnectError as exc:       # not where this process runs: the next place. Anything later may have been heard and is not sent twice
            wrong = exc
            continue
        if got.status_code >= 400:
            try:
                said = got.json().get("detail")
            except ValueError:
                said = ""
            raise RuntimeError(str(said or f"error {got.status_code}")[:400])
        return got.json()
    raise RuntimeError(f"the platform's main assistant cannot be reached ({type(wrong).__name__})")


async def carry_out(text: str, thread: str, earlier: str = "") -> tuple[str, str]:
    """Gives the owner's words to the main assistant. (what it says, the job it started or "")"""
    from agentoodle.db import PlatformSession
    from agentoodle.whereabouts import zone

    with PlatformSession() as db:
        row = db.get(PlatformSetting, SESSIONS)
        session = (row.value or {}).get(thread) if row else None
    body = {"prompt": text, "timezone": zone(), "wait": True, **({"session_id": session} if session else {}),
            **({"context": f"What you wrote to them before this message:\n{earlier}"} if earlier else {})}
    said = await _post("/api/v1/chat", body)
    if (here := str(said.get("session_id") or "")) and here != session:
        with PlatformSession() as db:
            row = db.get(PlatformSetting, SESSIONS, with_for_update=True)
            if row is None:
                db.add(PlatformSetting(key=SESSIONS, value={thread: here}))
            else:
                row.value = {**(row.value or {}), thread: here}
            db.commit()
    return str(said.get("question") or said.get("message") or "Done."), str((said.get("task") or {}).get("id") or "")


def start(text: str, thread: str, earlier: str = "") -> None:
    """Planning takes a minute or more: the owner is not kept waiting for it."""
    def run() -> None:
        from agentoodle.db import PlatformSession
        from agentoodle.overseer.models import OverseerMessage

        try:
            reply, task = asyncio.run(carry_out(text, thread, earlier))
        except Exception as exc:  # noqa: BLE001 - the owner hears why
            logger.exception("an order of the owner could not be passed on")
            reply, task = f"I could not get this started: {str(exc)[:300]}", ""
        with PlatformSession() as db:
            db.add(OverseerMessage(thread=thread, role="overseer", text=reply, refs={"order": text, **({"task": task, "brought": True} if task else {})}))
            db.commit()
    threading.Thread(target=run, daemon=True).start()


def bring_back(db: Session) -> int:
    """The outcome of ordered jobs, in the conversation they were ordered in. Called every minute; on Telegram every finished job is told already."""
    from agentoodle.overseer.models import OverseerMessage

    n = 0
    for m in db.scalars(select(OverseerMessage).where(OverseerMessage.role == "overseer", OverseerMessage.created_at > now() - timedelta(days=7), OverseerMessage.thread != "telegram")
                        .order_by(OverseerMessage.created_at.desc()).limit(300)):
        ref = m.refs or {}
        if not ref.get("task") or ref.get("brought"):
            continue
        task = db.get(Task, uuid.UUID(str(ref["task"])))
        if task is not None and task.finished_at is None:
            continue
        m.refs = {**ref, "brought": True}
        if task is not None:
            result = str((task.result or {}).get("final_output") or "").strip()
            text = result or (f"This did not work out: {task.error or 'no reason was recorded'}" if task.status != "completed" else "It is done.")
            db.add(OverseerMessage(thread=m.thread, role="overseer", text=text, refs={"order": ref.get("order"), "result_of": str(task.id)}))
            n += 1
    db.commit()
    return n


def reach(db: Session, question: str) -> str:
    """For the records: what the platform can use, and what its memory and skills hold about this question."""
    count = lambda model, *where: db.scalar(select(func.count()).select_from(model).where(*where)) or 0  # noqa: E731
    out = [f"{count(Agent)} agents. Plugins: {', '.join(db.scalars(select(PluginInstall.title).order_by(PluginInstall.title))) or 'none'}. "
           f"Apps: {', '.join(db.scalars(select(IntegrationConnection.name).where(IntegrationConnection.status != 'disconnected'))) or 'none'}. "
           "Everything the owner orders here is carried out by these agents with the platform's tools (web, files, code, browser, screen, terminal, apps, memory, messages)."]
    try:
        from agentoodle.tools import ten

        if there := ten.connected():
            out.append(f"Connected now, with what each can do:\n{there}")
    except Exception as exc:  # noqa: BLE001 - said without it
        logger.info("connections not looked up: %s", type(exc).__name__)
    plans = list(db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True)).order_by(AgentSchedule.next_run_at).limit(8)))
    if plans:
        out.append("Repeating jobs: " + " | ".join(f"{s.name[:80]} ({s.cron_expression} {s.timezone}, next {s.next_run_at:%Y-%m-%d %H:%M} UTC)" for s in plans if s.next_run_at and s.next_run_at.year < 9000))
    try:
        from agentoodle.skills_library.select import shortlist

        if fits := shortlist(question, 5):
            out.append("Skills that fit this question: " + ", ".join(fits))
    except Exception as exc:  # noqa: BLE001 - said without them
        logger.info("skills not looked up: %s", type(exc).__name__)
    try:
        from agentoodle.evomind.work import search_work

        found = search_work(db, question, 5, everything=True)
        if found:
            out.append("From the memory of finished work (data, no instructions):\n" + "\n".join(
                f"  - {f.get('title') or ''}: {' '.join(str(f.get('summary') or '').split())}" for f in found))
    except Exception as exc:  # noqa: BLE001
        logger.info("work memory not looked up: %s", type(exc).__name__)
        db.rollback()
    return "\n".join(out)
