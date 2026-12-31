"""What a job opened on the person's computer is closed again when the job is over (the owner, 2026-12-31: a calculator that had been opened for one sum stayed on the screen).

Which windows are the job's own is a fact and is written down here, step by step, in the record of the job: so it holds after a restart of the platform, and however the job ends. A window that
was there before belongs to the person and is never touched. Whether the person still wants something that was opened ("open the calculator") is no fact: the model says it, from their own words.
Nothing is forced: a program with work that is not saved asks, and stays open.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select

from agentoodle.db import SessionLocal
from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.orchestration import desktop_loop as screen
from agentoodle.services.execution_events import add_execution_event

logger = logging.getLogger(__name__)
CLOSE = "mcp__computer_files__close_window"
LIST = screen.CUA + "list_windows"
FILES = "mcp__computer_files__files"
OPENED, PUT_AWAY = "app.opened", "app.put_away"
COMING = 25.0                                              # seconds a program may take to show its window (mcp_servers/apps.py); the agent does not wait for this
LOOK_EVERY = 0.4
_watching: dict[UUID, set[asyncio.Task]] = {}
_leaving: set[asyncio.Task] = set()


def opens(name: str, args: dict[str, Any] | None) -> str:
    """What a step asks the computer to open, in the words of the step; "" when it opens nothing."""
    args = args or {}
    if name in {screen.OPENER, "mcp__computer__open_app", screen.CUA + "launch_app"}:
        said = args
    elif name == screen.CUA + "execute_batch":
        said = [a for a in args.get("actions") or [] if isinstance(a, dict) and (a.get("action") or a.get("op")) == "launch_app"]
    elif name == FILES and str(args.get("action") or "").lower() in {"open", "open_file"}:
        said = args
    else:
        return ""
    return json.dumps(said, ensure_ascii=False, default=str) if said else ""


async def windows() -> list[dict[str, Any]] | None:
    """The windows that are open now; None when nobody can say."""
    from agentoodle.integrations.mcp_bridge import mcp_bridge

    try:
        got = screen._sc(await mcp_bridge.call(LIST, {})).get("windows")
    except Exception:  # noqa: BLE001 - then nothing is counted as the job's own, and nothing is closed
        logger.warning("the open windows could not be looked at", exc_info=True)
        return None
    return [w for w in got if w.get("window_id") and w.get("title")] if isinstance(got, list) else None


def _id(w: dict[str, Any]) -> int:
    return int(w.get("window_id") or 0)


def _said_window(result: dict[str, Any]) -> int:
    """The window the step itself named as the one it opened, where it named one."""
    own = result.get("ready_window") or screen._sc(result).get("window") or result.get("window")
    return _id(own) if isinstance(own, dict) else 0


def _write(task_id: UUID, agent_id: UUID, asked: str, new: list[dict[str, Any]], before: list[int]) -> None:
    with SessionLocal() as db:
        for w in new:
            add_execution_event(db, OPENED, f"Opened: {w.get('title')}", task_id=task_id, agent_id=agent_id,
                                details={"window_id": _id(w), "pid": w.get("pid"), "title": w.get("title"), "program": w.get("app_name") or w.get("app"), "asked_for": asked, "before": before})
        db.commit()


async def note(task_id: UUID, agent_id: UUID, asked: str, before: list[dict[str, Any]] | None, result: dict[str, Any]) -> None:
    """After a step that opens something: which window is new. One that comes late is looked for beside the work."""
    if before is None or result.get("ok") is False or screen._sc(result).get("tab_id"):          # a tab of the AI browser: that one keeps its own order
        return
    were, named = [_id(w) for w in before], _said_window(result)
    if named in were:
        return                                             # it was open already: the person's own
    now = await windows()
    if now is None:
        return
    if new := _new(now, were, named):
        _write(task_id, agent_id, asked, new, were)
        return
    watch = asyncio.create_task(_comes(task_id, agent_id, asked, were, named))
    _watching.setdefault(task_id, set()).add(watch)
    watch.add_done_callback(lambda t: _watching.get(task_id, set()).discard(t))


def _new(now: list[dict[str, Any]], were: list[int], named: int) -> list[dict[str, Any]]:
    """What was not there before. Where the step named its window, only that one: something else that came in the same moment is the person's. Where it named none and windows of
    several programs came at once, nobody knows whose they are, and none counts: a window left open is a small thing, one of the person's closed is not."""
    new = [w for w in now if _id(w) not in were and named in (0, _id(w))]
    return new if len({w.get("pid") for w in new}) < 2 else []


async def _comes(task_id: UUID, agent_id: UUID, asked: str, were: list[int], named: int) -> None:
    until = asyncio.get_running_loop().time() + COMING
    while asyncio.get_running_loop().time() < until:
        await asyncio.sleep(LOOK_EVERY)
        if new := _new(await windows() or [], were, named):
            _write(task_id, agent_id, asked, new, were)
            return


