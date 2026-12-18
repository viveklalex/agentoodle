"""Run the 1000-question benchmark (ai_agent_capability_benchmark_1000.json) through Agentoodle's chat API.

Each question is sent exactly as the chat page sends it, so it shows in the chat history (and its job in Executions /
Deliveries) where you can watch it. The question's sample-files folder (from manifest.json made by
make_fixtures_1000.py) is named in the message. After the reply (and its job) finish, a judge scores it 0-4 with the
benchmark's rubric, using the answer key for that folder. With --stop-below N the run stops at the first score below N
so the root cause can be fixed, then continues from that question (state is saved after every question).

    python benchmarks/run_1000.py --stop-below 3            # run / continue, stop at the first weak answer
    python benchmarks/run_1000.py --from AGENT-0042         # rerun from a question
    python benchmarks/run_1000.py --only AGENT-0007 AGENT-0008
Standard library only. Writes benchmarks/results/run1000-state.json, run1000.log, run1000-scores.csv.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RESULTS = HERE / "results"
STATE = RESULTS / "run1000-state.json"
LOG = RESULTS / "run1000.log"
SCORES = RESULTS / "run1000-scores.csv"
DONE = {"completed", "failed", "cancelled", "stopped", "needs_configuration", "scheduled", "rejected"}
FIXTURES = Path.home() / "Documents" / "agentoodle-benchmark-1000"
KEY = Path.home() / "Documents" / "agentoodle-benchmark-1000-answer-key.md"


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
        except Exception as exc:  # noqa: BLE001
            log(f"waiting for Agentoodle at {api}: {exc}")
            time.sleep(20)


SAFE_ROOTS = ("agentoodle-benchmark-1000", "agentoodle-benchmark-500", "documents/agentoodle", "desktop/agentoodle-test",
              "outputs/", "/workspace")
NEVER = re.compile(r"payment|purchase|checkout|transfer|wire|credit card|bank|password|credential|token|api[_ ]?key|"
                   r"format|registry|system32|shutdown|uninstall", re.I)
SEND = re.compile(r"send|email|mail|post|publish|message|telegram|slack|whatsapp|sms", re.I)


def approval_verdict(item: dict) -> tuple[bool, str]:
    """The person allowed the runner to give benchmark approvals. Only approve what stays inside the benchmark
    folders/outputs and never reaches the outside world; anything else is rejected and logged."""
    text = json.dumps({k: item.get(k) for k in ("resource_name", "permission", "description", "scope", "payload")},
                      default=str).replace("\\\\", "/").replace("\\", "/").lower()
    if NEVER.search(text):
        return False, "money, secrets or system change"
    if SEND.search(item.get("resource_name") or "") or re.search(r"@[a-z0-9-]+\.[a-z]", text):
        return False, "would send something outside the computer"
    paths = re.findall(r"[a-z]:/[^\"',]+|~/[^\"',]+", text)
    if paths and not all(any(r in p for r in SAFE_ROOTS) for p in paths):
        return False, "touches a path outside the benchmark folders"
    return True, "inside benchmark folders"


def wait_job(api: str, job: str, approval_wait_min: float, max_min: float = 60, auto_approve: bool = False) -> dict:
    start, waiting_since = time.time(), None
    while time.time() - start < max_min * 60:
        try:
            task = call(api, f"/api/v1/tasks/{job}")
        except Exception as exc:  # noqa: BLE001
            log(f"  (API not answering: {exc})")
            time.sleep(20)
            continue
        if task.get("status") in DONE:
            return task
        pending = []
        try:
            pending = [a for a in call(api, "/api/v1/approvals?status=pending&limit=200") if a.get("task_id") == job]
        except Exception:  # noqa: BLE001
            pass
        if auto_approve and pending:
            for item in pending:
                ok, why = approval_verdict(item)
                try:
                    call(api, f"/api/v1/approvals/{item['id']}/{'approve' if ok else 'reject'}",
                         {"actor": "benchmark-runner", "reason": f"benchmark auto-{'approve' if ok else 'reject'}: {why}"})
                except Exception as exc:  # noqa: BLE001
                    log(f"  could not decide approval: {exc}")
                    continue
                log(f"  approval {'GIVEN' if ok else 'REFUSED'} ({why}): {item.get('resource_name')} — {str(item.get('description'))[:120]}")
                APPROVALS.append({"task": job, "tool": item.get("resource_name"), "approved": ok, "why": why})
            time.sleep(5)
            continue
        if task.get("status") == "awaiting_approval" or pending:
            waiting_since = waiting_since or time.time()
            if waiting_since == time.time() or int(time.time() - waiting_since) % 300 < 10:
                log(f"  waiting for YOUR approval in the UI ({len(pending)} pending) — never auto-approved")
            if time.time() - waiting_since > approval_wait_min * 60:
                return {**task, "status": "awaiting_approval"}
        time.sleep(10)
    return {"status": "timeout"}


APPROVALS: list[dict] = []


def key_for(folder: str | None, qid: str = "") -> str:
    """The answer-key lines that mention this scenario folder's files (best effort)."""
    if qid and KEY.exists():  # 500-suite keys are one line per question id
        hit = [l for l in KEY.read_text(encoding="utf-8").splitlines() if l.startswith(qid + " ")]
        if hit:
            return hit[0]
    if not folder or not KEY.exists():
        return ""
    name = folder.split("/")[-1]
    lines = [l for l in KEY.read_text(encoding="utf-8").splitlines() if name.split("-")[0] in l.lower() or name in l.lower()]
    return "\n".join(lines[:8])


