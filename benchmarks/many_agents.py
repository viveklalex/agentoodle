"""How many agents the platform carries, measured without a model: whatever time is left is the platform's own.

A database of its own is made for it and thrown away afterwards; the answers of the model are made up, the loop, the gate, the queue, the worker and PostgreSQL are the real ones.

    docker exec -i -w /app agentoodle-worker python - helpers 1000 < benchmarks/many_agents.py       one job that gives work to 1,000 helpers
    ... jobs 500          500 jobs in the queue, one in ten fails the first time, one in fifty always
    ... restart 200       the worker is stopped in the middle; what was done is not done again
"""
import asyncio
import json
import os
import sys
import time
import uuid

WHAT, N, THINK = sys.argv[1], int(sys.argv[2]), float(sys.argv[3]) if len(sys.argv) > 3 else 0.0
LIVE = os.environ["DATABASE_URL"]
OWN = LIVE.rsplit("/", 1)[0] + "/agentoodle_measure"
os.environ.update(DATABASE_URL=OWN, ETHICS_REVIEW="off", OLLAMA_BASE_URL="http://127.0.0.1:9", LLAMACPP_URL="http://127.0.0.1:9", nvidia_llm_key="", EMBED_MODEL="none", DESKTOP_HOST_URL="", MCP_SERVERS_JSON="",
                  AGENTOODLE_MEMORY_DIR="/tmp/measure_memory", LOG_LEVEL="ERROR", WORKSPACE_DIR="/tmp/measure_workspace")
import logging  # noqa: E402

logging.disable(logging.WARNING)
from sqlalchemy import create_engine, func, select, text  # noqa: E402


def database(make: bool) -> None:
    with create_engine(LIVE, isolation_level="AUTOCOMMIT").connect() as c:
        c.execute(text("DROP DATABASE IF EXISTS agentoodle_measure WITH (FORCE)"))
        if make:
            c.execute(text("CREATE DATABASE agentoodle_measure"))


