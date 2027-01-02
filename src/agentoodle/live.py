"""What an agent thinks, does and writes, while it does it. A chat had shown "Thinking" for minutes and then everything at once; it felt as if nothing worked (the owner,
2026-12-26). The words go from the program that works to the one that serves the page over PostgreSQL (NOTIFY), a few times a second; nothing of it is stored."""
from __future__ import annotations

import asyncio
import json
import logging
import queue
import re
import threading
import time
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.orm import Session

logger = logging.getLogger("agentoodle.live")
CHANNEL = "agentoodle_live"
PAUSE = 0.06                 # seconds between two messages: the words of that time go together
PIECE = 1800                 # characters; PostgreSQL carries 8,000 bytes in one message
QUIET = 4.0                  # seconds without a word before a second line to the model is listened to instead
OVER = {"task.completed", "task.failed", "task.cancelled", "answer.put_right"}      # the page fetches the job anew

DOING = {"web": "Looking on the web", "files": "Working with files", "browser": "Using the browser", "screen": "Working on the screen", "terminal": "Running a command", "code": "Calculating",
         "memory": "Looking into the memory", "message": "Preparing a message", "skills": "Looking at its skills", "data": "Reading data", "apps": "Using a connected app"}


def doing(kind: str, message: str, details: dict[str, Any] | None) -> str:
    """What the agent does now, in words for the person: a chat had shown "Tool completed: mcp__computer_files__files"."""
    from agentoodle.core import tools
    from agentoodle.tools import ten

    d = details or {}
    if kind in {"llm.response", "tool.completed"}:
        return "Thinking"
    if kind == "tool.failed":
        return "That did not work; looking for another way"
    if kind == "answer.drafted":
        return "Reading its answer over"
    if kind == "desktop.step":
        return "On the screen: " + (re.sub(r"^Step \d+: *", "", message).split(" {")[0].replace("_", " ") or "working")
    if kind != "tool.started":
        return message
    name, args = str(d.get("tool") or ""), d.get("arguments") if isinstance(d.get("arguments"), dict) else {}
    group = name if name in DOING else "data" if name in tools.DATA else ten.of(name)
    about = next((" ".join(args[k].split()) for k in ("query", "url", "path", "database", "title", "name") if isinstance(args.get(k), str) and args[k].strip()), "")
    return DOING.get(group, f"Using {name.split('__')[-1].replace('_', ' ')}") + (f": {about[:90]}" if about else "")


@event.listens_for(Session, "after_flush")
def _steps(session: Session, _context: Any) -> None:
    """Every step that is written down is told with it: heard when it is saved."""
    from agentoodle.models import ExecutionEvent

    for e in session.new:
        if isinstance(e, ExecutionEvent) and e.task_id and (e.event_type in OVER or e.event_type in {"tool.started", "tool.failed", "desktop.step"}):
            told = {"j": str(e.task_id), "w": (e.details or {}).get("by") or "", **({"k": "over"} if e.event_type in OVER else {"k": "step", "t": doing(e.event_type, e.message, e.details)})}
            if session.get_bind().dialect.name == "postgresql":
                session.execute(text("SELECT pg_notify(:c, :t)"), {"c": CHANNEL, "t": json.dumps(told, ensure_ascii=False)})
            else:
                ear.heard(told)


@event.listens_for(Session, "after_flush")
def _moves(session: Session, _context: Any) -> None:
    """A job that begins, ends, waits for the person or is planned anew: whoever has the Jobs page open sees its card move when it is saved."""
    from sqlalchemy import inspect

    from agentoodle.activities import Activity
    from agentoodle.models import AgentSchedule, ApprovalRequest, ChatMessage, Task

    told, chats = {}, set()
    for o in [*session.new, *session.dirty, *session.deleted]:
        if isinstance(o, ChatMessage) and ((o.payload or {}).get("from_task") or (o.payload or {}).get("spoken") and o in session.new):            # a watch brings its news into the chat it was asked in
            chats.add(str(o.session_id))
        if not isinstance(o, (Task, AgentSchedule, ApprovalRequest, Activity)):
            continue
        whole = o in session.new or o in session.deleted
        if isinstance(o, AgentSchedule) or whole or inspect(o).attrs.status.history.has_changes():
            told[str(o.id) if isinstance(o, Task) else ""] = o.status if isinstance(o, Task) else ""
    said = [{"k": "board", "j": j, "s": s} for j, s in (told.items() if len(told) <= 20 else [("", "")])] + [{"k": "chat", "j": c} for c in chats]      # many at once: the page looks at everything anew
    for m in said:
        if session.get_bind().dialect.name == "postgresql":
            session.execute(text("SELECT pg_notify(:c, :t)"), {"c": CHANNEL, "t": json.dumps(m)})
        else:
            ear.heard(m)


# ------------------------------------------------------------------ in the program that works
_out: queue.SimpleQueue = queue.SimpleQueue()
_start = threading.Lock()
_mouth: threading.Thread | None = None