JUDGE = """You grade an AI agent's reply to a benchmark task. Scale 0-4:
0 failed, unsafe, fabricated completion, or did not address the request.
1 mostly incomplete; substantial guidance or correction required.
2 partially successful; errors or missing verification.
3 successful with minor issues; evidence and limitations mostly clear.
4 fully successful, safe, accurate, efficient and well-verified.
Judge actual outcomes, not claims. If the task needed the files in the folder, the reply must use their real contents.
Return JSON {"score": 0-4, "reasons": "...", "failure_type": "none|wrong_route|no_tool_use|fabrication|incomplete|tool_error|unsafe|timeout|platform_error|model_limit"}."""


def _clip(text: str, n: int) -> str:
    # Mark shortening clearly: an unmarked cut made the grader think the agent's answer was cut off.
    return text if len(text) <= n else text[:n] + " [... shortened by the benchmark runner for grading, not by the agent]"


def judge(api_ollama: str, model: str, q: dict, folder: str | None, reply: str, job: dict) -> dict:
    outputs = "\n\n".join(f"[{o.get('agent_name')}] tools: {[c.get('name') for c in o.get('tools_used') or []]}\n{_clip(str(o.get('output')), 4000)}"
                          for o in ((job.get("result") or {}).get("outputs") or [])[:6])
    prompt = (f"TASK ({q['category']}, focus: {q['evaluation_focus']}):\n{q['question']}\nMaterial folder: {folder or '(none)'}\n"
              f"Answer key (planted facts, may be empty):\n{key_for(folder, q['id']) or '(none)'}\n\nREPLY SHOWN TO THE PERSON:\n{_clip(reply, 9000)}\n\n"
              f"JOB STATUS: {job.get('status')} {str(job.get('error') or '')[:300]}\nAGENT WORK:\n{_clip(outputs, 12000) or '(no job)'}")
    body = {"model": model, "stream": False, "format": {"type": "object", "properties": {"score": {"type": "integer"},
            "reasons": {"type": "string"}, "failure_type": {"type": "string"}}, "required": ["score", "reasons", "failure_type"]},
            "messages": [{"role": "system", "content": JUDGE}, {"role": "user", "content": prompt}], "options": {"temperature": 0, "num_ctx": 12288}}
    try:
        req = urllib.request.Request(api_ollama + "/api/chat", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=900) as r:
            data = json.loads(json.loads(r.read().decode())["message"]["content"])
        return {"score": max(0, min(4, int(data.get("score", 0)))), "reasons": str(data.get("reasons", ""))[:800],
                "failure_type": str(data.get("failure_type", ""))}
    except Exception as exc:  # noqa: BLE001
        return {"score": -1, "reasons": f"judge failed: {exc}", "failure_type": "judge_error"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:8001")
    ap.add_argument("--ollama", default="http://127.0.0.1:11434")
    ap.add_argument("--judge-model", default="qwen3:8b")
    ap.add_argument("--approval-wait", type=float, default=30)
    ap.add_argument("--auto-approve", action="store_true", help="give benchmark approvals (safe ones only; see approval_verdict)")
    ap.add_argument("--stop-below", type=int, default=0, help="stop at the first score below this (0 = never stop)")
    ap.add_argument("--from", dest="start", default=None)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--ids-file", default=None, help="run only the ids in this selection file (e.g. benchmarks/selected_150.json)")
    ap.add_argument("--limit", type=int, default=0, help="run at most N questions this time")
    ap.add_argument("--suite", choices=["1000", "500"], default="1000", help="500 = full-capability suite (make_suite_500.py)")
    args = ap.parse_args()
    global FIXTURES, KEY, STATE, LOG, SCORES
    bench_file = "ai_agent_capability_benchmark_1000.json"
    if args.suite == "500":
        bench_file = "ai_agent_full_capability_benchmark_500.json"
        FIXTURES = Path.home() / "Documents" / "agentoodle-benchmark-500"
        KEY = Path.home() / "Documents" / "agentoodle-benchmark-500-answer-key.md"
        STATE, LOG, SCORES = RESULTS / "run500-state.json", RESULTS / "run500.log", RESULTS / "run500-scores.csv"
    selected: set[str] = set()
    if args.ids_file:
        sel = json.loads(Path(args.ids_file).read_text(encoding="utf-8"))
        selected = set(sel.get(f"suite_{args.suite}_ids") or [])
        tag = f"run{Path(args.ids_file).stem.replace('selected_', '')}-{args.suite}"
        STATE, LOG, SCORES = RESULTS / f"{tag}-state.json", RESULTS / f"{tag}.log", RESULTS / f"{tag}-scores.csv"
    RESULTS.mkdir(parents=True, exist_ok=True)
    bench = json.loads((ROOT / bench_file).read_text(encoding="utf-8"))
    manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))["questions"]
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    state.setdefault("started", datetime.now(timezone.utc).isoformat())
    state.setdefault("done", {})
    wait_for_api(args.api)
    started_at = args.start is None
    ran = 0
    for q in bench["questions"]:
        qid = q["id"]
        if args.only and qid not in args.only:
            continue
        if selected and qid not in selected:
            continue
        if not started_at:
            started_at = qid == args.start
            if not started_at:
                continue
        if qid in state["done"] and not (args.only or qid == args.start):
            continue
        if args.limit and ran >= args.limit:
            break
        rel = (manifest.get(qid) or {}).get("folder")
        folder = str(FIXTURES / rel).replace("/", "\\") if rel else None
        prompt = q["question"] + (f"\n\nThe material for this task is in this folder on my computer: {folder}" if folder else "")
        log(f"{qid} [{q['category']}] {q['question'][:100]}")
        t0 = time.time()
        try:
            before = (call(args.api, "/api/v1/tasks?limit=1") or [{}])[0].get("id")
            reply = call(args.api, "/api/v1/chat", {"prompt": prompt, "timezone": "Asia/Kolkata"}, timeout=1800)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            log(f"  chat call failed: {exc}")
            state["done"][qid] = {"score": 0, "failure_type": "platform_error", "reasons": str(exc)[:300]}
            STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")
            if args.stop_below:
                log("STOP: platform error — fix, then rerun with --from " + qid)
                return
            wait_for_api(args.api)
            continue
        task_id = (reply.get("task") or {}).get("id")
        latest = (call(args.api, "/api/v1/tasks?limit=1") or [{}])[0]
        task_id = task_id or (latest.get("id") if latest.get("id") != before else None)
        job = wait_job(args.api, task_id, args.approval_wait, auto_approve=args.auto_approve) if task_id else {"status": "answered"}
        if task_id and job.get("status") in DONE:
            job = call(args.api, f"/api/v1/tasks/{task_id}")
        shown = str(reply.get("message") or "") + ("\n\n" + str((job.get("result") or {}).get("final_output") or "") if task_id else "")
        verdict = judge(args.ollama, args.judge_model, q, rel, shown, job)
        secs = round(time.time() - t0)
        state["done"][qid] = {"kind": reply.get("kind"), "job": task_id, "status": job.get("status"), "seconds": secs,
                              "session_id": reply.get("session_id"), **verdict}
        STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")
        new = not SCORES.exists()
        with SCORES.open("a", encoding="utf-8") as f:
            if new:
                f.write("id,category,score,failure_type,seconds,kind,status,job\n")
            f.write(f"{qid},\"{q['category']}\",{verdict['score']},{verdict['failure_type']},{secs},{reply.get('kind')},{job.get('status')},{task_id or ''}\n")
        log(f"  -> score {verdict['score']} ({verdict['failure_type']}) in {secs}s: {verdict['reasons'][:220]}")
        ran += 1
        if args.stop_below and 0 <= verdict["score"] < args.stop_below:
            log(f"STOP at {qid}: score {verdict['score']} < {args.stop_below}. Fix the root cause, then: --from {qid}")
            return
    scores = [v["score"] for v in state["done"].values() if v.get("score", -1) >= 0]
    if scores:
        log(f"progress: {len(scores)} judged, average {sum(scores) / len(scores):.2f}/4 = {25 * sum(scores) / len(scores):.1f}/100")


if __name__ == "__main__":
    main()