database(True)
try:
    from agentoodle import capacity  # noqa: E402
    from agentoodle.core import MODE, known, loop, reflex  # noqa: E402
    from agentoodle.db import SessionLocal, init_db  # noqa: E402
    from agentoodle.hitl import supervisor  # noqa: E402
    from agentoodle.models import ExecutionEvent, Task  # noqa: E402
    from agentoodle.services.agents import seed_default_agents  # noqa: E402
    from agentoodle.tools.gateway import tool_gateway  # noqa: E402
    from agentoodle.worker import TaskWorker  # noqa: E402

    COUNT = {"calls": 0, "tools": 0, "at_once": 0, "most": 0}
    FAILED: set[str] = set()

    class Model:
        """Every agent takes three steps: it makes notes, uses a tool, answers."""
        def __init__(self, *_a, **_k): ...

        async def chat(self, messages, model=None, tools=None, **_):
            first = str(messages[0]["content"])
            if first in (reflex.STEP, reflex.DONE, known.ALWAYS, known.SAME):
                return {"content": "{}"}
            if first.startswith(loop.READER):
                return {"content": "It fits.\nFAULTS: none"}
            COUNT["calls"] += 1
            COUNT["at_once"] += 1
            COUNT["most"] = max(COUNT["most"], COUNT["at_once"])
            try:
                await asyncio.sleep(THINK)
            finally:
                COUNT["at_once"] -= 1
            asked = next(str(m["content"]) for m in messages if m["role"] == "user")
            done = sum(m["role"] == "tool" for m in messages)
            if "MANAGER" in asked:
                return {"content": f"All {N} are in."} if done else {"content": "", "tool_calls": [{"function": {"name": "helpers", "arguments": {"tasks": [{"name": f"H{i}", "task": f"part {i}"} for i in range(N)]}}}]}
            if "ALWAYS FAILS" in asked:
                raise loop.Failed("made to fail", retryable=False)
            if "FAILS ONCE" in asked and asked not in FAILED:
                FAILED.add(asked)
                raise loop.Failed("made to fail once", retryable=True)
            if done < 2:
                name, given = ("notes", {"text": f"step {done}: {asked[:40]}"}) if done == 0 else ("memory", {"action": "search", "query": asked[:40]})
                return {"content": "", "tool_calls": [{"function": {"name": name, "arguments": given}}]}
            return {"content": f"Done: {asked[:60]}"}

        async def supports_vision(self, _):
            return False

    async def fine(*_a, **_k):
        return True, "fine"

    supervisor.judged = fine
    loop.OllamaClient = Model
    init_db()
    with SessionLocal() as db:
        seed_default_agents(db)
        db.commit()

    def add(prompts):
        with SessionLocal.begin() as db:
            db.add_all([Task(prompt=p, execution_mode=MODE, status="queued", retain_memory=False, max_attempts=3) for p in prompts])

    def standing():
        with SessionLocal() as db:
            return dict(db.execute(select(Task.status, func.count()).group_by(Task.status)).all())

    async def work(until):
        """The worker's own way to take jobs, without what it does beside them."""
        w = TaskWorker()
        w.worker_id = f"measure-{uuid.uuid4().hex[:6]}"
        running, claims = set(), []
        while not until():
            running = {t for t in running if not t.done()}
            began, got = time.perf_counter(), None
            from agentoodle.worker import places

            if len(running) < places():
                got = w.claim_one()
                claims.append(time.perf_counter() - began)
            if got:
                running.add(asyncio.create_task(w.run_claimed(got)))
                await asyncio.sleep(0)
            elif running:
                await asyncio.wait(running, timeout=0.25, return_when=asyncio.FIRST_COMPLETED)      # as the worker does: a place that gets free, or a look now and then
            else:
                await asyncio.sleep(0.05)
        return w, running, sorted(claims)

    def told(began, agents, more=""):
        import psutil

        took = time.perf_counter() - began
        print(json.dumps({"what": WHAT, "agents": agents, "model_seconds_per_call": THINK, "seconds": round(took, 2), "agents_per_minute": round(agents / took * 60), "own_ms_per_agent": round(took / agents * 1000, 1),
                          "model_calls": COUNT["calls"], "most_at_once": COUNT["most"], "places": capacity.snapshot(fresh=True)["parallel"], "limited_by": capacity.snapshot()["limited_by"],
                          "memory_mb": round(psutil.Process().memory_info().rss / 2**20), "jobs": standing(), **(more or {})}), flush=True)

    if WHAT == "helpers":
        add(["MANAGER: give it to all of them"])
        started = time.perf_counter()
        asyncio.run(work(lambda: not set(standing()) - {"completed", "failed"}))
        with SessionLocal() as db:
            ended = dict(db.execute(select(ExecutionEvent.event_type, func.count()).where(ExecutionEvent.event_type.in_(("agent.completed", "agent.failed"))).group_by(ExecutionEvent.event_type)).all())
        told(started, N, {"helpers": ended})
    elif WHAT == "jobs":
        add([f"job {i}" + (" ALWAYS FAILS" if i % 50 == 7 else " FAILS ONCE" if i % 10 == 3 else "") for i in range(N)])
        started = time.perf_counter()
        from agentoodle import worker as worker_module
        w, _, claims = asyncio.run(work(lambda: not set(standing()) - {"completed", "failed"}))
        told(started, N, {"claim_ms_median": round(claims[len(claims) // 2] * 1000, 1), "claim_ms_p95": round(claims[int(len(claims) * .95)] * 1000, 1)})
    elif WHAT == "restart":
        add(["MANAGER: give it to all of them"])
        started = time.perf_counter()

        def done():
            with SessionLocal() as db:
                return db.scalar(select(func.count()).where(ExecutionEvent.event_type == "agent.completed")) or 0

        async def twice():
            w, running, _ = await work(lambda: done() >= N // 2)
            before = COUNT["calls"]
            w.stopping = True
            for r in running:
                r.cancel()
            await asyncio.gather(*running, return_exceptions=True)
            half, again = done(), time.perf_counter()
            await work(lambda: not set(standing()) - {"completed", "failed"})
            return before, half, time.perf_counter() - again

        before, half, rest = asyncio.run(twice())
        told(started, N, {"done_before_the_stop": half, "calls_before": before, "calls_after": COUNT["calls"] - before, "calls_without_a_stop": 3 * N + 2, "seconds_after": round(rest, 2)})
finally:
    database(False)