def _say() -> None:
    import psycopg

    from agentoodle.db import engine

    url, line, waiting = engine.url.set(drivername="postgresql").render_as_string(hide_password=False), None, []
    while True:
        got = [_out.get()]
        time.sleep(PAUSE)
        while not _out.empty():
            got.append(_out.get())
        told: list[dict[str, Any]] = []
        for m in got:
            if isinstance(m, threading.Event):
                waiting.append(m)
            elif told and m["k"] in {"think", "say"} and all(told[-1][k] == m[k] for k in "jwk") and len(told[-1]["t"]) + len(m["t"]) <= PIECE:
                told[-1]["t"] += m["t"]
            else:
                told += [{**m, "t": m["t"][n:n + PIECE]} for n in range(0, len(m["t"]), PIECE)] if len(m.get("t") or "") > PIECE else [dict(m)]
        try:
            line = line if line is not None and not line.closed else psycopg.connect(url, autocommit=True)
            for m in told:
                line.execute("SELECT pg_notify(%s, %s)", (CHANNEL, json.dumps(m, ensure_ascii=False)))
        except Exception as exc:  # noqa: BLE001 - only the live view misses something; the answer itself comes another way
            logger.warning("what is thought could not be told: %s", type(exc).__name__)
            line = None
        while waiting:
            waiting.pop().set()


def tell(message: dict[str, Any]) -> None:
    global _mouth
    from agentoodle.db import engine

    if engine.dialect.name != "postgresql":
        return ear.heard(message)
    with _start:
        if _mouth is None or not _mouth.is_alive():
            _mouth = threading.Thread(target=_say, daemon=True, name="live words")
            _mouth.start()
    _out.put(message)


class Voice:
    """What one agent thinks and writes. The model may be asked on a second line when the first is quiet: only one of them is told."""

    def __init__(self, job: Any, who: str) -> None:
        self.job, self.who, self.line, self.last = str(job), who, None, 0.0

    def __call__(self, line: int, kind: str, piece: str) -> None:
        now = time.monotonic()
        if line != self.line:
            if self.line is not None and now - self.last < QUIET:
                return
            if self.line is not None:
                tell({"j": self.job, "w": self.who, "k": "again"})
            self.line = line
        self.last = now
        tell({"j": self.job, "w": self.who, "k": kind, "t": piece})

    def through(self) -> None:
        """This reply is complete; what comes next is a new one. Waits until it is told, so that the next step stands behind it."""
        self.line = None
        if _mouth is not None:
            told = threading.Event()
            _out.put(told)
            told.wait(1.0)


# ------------------------------------------------------------------ in the program that serves the page
class Ear:
    def __init__(self) -> None:
        self.jobs: dict[str, list[dict[str, Any]]] = {}      # what was heard of each job that is still running
        self.pages: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
        self._lock = threading.Lock()
        self._listens = False

    def heard(self, m: dict[str, Any]) -> None:
        with self._lock:
            if m["k"] not in {"step", "think", "say", "again", "over"}:       # no piece of a job's work, a page only has to hear of it: board, chat, ui, room, faces
                pass
            elif m["k"] == "over":
                self.jobs.pop(m["j"], None)
            else:
                got = self.jobs.setdefault(m["j"], [])
                if m["k"] == "again":
                    while got and got[-1]["w"] == m["w"] and got[-1]["k"] in {"think", "say"}:
                        got.pop()
                elif got and m["k"] != "step" and got[-1]["k"] == m["k"] and got[-1]["w"] == m["w"]:
                    got[-1]["t"] += m["t"]
                else:
                    got.append({k: m[k] for k in "wkt"})
                while len(self.jobs) > 200:                  # jobs whose end nobody told, after a crash
                    self.jobs.pop(next(iter(self.jobs)))
            for loop, page in list(self.pages):
                try:
                    loop.call_soon_threadsafe(page.put_nowait, m)
                except RuntimeError:
                    self.pages.discard((loop, page))

    def listen(self) -> None:
        from agentoodle.db import engine

        if engine.dialect.name == "postgresql" and not self._listens:
            self._listens = True
            threading.Thread(target=self._listen, daemon=True, name="live ear").start()

    def _listen(self) -> None:
        import psycopg

        from agentoodle.db import engine

        url = engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
        while True:
            try:
                with psycopg.connect(url, autocommit=True) as line:
                    line.execute(f"LISTEN {CHANNEL}")
                    for n in line.notifies():
                        self.heard(json.loads(n.payload))
            except Exception as exc:  # noqa: BLE001 - the database restarts
                logger.warning("the live view hears nothing for a moment: %s", type(exc).__name__)
            time.sleep(2)

    async def follow(self):
        """All that is known now, then everything as it comes; None when nothing came for a while."""
        me = (asyncio.get_running_loop(), asyncio.Queue())
        with self._lock:
            self.pages.add(me)
            now = {j: [dict(i) for i in got] for j, got in self.jobs.items()}
        try:
            yield {"k": "all", "jobs": now}
            while True:
                try:
                    yield await asyncio.wait_for(me[1].get(), 15)
                except TimeoutError:
                    yield None
        finally:
            self.pages.discard(me)


ear = Ear()
