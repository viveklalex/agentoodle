"""Everyday requests, one at a time, each sent as the chat page sends it, and what each needed.

    python benchmarks/run_everyday.py --tasks <folder with NN_name.txt> [--layout make.py] [--only 07 10] [--out results/everyday.json]

Nobody helps and nothing is approved here: a job that asks the person waits until --patience seconds are over and is then stopped.
Whether an answer is right is not judged here; the answers and the files are kept for whoever looks at them.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

API = "http://localhost:8001/api/v1"


def q(sql: str) -> str:
    return subprocess.run(["docker", "exec", "agentoodle-db", "psql", "-U", "agentoodle", "-d", "agentoodle", "-At", "-F", "|", "-c", sql],
                          capture_output=True, text=True, encoding="utf-8").stdout.strip()


def post(path: str, body: dict) -> dict:
    ask = urllib.request.Request(API + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(ask, timeout=1800))


def cost(task: str) -> dict:
    line = q("select count(*) filter (where event_type='llm.response'), coalesce(sum((details->>'prompt_tokens')::numeric) filter (where event_type='llm.response'),0), "
             "count(*) filter (where event_type='tool.completed'), count(*) filter (where event_type='tool.failed'), count(*) filter (where event_type='tool.failed' and "
             "(details->>'result_preview' like '%\"not_run\"%' or details->>'result_preview' like '%\"blocked_by\"%')), count(*) filter (where event_type='hitl.requested') "
             f"from execution_events where task_id='{task}'").split("|")
    return dict(zip(("model_calls", "prompt_tokens", "tools_ok", "tools_failed", "of_these_refused", "asked_the_person"), (int(float(x)) for x in line)))


def one(prompt: str, zone: str, patience: int) -> dict:
    t0 = time.time()
    try:
        task = post("/chat", {"prompt": prompt, "timezone": zone, "retain_memory": False})["task"]["id"]
    except Exception as exc:  # noqa: BLE001 - noted, the next one goes on
        return {"state": "error", "error": repr(exc)[:300], "seconds": round(time.time() - t0)}
    while (state := q(f"select status from tasks where id='{task}'")) in {"queued", "running", "pending", "retrying", "planning"}:
        if time.time() - t0 > patience:
            post(f"/tasks/{task}/stop", {})
            state = "stopped: patience over"
            time.sleep(10)
            break
        time.sleep(2)
    answer = q(f"select coalesce(result->>'final_output', error, '') from tasks where id='{task}'")
    return {"state": state, "seconds": round(time.time() - t0), "task": task, **cost(task), "answer": answer}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--tasks", required=True)
    p.add_argument("--layout", help="a program that lays the test files out anew before every run")
    p.add_argument("--only", nargs="*", default=[])
    p.add_argument("--zone", default="Asia/Kolkata")
    p.add_argument("--patience", type=int, default=1500)
    p.add_argument("--out", default="benchmarks/results/everyday.json")
    a = p.parse_args()
    todo = {f.stem: f.read_text(encoding="utf-8") for f in sorted(Path(a.tasks).glob("[0-9]*.txt"))}
    if a.only:
        todo = {k: v for k, v in todo.items() if any(k.startswith(o) for o in a.only)}
    out = Path(a.out)
    kept = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    for name, prompt in todo.items():
        if a.layout:
            subprocess.run([sys.executable, a.layout], check=True, stdout=subprocess.DEVNULL, cwd=Path(a.layout).parent)
        row = kept[name] = one(prompt, a.zone, a.patience)
        out.write_text(json.dumps(kept, indent=1, ensure_ascii=False), encoding="utf-8")
        print(name, {k: v for k, v in row.items() if k not in {"answer", "task"}}, flush=True)


if __name__ == "__main__":
    main()
