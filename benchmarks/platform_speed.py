"""How fast the platform itself is, without the language model.

    python benchmarks/platform_speed.py                      measure and print
    python benchmarks/platform_speed.py --save now.json      and keep it
    python benchmarks/platform_speed.py --against then.json  and compare with an earlier measurement

It only reads: every page of the API that can be asked without an id, and, inside the gateway container, what an agent's step is made of (memory, embeddings, a program,
how long a job waits for a worker). Nothing is started, sent or changed.
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request

INSIDE = r'''
import asyncio, json, logging, os, time
logging.disable(logging.CRITICAL)
from pathlib import Path
from sqlalchemy import event, text
out = {}
def took(name, work, times=3):
    best = []
    for _ in range(times):
        t = time.perf_counter()
        try:
            work()
        except Exception as exc:
            out[name] = None; out[name + " (failed)"] = type(exc).__name__
            return
        best.append(time.perf_counter() - t)
    out[name] = round(sorted(best)[len(best) // 2], 3)
from agentoodle.db import SessionLocal, engine
from agentoodle.llm import embeddings
def with_db(work):
    def run():
        with SessionLocal() as db:
            work(db); db.rollback()
    return run
took("database: one question", with_db(lambda db: db.execute(text("select 1"))), 9)
n = iter(range(10**6))
took("one text to a vector", lambda: embeddings.embed_many([f"laptop price {time.time()} {next(n)}"]) or 1 / 0)
from agentoodle.memory.work_graph import search_work
from agentoodle.cognition import memory, histories
took("search in earlier work", with_db(lambda db: search_work(db, "laptop price comparison")))
took("search in the person's world", with_db(lambda db: memory.recall(db, "resume")))
took("search in old chats", with_db(lambda db: histories.search(db, "laptop price")))
from agentoodle.mcp_servers import python_sandbox as box
place = Path(os.environ.get("PYTHON_SANDBOX_DIR", "/app/.python-sandbox"))
if place.exists():
    server = box.build_server(Path(os.environ.get("WORKSPACE_DIR", "/app/workspace")), place, "")
    took("a one-line Python program", lambda: asyncio.run(server.call_tool("run_python", {"code": "print(1+1)"})))
with SessionLocal() as db:
    row = db.execute(text("select percentile_cont(0.5) within group (order by extract(epoch from started_at-created_at)), percentile_cont(0.5) within group (order by extract(epoch from finished_at-started_at)), count(*) "
                          "from (select * from tasks where status='completed' and started_at is not null and schedule_id is null order by created_at desc limit 20) t")).one()
    out["a job waits for a worker (last 20, middle)"], out["a job from start to end (last 20, middle, with the model)"] = (round(float(x), 3) if x is not None else None for x in row[:2])
    first = db.execute(text("select percentile_cont(0.5) within group (order by (details->>'prompt_tokens')::float) from (select distinct on (task_id) task_id, details from execution_events "
                            "where event_type='llm.response' and created_at > now() - interval '1 day' order by task_id, created_at) t join (select id from tasks order by created_at desc limit 20) j on j.id = t.task_id")).scalar()
    out["tokens in the first question of a job (last 20, middle)"] = first
    # What stands above is measured alone and warm. This is what agents really waited, taken from their logs.
    asked = {}
    for task, kind, tool, at in db.execute(text("select task_id, event_type, details->>'tool', created_at from execution_events where event_type in ('tool.started','tool.completed') "
                                                "and details->>'tool' in ('work_memory_search','world_recall','history_search') and created_at > now() - interval '2 days' order by created_at")):
        begun = asked.setdefault(tool, ([], {}))
        if kind == "tool.started":
            begun[1].setdefault(task, []).append(at)
        elif begun[1].get(task):
            begun[0].append((at - begun[1][task].pop(0)).total_seconds())
    for tool, (waits, _) in asked.items():
        if waits := waits[-10:]:
            out[f"{tool} in real jobs (last {len(waits)}, middle / longest)"] = f"{sorted(waits)[len(waits) // 2]:.1f} / {max(waits):.1f}"
print("RESULT" + json.dumps(out))
'''


def pages(base: str) -> dict[str, float]:
    spec = json.load(urllib.request.urlopen(base + "/openapi.json", timeout=30))
    out: dict[str, float] = {}
    for path, how in sorted(spec["paths"].items()):
        if "get" not in how or "{" in path or "stream" in path or any(p.get("required") for p in how["get"].get("parameters") or []):
            continue
        times = []
        for _ in range(2):
            t = time.perf_counter()
            try:
                with urllib.request.urlopen(base + path, timeout=15) as r:
                    if "event-stream" in (r.headers.get("Content-Type") or ""):      # it never ends: that it begins is what counts
                        r.readline()
                    else:
                        r.read()
            except urllib.error.HTTPError:
                pass                                     # needs the owner's sign-in: that answer takes its time as well
            except OSError:
                pass                                     # too long: the limit is what is written down
            times.append(time.perf_counter() - t)
        out[path] = round(min(times), 3)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base", default="http://127.0.0.1:8001")
    ap.add_argument("--container", default="agentoodle-gateway")
    ap.add_argument("--save")
    ap.add_argument("--against")
    args = ap.parse_args()
    ran = subprocess.run(["docker", "exec", "-i", args.container, "python", "-"], input=INSIDE, capture_output=True, text=True, encoding="utf-8", timeout=300)
    line = next((x for x in ran.stdout.splitlines() if x.startswith("RESULT")), None)
    if line is None:
        sys.exit(f"The measurement inside {args.container} did not work:\n{ran.stderr[-2000:]}")
    now = {"at": time.strftime("%Y-%m-%d %H:%M"), "steps": json.loads(line[6:]), "pages": pages(args.base)}
    then = json.load(open(args.against, encoding="utf-8")) if args.against else {"steps": {}, "pages": {}}
    for name, value in now["steps"].items():
        print(f"{value!s:>10}  {name}" + (f"   (was {then['steps'][name]})" if name in then["steps"] else ""))
    took = sorted(now["pages"].items(), key=lambda x: -x[1])
    print(f"\n{len(took)} pages: middle {statistics.median(v for _, v in took):.3f} s, mean {statistics.mean(v for _, v in took):.3f} s. The slowest:")
    for path, value in took[:10]:
        print(f"{value:10.3f}  {path}" + (f"   (was {then['pages'][path]})" if path in then["pages"] else ""))
    if args.save:
        json.dump(now, open(args.save, "w", encoding="utf-8"), indent=1)


if __name__ == "__main__":
    main()