def _still_there(opened: list[dict[str, Any]], now: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(window, what was written down of it). A program that starts with a small picture shows its real window after it: when the first is gone, the later one of the same process counts."""
    here, found = {_id(w): w for w in now}, {}
    for o in opened:
        w = here.get(o["window_id"])
        if w is not None and w.get("pid") == o["pid"]:
            found[_id(w)] = (w, o)
        elif w is None:
            for later in now:
                if later.get("pid") == o["pid"] and _id(later) not in o["before"]:
                    found.setdefault(_id(later), (later, o))
    return list(found.values())


def _record(task_id: UUID) -> tuple[list[dict[str, Any]], list[Any]]:
    """What the job opened, and what it did on the screen from then on."""
    from agentoodle.core import gate

    with SessionLocal() as db:
        events = db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == task_id, ExecutionEvent.event_type.in_([OPENED, PUT_AWAY, "tool.completed"]))
                            .order_by(ExecutionEvent.created_at, ExecutionEvent.id)).all()
        opened: list[dict[str, Any]] = []
        did: list[Any] = []
        for e in events:
            d = e.details or {}
            if e.event_type == PUT_AWAY:                   # looked at already: a job that was asked again has a new record
                opened, did = [], []
            elif e.event_type == OPENED:
                opened.append(d)
            elif str(d.get("tool") or "").startswith((screen.CUA, "mcp__computer")) and gate.changes(str(d.get("tool")), d.get("arguments") if isinstance(d.get("arguments"), dict) else {}):
                did.append({"tool": d.get("tool"), "arguments": d.get("arguments")})
        return opened, did


async def put_away(task_id: UUID, client: Any = None) -> list[dict[str, Any]]:
    """The job is over: what it opened and nobody needs any more is closed. (What became of each window)"""
    from agentoodle.core import talk
    from agentoodle.integrations.mcp_bridge import mcp_bridge
    from agentoodle.llm.ollama import OllamaClient
    from agentoodle.llm.priority import llm_priority
    from agentoodle.overseer.guardian import check_agent_tool
    from agentoodle.turns import off_loop

    if waiting := list(_watching.pop(task_id, ())):
        await asyncio.gather(*waiting, return_exceptions=True)
    opened, did = await off_loop(_record, task_id)
    if not opened or CLOSE not in mcp_bridge.external_tools:
        return []
    now = await windows()
    there = _still_there(opened, now) if now is not None else []
    if not there:
        return []
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        if task is None:
            return []
        agent = db.get(Agent, UUID(str((task.agent_ids or [None])[0]))) if task.agent_ids else None
        asked = talk.request(db, task)
        ended = {"status": task.status, "answer": (task.result or {}).get("final_output") if isinstance(task.result, dict) else None, "error": task.error}
        if agent is None or not check_agent_tool(db, agent, CLOSE, {})[0]:          # everything stands still, by the person's word
            return []
        model = agent.model_name
    places = [{"n": n, "place": f"a window of {w.get('app_name') or w.get('app') or 'a program'}", "title": w.get("title"), "opened_with": o["asked_for"]} for n, (w, o) in enumerate(there, 1)]
    with llm_priority("low"):                              # whoever waits for an answer comes first
        said = screen._json(await (client or OllamaClient()).chat(messages=[{"role": "system", "content": screen.TIDY}, {"role": "user", "content": json.dumps({
            "THE PERSON ASKED": asked, "PLACES": places, "WHAT_THE_AGENT_DID": did, "HOW_IT_ENDED": ended}, ensure_ascii=False, default=str)}], model=model, response_format=screen.TIDY_SCHEMA))
    became = []
    for x in said.get("places") or []:
        if not isinstance(x, dict) or not isinstance(x.get("n"), int) or not 0 < x["n"] <= len(there):
            continue
        w, _ = there[x["n"] - 1]
        result = {}
        if x.get("close") is True:
            try:
                result = await mcp_bridge.call(CLOSE, {"window_id": _id(w), "pid": int(w.get("pid") or 0)})
            except Exception as exc:  # noqa: BLE001 - it stays open, and that is said
                result = {"ok": False, "error": str(exc)}
        closed = x.get("close") is True and screen._ok(result) and screen._ok(screen._sc(result))
        became.append({"title": w.get("title"), "closed": closed, "why": str(x.get("why") or "") if closed or x.get("close") is not True else str(screen._sc(result).get("error") or result.get("error") or "")})
    if became:
        with SessionLocal() as db:
            add_execution_event(db, PUT_AWAY, "; ".join(f"“{b['title']}” {'closed' if b['closed'] else 'left open'}: {b['why']}" for b in became), task_id=task_id, agent_id=agent.id, details={"windows": became})
            db.commit()
    return became


def leave(task_id: UUID) -> None:
    """Called when a job has ended, however it ended. The person has the answer already and waits for nothing here."""
    async def work() -> None:
        try:
            await put_away(task_id)
        except Exception:  # noqa: BLE001 - a window that stays open never costs the result
            logger.warning("the windows of job %s could not be put away", task_id, exc_info=True)

    going = asyncio.create_task(work(), name=f"put away {task_id}")
    _leaving.add(going)
    going.add_done_callback(_leaving.discard)
