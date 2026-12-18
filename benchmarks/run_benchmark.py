"""Run the whole capability benchmark unattended through Agentoodle's chat API, then score it.

Every case is sent as a chat message (exactly what the chat page sends), so each one appears in the Agentoodle chat
history and its job in Executions/Deliveries — you can watch or review everything in the UI. Cases run one at a time:
the next is sent only after the previous chat reply and its job are finished (or waiting for your approval longer than
--approval-wait). Progress is saved after every case, so a stopped run continues where it left off.

    python benchmarks/run_benchmark.py                 # run (or continue) and score
    python benchmarks/run_benchmark.py --fresh         # start a new run from the first case
    python benchmarks/run_benchmark.py --only F1 F4    # run selected cases

Needs only the Python standard library. Writes benchmarks/results/run-state.json, run.log and the scorecard.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from cases import CASES  # noqa: E402

RESULTS = HERE / "results"
STATE = RESULTS / "run-state.json"
LOG = RESULTS / "run.log"
DONE = {"completed", "failed", "cancelled", "stopped", "needs_configuration", "scheduled", "rejected"}


def log(text: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  {text}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def call(api: str, path: str, body: dict | None = None, timeout: float = 60):
    req = urllib.request.Request(api + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"}, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "null")


def wait_for_api(api: str) -> None:
    while True:
        try:
            call(api, "/api/v1/tasks?limit=1", timeout=15)
            return
        except Exception as exc:  # noqa: BLE001 — Agentoodle restarting or not up yet
            log(f"waiting for Agentoodle at {api}: {exc}")
            time.sleep(30)


def wait_idle(api: str, approval_wait_min: float, max_min: float = 90) -> str:
    """Wait until the newest job is finished. A job waiting for approval is given approval_wait_min, then left."""
    start, waiting_since = time.time(), None
    while time.time() - start < max_min * 60:
        try:
            tasks = call(api, "/api/v1/tasks?limit=1")
        except Exception as exc:  # noqa: BLE001
            log(f"  (API not answering: {exc}; retrying)")
            time.sleep(30)
            continue
        if not tasks or tasks[0]["status"] in DONE:
            return tasks[0]["status"] if tasks else "none"
        if tasks[0]["status"] == "awaiting_approval" or _pending(api, tasks[0]["id"]):
            waiting_since = waiting_since or time.time()
            if time.time() - waiting_since > approval_wait_min * 60:
                return "awaiting_approval"
        time.sleep(15)
    return "timeout"


def _pending(api: str, task_id: str) -> bool:
    try:
        return any(a.get("task_id") == task_id for a in call(api, "/api/v1/approvals?status=pending&limit=200"))
    except Exception:  # noqa: BLE001
        return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:8001")
    ap.add_argument("--folder", default=str(Path.home() / "Documents" / "agentoodle-benchmark"))
    ap.add_argument("--approval-wait", type=float, default=40, help="minutes a job may wait for your approval")
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--only", nargs="*")
    args = ap.parse_args()
    RESULTS.mkdir(parents=True, exist_ok=True)

    state = {} if args.fresh or not STATE.exists() else json.loads(STATE.read_text(encoding="utf-8"))
    state.setdefault("started", datetime.now(timezone.utc).isoformat())
    state.setdefault("done", {})
    state.setdefault("sessions", {})
    log(f"benchmark run (started {state['started']}); {len(state['done'])} of {len(CASES)} cases already done")

    wait_for_api(args.api)
    log("waiting for any running job to finish first")
    wait_idle(args.api, args.approval_wait)

    for case in CASES:
        cid = case["id"]
        if args.only and cid not in args.only:
            continue
        if cid in state["done"] and not args.only:
            continue
        prompt = case["prompt"].replace("{F}", args.folder)
        group = case.get("session")
        body = {"prompt": prompt, "timezone": "Asia/Kolkata"}
        if group and state["sessions"].get(group):
            body["session_id"] = state["sessions"][group]
        log(f"{cid}: {prompt[:90]}")
        sent = datetime.now(timezone.utc).isoformat()
        try:
            before = (call(args.api, "/api/v1/tasks?limit=1") or [{}])[0].get("id")
            reply = call(args.api, "/api/v1/chat", body, timeout=1800)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            log(f"  {cid} chat call failed: {exc}; it will be retried on the next run")
            wait_for_api(args.api)
            continue
        if group and reply.get("session_id"):
            state["sessions"][group] = reply["session_id"]
        latest = (call(args.api, "/api/v1/tasks?limit=1") or [{}])[0]
        job = latest.get("id") if latest.get("id") != before else None
        status = wait_idle(args.api, args.approval_wait) if job else "answered"
        state["done"][cid] = {"sent": sent, "finished": datetime.now(timezone.utc).isoformat(), "job": job,
                              "status": status, "kind": reply.get("kind")}
        STATE.write_text(json.dumps(state, indent=2), encoding="utf-8")
        log(f"  {cid} -> {status}{' (job ' + job[:8] + ')' if job else ''}")

    log("all cases sent; scoring")
    subprocess.run([sys.executable, str(HERE / "score.py"), "--api", args.api, "--since", state["started"][:19],
                    "--folder", args.folder], check=False)
    log("benchmark finished — scorecard in benchmarks/results/")


if __name__ == "__main__":
    main()
