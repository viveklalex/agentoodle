from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import socket
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import and_, delete, func, not_, or_, select

from agentoodle.bell import Bell
from agentoodle.evomind import work as warm
from agentoodle.config import get_settings
from agentoodle.core import opened
from agentoodle.core.loop import Paused, execute
from agentoodle.db import SessionLocal, init_db
from agentoodle.jobs.service import settle_merged
from agentoodle.jobs.watch import Watcher
from agentoodle.llm.ollama import ModelOffline
from agentoodle.models import ExecutionCheckpoint, ExecutionEvent, Task
from agentoodle.hitl.controller import withdraw_questions
from agentoodle.services.execution_events import add_execution_event
from agentoodle.orchestration import working_state
from agentoodle.services.agents import seed_default_agents
from agentoodle.tools.gateway import tool_gateway
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.plugins.service import seed_skills
from agentoodle.lifecycle.manager import lifecycle_manager

from agentoodle.observability import configure_logging, configure_tracing  # noqa: E402

configure_logging("worker")
configure_tracing(service="agentoodle-worker")
logger = logging.getLogger("agentoodle.worker")


def places() -> int:
    """How many jobs may work at the same time: as many as the computer and the model can carry just now. A message in the chat is a job too, and with a fixed
    three it stood in line behind long ones (2026-12-26)."""
    from agentoodle import capacity

    return max(2, capacity.parallel())


UNHEARD = timedelta(minutes=30)          # longer than any step is silent
SAID_OF_IT = ("job.update", "job.looked_at", "job.told", "notify")    # what the platform says about a job is no sign that somebody works on it
OFFLINE = "The language model cannot be reached just now. The job waits and goes on by itself as soon as it answers."


class TaskWorker:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.worker_id = f"{socket.gethostname()}-{os.getpid()}"
        self.stopping = False
        self.running: set[asyncio.Task] = set()
        self.holding: set[UUID] = set()       # the jobs this worker is at
        self.bell: Bell | None = None

    def stop(self) -> None:
        """The platform is being stopped or updated: take no new job and hand the running ones back (see _hand_back)."""
        self.stopping = True
        if self.bell is not None:
            self.bell.stop()
            self.bell.ring()
        for job in self.running:
            job.cancel()

    def _hand_back(self, task_id: UUID) -> None:
        """A job this worker had to let go is next in line again, at once and without costing it a try: it did nothing wrong. It used to lie for five
        minutes until its lease ran out, and a job of several days would have failed for good at the third restart."""
        with SessionLocal.begin() as db:
            task = db.get(Task, task_id, with_for_update=True)
            if task and task.status == "running" and task.locked_by == self.worker_id:
                task.status, task.locked_by, task.locked_at = "queued", None, None
                task.attempts, task.available_at = max(0, task.attempts - 1), datetime.now(timezone.utc)
                add_execution_event(db, "task.handed_back", "The platform is restarting; this job goes on from its last finished step", task_id=task.id)

    def _wait_for_the_model(self, task_id: UUID, why: str) -> None:
        """The internet or the model's service is gone. That is no fault of the job: it keeps its state and its tries, and goes on when somebody answers again, tonight or tomorrow.
        Seven of ten failed jobs in three days had only met such a moment (2026-12-26). Whoever asked can stop it like any other job."""
        with SessionLocal.begin() as db:
            task = db.get(Task, task_id, with_for_update=True)
            if task is None:
                return
            task.locked_by = task.locked_at = None
            if task.status == "running":
                said = db.scalar(select(ExecutionEvent.id).where(ExecutionEvent.task_id == task_id, ExecutionEvent.event_type == "task.waiting",
                                                                 ExecutionEvent.created_at > datetime.now(timezone.utc) - timedelta(hours=1)).limit(1))
                task.status, task.attempts, task.error = "queued", max(0, task.attempts - 1), OFFLINE
                task.available_at = datetime.now(timezone.utc) + timedelta(seconds=30)
                if said is None:                               # once in an hour, not every half minute
                    add_execution_event(db, "task.waiting", OFFLINE, task_id=task.id, level="warning", details={"why": why[:500]})
            elif task.status == "cancel_requested":
                task.status, task.finished_at = "cancelled", datetime.now(timezone.utc)
        logger.warning("Task %s waits: %s", task_id, why)

    def take_up_again(self) -> int:
        """Jobs that still stand under this worker's name when it starts were left by the process before it, which ended without handing them back (it was busy, or was
        killed): next in line at once. They used to lie until their lease ran out (2026-12-26). A job that makes its worker die still uses up its tries."""
        with SessionLocal.begin() as db:
            left = list(db.scalars(select(Task).where(Task.status == "running", Task.locked_by == self.worker_id, Task.id.not_in(self.holding))))
            for task in left:
                task.locked_at = datetime.now(timezone.utc) - timedelta(seconds=self.settings.task_lock_timeout_seconds + 1)
        return len(left)

    def claim_one(self) -> UUID | None:
        from agentoodle.overseer.killswitch import is_engaged as _overseer_killed
        if _overseer_killed():
            return None  # Overseer kill switch: claim nothing until the owner clears it
        with SessionLocal.begin() as db:
            settle_merged(db)
        now = datetime.now(timezone.utc)
        with SessionLocal.begin() as db:
            stale_before = now - timedelta(seconds=self.settings.task_lock_timeout_seconds)
            # A cancel that was asked for while its worker died (or before it ever ran) is finished here: no worker
            # holds it any more, so nothing else would ever complete the cancel.
            for orphan in db.scalars(select(Task).where(Task.status == "cancel_requested",
                                                        (Task.locked_at.is_(None)) | (Task.locked_at < stale_before), Task.id.not_in(self.holding))
                                     .limit(50).with_for_update(skip_locked=True)):
                orphan.status, orphan.finished_at, orphan.locked_by, orphan.locked_at = "cancelled", now, None, None
                orphan.error = orphan.error or "Cancelled (the cancel was completed after a worker restart)."
            # Marked as running, held by nobody, and nothing has happened in it for a long time: whoever ran it outside the queue is gone. Nothing would ever have ended it (2026-12-31).
            # One whose last word is that it failed is over at once: four such had stood as running, and the person was told "Still working on" them (2026-12-31).
            own = select(ExecutionEvent).where(ExecutionEvent.task_id == Task.id, ExecutionEvent.event_type.not_in(SAID_OF_IT)).correlate(Task)
            heard = own.with_only_columns(func.max(ExecutionEvent.created_at)).scalar_subquery()
            last = own.with_only_columns(ExecutionEvent.event_type).order_by(ExecutionEvent.created_at.desc()).limit(1).scalar_subquery()
            silent = func.coalesce(heard, Task.created_at)
            for left in db.scalars(select(Task).where(Task.status == "running", Task.locked_at.is_(None), Task.id.not_in(self.holding),
                                                      or_(silent < now - UNHEARD, and_(last == "task.failed", silent < now - timedelta(minutes=2)))).limit(50).with_for_update(skip_locked=True)):
                left.status, left.finished_at, left.error = "failed", now, left.error or "Nobody works on it any more: the program that ran it ended without saying so."
            stale_tasks = list(db.scalars(
                select(Task)
                # Its own jobs are not abandoned: the computer had slept, the lease looked old, and the worker began a job a second time beside the first (2026-12-24).
                .where(Task.status == "running", Task.locked_at.is_not(None), Task.locked_at < stale_before, Task.id.not_in(self.holding))
                .limit(50)
                .with_for_update(skip_locked=True)
            ))
            for stale in stale_tasks:
                stale.locked_by = None
                stale.locked_at = None
                if self._got_further(db, stale.id):
                    stale.attempts = 0          # tries are there for a job that makes its worker die; this one finished steps since it was taken
                if stale.attempts < stale.max_attempts:
                    stale.status = "queued"
                    stale.available_at = now
                    logger.warning("Requeued abandoned task %s after worker lease expiry", stale.id)
                else:
                    stale.status = "failed"
                    stale.finished_at = now
                    stale.error = stale.error or "Worker lease expired; retry limit exhausted"
            # Half of the places stay free for a person: after a start three investigations of the platform itself held all of them, and the
            # job the owner waited for stood in line behind them (2026-12-24).
            own = or_(func.coalesce(Task.trigger_json["type"].as_string(), "") == "overseer", Task.trigger_json["investigation_id"].as_string().is_not(None),
                      func.coalesce(Task.trigger_json["read_only"].as_boolean(), False))        # only what the platform starts for itself is marked so
            busy = db.scalar(select(func.count()).select_from(Task).where(Task.status == "running", own)) or 0
            stmt = (
                select(Task)
                .where(Task.status == "queued", Task.available_at <= now, *([not_(own)] if busy >= max(1, places() // 2) else []))
                # What a person asked for goes first; the platform's own work waits behind it, for an hour at most.
                .order_by(and_(own, Task.created_at > now - timedelta(hours=1)).asc(),
                          Task.created_at.asc())
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            from agentoodle.governance import refused

            while (task := db.scalar(stmt)) is not None and (why := refused(db, task)):      # what the platform gave itself needs a contract that holds, whatever way it came here
                task.status, task.finished_at, task.error = "cancelled", now, f"not started: {why}"
                add_execution_event(db, "task.refused", f"Not started: {why}", task_id=task.id)
                db.flush()
            if not task:
                return None
            task.status = "running"
            task.attempts += 1
            task.locked_by = self.worker_id
            task.locked_at = now
            task.started_at = task.started_at or now
            task.error = None
            add_execution_event(db, "task.claimed", "Worker claimed task from PostgreSQL queue", task_id=task.id, details={"worker_id": self.worker_id, "attempt": task.attempts})
            return task.id

    @staticmethod
    def _got_further(db, task_id: UUID) -> bool:
        taken = select(func.max(ExecutionEvent.created_at)).where(ExecutionEvent.task_id == task_id, ExecutionEvent.event_type == "task.claimed")
        return bool(db.scalar(select(ExecutionCheckpoint.id).where(ExecutionCheckpoint.task_id == task_id, ExecutionCheckpoint.state == "succeeded",
                                                                   ExecutionCheckpoint.finished_at > taken.scalar_subquery()).limit(1)))

    @staticmethod
    def _waiting() -> int:
        """How many of the jobs only wait for a person."""
        from agentoodle.hitl.controller import WAITING

        return sum(n > 0 for n in WAITING.values())

    async def _keep_task_lease(self, task_id: UUID) -> None:
        """Refresh the PostgreSQL worker lease while a long Ollama run is active."""
        interval = max(5, min(60, self.settings.task_lock_timeout_seconds // 3))
        while True:
            await asyncio.sleep(interval)
            try:
                with SessionLocal.begin() as db:
                    task = db.get(Task, task_id)
                    if not task or task.status not in {"running", "blocked"} or task.locked_by != self.worker_id:
                        return
                    task.locked_at = datetime.now(timezone.utc)
            except Exception:
                # A transient heartbeat failure should be logged; a later tick can recover it.
                logger.exception("Could not refresh worker lease for task %s", task_id)

    async def run_integrations(self) -> None:
        """Continuous-sync connections that are due, then extract knowledge from new items (bounded per tick)."""
        from sqlalchemy import select as _select

        from agentoodle.integrations.platform import service as integrations
        from agentoodle.models import IntegrationConnection, IntegrationItem

        with SessionLocal() as db:
            for conn in integrations.due_for_sync(db):
                result = await integrations.sync(db, conn, actor_type="worker", actor=self.worker_id)
                logger.info("Integration %s sync: %s", conn.namespace, result)
            for conn in db.scalars(_select(IntegrationConnection).where(IntegrationConnection.status.not_in(("paused", "disconnected")))):
                pending = db.scalar(_select(IntegrationItem.id).where(IntegrationItem.connection_id == conn.id,
                                                                     IntegrationItem.extracted_at.is_(None)).limit(1))
                if pending:
                    result = await integrations.extract(db, conn, limit=20, actor_type="worker", actor=self.worker_id)
                    logger.info("Integration %s extraction: %s", conn.namespace, result)

    async def _integrations_safe(self) -> None:
        try:
            await self.run_integrations()
        except Exception:
            logger.exception("Integration sync failed")

    async def _drops_safe(self) -> None:
        try:
            from agentoodle.integrations import drops

            with SessionLocal() as db:
                await drops.ask_the_quiet_ones(db)
                drops.look(db)
        except Exception:
            logger.exception("Could not look at what is connected")

    async def _window_safe(self) -> None:
        try:
            from agentoodle.llm import window

            await window.keep_known()
        except Exception:
            logger.exception("Could not measure how much the model reads")

    async def _sync_plugins_safe(self) -> None:
        try:
            changed = await mcp_bridge.sync_installed()
            if any(changed.get(k) for k in ("added", "removed", "started", "stopped")):
                logger.info("Plugin changes applied: %s", changed)
        except Exception:
            logger.exception("Plugin sync failed")
        try:
            from agentoodle.db import SessionLocal
            from agentoodle.integrations.platform import apps

            with SessionLocal() as db:
                apps.adopt(db)
        except Exception:
            logger.exception("Connected apps could not be taken up")
        try:
            from agentoodle.tools.gateway import tool_gateway as _gw
            _gw.refresh_custom_tools()
        except Exception:
            logger.exception("Custom tool refresh failed")
        if getattr(self, "_integration_task", None) is None or self._integration_task.done():
            # Runs beside job processing so a slow extraction never delays queued jobs.
            self._integration_task = asyncio.create_task(self._integrations_safe())

    async def run_claimed(self, task_id: UUID) -> bool:
        logger.info("Claimed task %s", task_id)
        self.holding.add(task_id)
        ended = False
        heartbeat = asyncio.create_task(self._keep_task_lease(task_id))
        try:
            try:
                with SessionLocal() as db:
                    task = db.get(Task, task_id)
                    if not task:
                        return True
                    from agentoodle.observability import span

                    with span("job.run", **{"agentoodle.task_id": str(task_id), "agentoodle.trigger": (task.trigger_json or {}).get("type")}):
                        await execute(db, task)
                logger.info("Completed task %s", task_id)
            except asyncio.CancelledError:
                if not self.stopping:
                    raise
                self._hand_back(task_id)
                logger.info("Handed task %s back", task_id)
            except Paused:
                with SessionLocal.begin() as db:
                    task = db.get(Task, task_id, with_for_update=True)
                    if task:
                        task.locked_by = task.locked_at = None
                        if task.status == "running":       # resumed before it was let go
                            task.status, task.available_at = "queued", datetime.now(timezone.utc)
                logger.info("Task %s is paused", task_id)
            except ModelOffline as exc:
                self._wait_for_the_model(task_id, str(exc))
            except Exception as exc:  # Worker must survive individual failed task runs.
                logger.exception("Task %s failed: %s", task_id, exc)
                with SessionLocal.begin() as db:
                    task = db.get(Task, task_id)
                    if not task:
                        return True
                    task.error = str(exc)[:4000]
                    # A managed DAG job that failed for a non-recoverable reason is not re-queued; a recoverable
                    # one is, and the retry resumes from checkpoints (agents that already succeeded are not re-run).
                    retry = task.attempts < task.max_attempts and getattr(exc, "retryable", True)
                    add_execution_event(db, "task.retrying" if retry else "task.failed", str(exc)[:900], task_id=task.id,
                                        level="warning" if retry else "error",
                                        details={"attempt": task.attempts, "resumes_from_checkpoint": retry and hasattr(exc, "retryable")})
                    task.locked_by = None
                    task.locked_at = None
                    if retry:
                        delay = min(300, 5 * (2 ** max(task.attempts - 1, 0)))
                        task.status = "queued"
                        task.available_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
                    else:
                        task.status = "failed"
                        task.finished_at = datetime.now(timezone.utc)
                        ended = True
            else:
                with SessionLocal.begin() as db:
                    task = db.get(Task, task_id)
                    if task:
                        task.locked_by = None
                        task.locked_at = None
                        ended = task.status in {"completed", "failed", "cancelled"}
                        if ended:
                            withdraw_questions(db, task_id, "the job ended before this was decided.", waited_for_only=True)
                            working_state.clear(task_id, items_too=task.status == "completed")
            return True
        finally:
            from agentoodle.orchestration import desktop_lease

            self.holding.discard(task_id)
            warm.warm_begin(after_a_job=True)
            desktop_lease.release(task_id)
            if ended:
                opened.leave(task_id)                      # what it opened on the screen and nobody needs is closed
            heartbeat.cancel()
            try:
                await heartbeat
            except asyncio.CancelledError:
                pass

    async def run_forever(self) -> None:
        init_db()
        with SessionLocal() as db:
            seed_default_agents(db)
            seed_skills(db)
        self.take_up_again()
        try:
            loaded = await tool_gateway.refresh_external_tools()
            logger.info("Loaded %s external MCP tool(s)", loaded)
        except Exception:
            logger.exception("Could not initialize external MCP tools")
        from agentoodle.llm.ollama_resolve import resolve_ollama

        resolve_ollama(pull=False)  # the API pulls a missing model; the worker only picks the Ollama to use
        logger.info("Worker %s started", self.worker_id)
        last_cleanup = 0.0
        last_plugin_sync = 0.0
        loop = asyncio.get_running_loop()
        _start_loop_watchdog(loop)
        # Several jobs at once: a job waiting for the owner (an approval, a reply) must not stall the whole queue.
        # Desktop control stays one job at a time (orchestration/desktop_lease.py).
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):          # Windows has no such handlers; there a lease that runs out does it
                loop.add_signal_handler(sig, self.stop)
        self.bell = Bell()
        self.bell.listen()
        warm.warm_begin()
        watching = asyncio.create_task(Watcher().run(), name="watcher")
        try:
            while not self.stopping:
                self.running = {t for t in self.running if not t.done()}
                found = False
                if len(self.running) - self._waiting() < places():
                    claimed = self.claim_one()
                    if claimed:
                        self.running.add(job := asyncio.create_task(self.run_claimed(claimed)))
                        job.add_done_callback(lambda _: self.bell.ring())             # its place is free
                        found = True
                if (getattr(self, "_sync_task", None) is None or self._sync_task.done()) and loop.time() - last_plugin_sync > 15:
                    # Plugin sync reconnects MCP servers and can take minutes; it runs beside job claiming so a
                    # queued job is picked up within seconds instead of waiting for the sync to finish.
                    self._sync_task = asyncio.create_task(self._sync_plugins_safe())
                    last_plugin_sync = loop.time()
                if loop.time() - last_cleanup > 60:
                    with SessionLocal.begin() as db:
                        lifecycle_manager.clean_up(db)
                    with contextlib.suppress(Exception):
                        from agentoodle.jobs import space

                        with SessionLocal() as db:
                            space.tell(db)
                    if getattr(self, "_drops_task", None) is None or self._drops_task.done():
                        self._drops_task = asyncio.create_task(self._drops_safe())
                    if getattr(self, "_window_task", None) is None or self._window_task.done():
                        self._window_task = asyncio.create_task(self._window_safe())
                    last_cleanup = loop.time()
                if not found:
                    await self.bell.wait(self.settings.worker_poll_seconds)
            if self.running:
                await asyncio.wait(self.running, timeout=7)          # Docker waits ten seconds
        finally:
            watching.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watching
            await mcp_bridge.close()


def _start_loop_watchdog(loop: asyncio.AbstractEventLoop, stall_seconds: float = 0.3) -> None:
    """Log what blocks the worker's event loop. A blocked loop stops the worker from claiming queued jobs (jobs waited
    2-7 minutes in the queue): the stack of the blocking code is logged so the cause is visible, not guessed. Until 2026-12-26 only from five seconds on: a walk through a folder
    that held up everybody for four seconds before each program was never named. Each place is named once in ten minutes."""
    import sys
    import threading
    import time
    import traceback

    beat = {"t": time.monotonic()}

    def tick():
        beat["t"] = time.monotonic()
        loop.call_later(0.05, tick)

    loop.call_soon_threadsafe(tick)
    main_id = threading.get_ident()

    def watch():
        named: dict[str, float] = {}
        while True:
            time.sleep(0.1)
            lag = time.monotonic() - beat["t"]
            if lag > stall_seconds:
                frame = sys._current_frames().get(main_id)
                lines = traceback.extract_stack(frame) if frame else []       # our own code and what it called last: the library's own way down says nothing
                own = next((f"{x.filename}:{x.name}" for x in reversed(lines) if "agentoodle" in x.filename), "")
                if time.monotonic() - named.get(own, -600.0) < 600:
                    continue
                named[own] = time.monotonic()
                stack = "".join(traceback.format_list([x for x in lines if "agentoodle" in x.filename] + lines[-1:])) or "(no frame)"
                logger.warning("Worker event loop blocked for %.1fs; blocking code:\n%s", lag, stack)

    threading.Thread(target=watch, name="loop-watchdog", daemon=True).start()


def run() -> None:
    asyncio.run(TaskWorker().run_forever())


if __name__ == "__main__":
    run()
