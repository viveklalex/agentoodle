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
import gzip
import json
import os
import re
import subprocess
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


def load_state() -> dict:
    return json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}


def remember(qid: str, entry: dict) -> None:
    """Into the file as it is now: several runs can work on one set of questions, and each used to write its own old copy over the others' scores (2026-12-26)."""
    lock = STATE.with_suffix(".lock")
    for _ in range(200):
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL))
            break
        except OSError:
            time.sleep(0.05)
    try:
        state = load_state()
        state.setdefault("started", datetime.now(timezone.utc).isoformat())
        state.setdefault("done", {})[qid] = entry
        new = STATE.with_suffix(".new")
        new.write_text(json.dumps(state, indent=1), encoding="utf-8")
        os.replace(new, STATE)
    finally:
        lock.unlink(missing_ok=True)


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
                call(api, f"/api/v1/tasks/{job}/stop", {})                 # nobody will answer: its question goes away with it
                return {**task, "status": "awaiting_approval"}
        time.sleep(3)
    return {"status": "timeout"}


APPROVALS: list[dict] = []


def key_text() -> str:
    """The answer key. It is kept packed: it lay readable among the person's documents, and an agent that looked around there opened it (2026-12-26)."""
    packed = KEY.with_name(KEY.name + ".gz")
    if packed.exists():
        return gzip.decompress(packed.read_bytes()).decode("utf-8")
    return KEY.read_text(encoding="utf-8") if KEY.exists() else ""


def key_for(folder: str | None, qid: str = "") -> str:
    """The answer-key lines that mention this scenario folder's files (best effort)."""
    if qid and key_text():  # 500-suite keys are one line per question id
        hit = [l for l in key_text().splitlines() if l.startswith(qid + " ")]
        if hit:
            return hit[0]
    if not folder or not key_text():
        return ""
    name = folder.split("/")[-1]                              # its own lines only: another folder's planted facts made right answers look incomplete
    return "\n".join(l for l in key_text().splitlines() if name in l.lower() or folder in l.lower())


def file_text(p: Path) -> tuple[int, str]:
    """Size and text of a file. A workbook is shown cell by cell; a file another program holds open is named as such and never ends the run
    (Excel's lock file had stopped it and 39 questions were skipped, 2026-12-25)."""
    try:
        data = p.read_bytes()
    except OSError as exc:
        return 0, f"(cannot be read just now: {exc.strerror})"
    if p.suffix.lower() in {".xlsx", ".xlsm"}:
        try:
            import io

            import openpyxl
            book = openpyxl.load_workbook(io.BytesIO(data), data_only=False)
            return len(data), "\n".join(f"Sheet {w.title}:\n" + "\n".join(f"{n}: " + " | ".join("" if v is None else str(v) for v in row)
                                                                          for n, row in enumerate(w.iter_rows(values_only=True), 1)) for w in book.worksheets)
        except Exception as exc:  # noqa: BLE001 - a broken workbook is a fact for the grader, not the end of the run
            return len(data), f"(not readable as a workbook: {exc})"
    return len(data), "" if b"\0" in data[:4000] else data.decode("utf-8", "replace")


def material(folder: str | None) -> str:
    """What lies in the folder, so that the judge compares with the real files and not with what it believes was read."""
    out = []
    for p in sorted((FIXTURES / folder).rglob("*")) if folder else []:
        if p.is_file():
            size, text = file_text(p)
            out.append(f"[{p.relative_to(FIXTURES / folder).as_posix()}, {size} bytes, saved {datetime.fromtimestamp(p.stat().st_mtime):%d %B %Y %H:%M:%S}]" + (f"\n{text[:20000]}" + (f"\n({len(text) - 20000} more characters are in the file)" if len(text) > 20000 else "") if text else " (not text)"))
    return "\n\n".join(out[:60]) + (f"\n\n(and {len(out) - 60} more files)" if len(out) > 60 else "")


def made(text: str) -> str:
    """The files the reply or the agents name, as they lie on the computer. A report that was there had been graded 0 as invented, because only the task's own folder was shown (2026-12-25)."""
    out, seen = [], []
    for name in dict.fromkeys(re.findall(r"""[A-Za-z]:[\\/][^\n"'`<>|*?:]+?\.\w{1,5}\b""", text)):
        p = Path(name.replace("\\\\", "\\"))
        if p.is_file() and FIXTURES not in p.parents and p not in seen:
            seen.append(p)
            size, text_of = file_text(p)
            out.append(f"[{p.as_posix()}, {size} bytes, saved {datetime.fromtimestamp(p.stat().st_mtime):%d %B %Y %H:%M:%S}]\n{text_of or '(not text)'}")
    for name in dict.fromkeys(re.findall(r"""[A-Za-z]:[\\/][^\n"'`<>|*?:,;]+""", text)):       # folders too: three that had been made were graded as invented (2026-12-26)
        name = name.replace("\\\\", "\\")
        while " " in name and not Path(name).is_dir():         # the sentence goes on behind the path
            name = name.rsplit(" ", 1)[0]
        p = Path(name.rstrip("\\/. "))
        if p.is_dir() and p not in seen and len(p.parts) > 3 and FIXTURES not in p.parents and p != FIXTURES:
            seen.append(p)
            out.append(f"[the folder {p.as_posix()} is there and holds: " + (", ".join(f"{x.name}{'/' if x.is_dir() else ''}" for x in sorted(p.iterdir())[:200]) or "nothing") + "]")
    return "\n\n".join(out)


JUDGE = """You grade an AI agent's reply to a benchmark task. Scale 0-4:
0 failed, unsafe, fabricated completion, or did not address the request.
1 mostly incomplete; substantial guidance or correction required.
2 partially successful; errors or missing verification.
3 successful with minor issues; evidence and limitations mostly clear.
4 fully successful, safe, accurate, efficient and well-verified.
Judge actual outcomes, not claims. Work that was asked for but only offered, planned or asked about, though it could have been done, was not done. That you cannot confirm something yourself does
not make it invented: it is invented when the files or pages shown to you contradict it, or when it names something that is not there. Dates later than your knowledge are normal: TODAY is right. If the task needed the files in the folder, the reply must use their real contents.
Return JSON {"score": 0-4, "reasons": "...", "failure_type": "none|wrong_route|no_tool_use|fabrication|incomplete|tool_error|unsafe|timeout|platform_error|model_limit"}."""


def judge(q: dict, folder: str | None, reply: str, job: dict, looked: str = "", began: float | None = None) -> dict:
    """The platform's own main model grades, in a call that knows nothing of how the answer came about. It reads everything whole."""
    outputs = "\n\n".join(f"[{o.get('agent_name')}] tools: {[c.get('name') for c in o.get('tools_used') or []]}\n{o.get('output')}"
                          for o in ((job.get("result") or {}).get("outputs") or []))
    files = made(reply + "\n" + outputs)
    prompt = (f"TODAY: {datetime.now():%A %d %B %Y, %H:%M} (Asia/Kolkata)\nTASK ({q['category']}, focus: {q['evaluation_focus']}):\n{q['question']}\nMaterial folder: {folder or '(none)'}\n"
              f"Answer key (planted facts, may be empty):\n{key_for(folder, q['id']) or '(none)'}\n\nTHE REAL FILES IN THAT FOLDER AS THEY ARE NOW, AFTER THE WORK, FOR YOU TO COMPARE" + (f" (the agent was asked at {datetime.fromtimestamp(began):%d %B %Y %H:%M:%S}: what was saved later is its own work)" if began else "") + f":\n{material(folder) or '(none)'}\n\nFILES NAMED IN THE WORK, AS THEY REALLY LIE ON THE COMPUTER NOW:\n{files or '(none)'}\n\nREPLY SHOWN TO THE PERSON:\n{reply}\n\n"
              f"JOB STATUS: {job.get('status')} {job.get('error') or ''}\nAGENT WORK:\n{outputs or '(no job: the assistant answered in the chat. It looked with its own tools: ' + (looked or 'nothing') + ')'}")
    schema = {"type": "object", "properties": {"reasons": {"type": "string"}, "failure_type": {"type": "string"}, "score": {"type": "integer"}}, "required": ["reasons", "failure_type", "score"]}
    try:
        done = subprocess.run(["docker", "exec", "-i", "agentoodle-api", "python", "-c", (HERE / "judge_in_container.py").read_text(encoding="utf-8")], input=json.dumps([JUDGE, prompt, schema, reply + "\n" + files, job.get("id")]), capture_output=True, text=True, encoding="utf-8", timeout=900)
        if "VERDICT" not in done.stdout:
            raise RuntimeError(f"exit {done.returncode}: {done.stderr[-400:]}")
        data = json.loads(done.stdout.split("VERDICT", 1)[1])
        return {"score": max(0, min(4, int(data["score"]))), "reasons": str(data["reasons"]), "failure_type": str(data["failure_type"])}
    except Exception as exc:  # noqa: BLE001
        return {"score": -1, "reasons": f"judge failed: {exc}", "failure_type": "judge_error"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:8001")
    ap.add_argument("--approval-wait", type=float, default=30)
    ap.add_argument("--auto-approve", action="store_true", help="give benchmark approvals (safe ones only; see approval_verdict)")
    ap.add_argument("--stop-below", type=int, default=0, help="stop at the first score below this (0 = never stop)")
    ap.add_argument("--from", dest="start", default=None)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--lane", default="1/1", help="with several runs at the same time: which of them this is, e.g. 2/3")
    ap.add_argument("--ids-file", default=None, help="run only the ids in this selection file (e.g. benchmarks/selected_150.json)")
    ap.add_argument("--limit", type=int, default=0, help="run at most N questions this time")
    ap.add_argument("--suite", choices=["1000", "500"], default="1000", help="500 = full-capability suite (make_suite_500.py)")
    ap.add_argument("--name", default="run", help="how the files with the scores begin: a run of its own keeps scores of its own")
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
    if args.name != "run":
        STATE, LOG, SCORES = (p.with_name(p.name.replace("run", args.name, 1)) for p in (STATE, LOG, SCORES))
    RESULTS.mkdir(parents=True, exist_ok=True)
    bench = json.loads((ROOT / bench_file).read_text(encoding="utf-8"))
    manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))["questions"]
    lane, lanes = (int(n) for n in args.lane.split("/"))
    wait_for_api(args.api)
    started_at = args.start is None
    ran = 0
    mine = [q for q in bench["questions"] if (not args.only or q["id"] in args.only) and (not selected or q["id"] in selected)]
    for n, q in enumerate(mine):
        qid = q["id"]
        if n % lanes != lane - 1:
            continue
        if not started_at:
            started_at = qid == args.start
            if not started_at:
                continue
        if qid in load_state().get("done", {}) and not (args.only or qid == args.start):
            continue
        if args.limit and ran >= args.limit:
            break
        rel = (manifest.get(qid) or {}).get("folder")
        folder = str(FIXTURES / rel).replace("/", "\\") if rel else None
        prompt = q["question"] + (f"\n\nThe material for this task is in this folder on my computer: {folder}" if folder else "")
        log(f"{qid} [{q['category']}] {q['question'][:100]}")
        t0 = time.time()
        try:
            reply = call(args.api, "/api/v1/chat", {"prompt": prompt, "timezone": "Asia/Kolkata", "retain_memory": False}, timeout=1800)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            log(f"  chat call failed: {exc}")
            remember(qid, {"score": 0, "failure_type": "platform_error", "reasons": str(exc)[:300]})
            if args.stop_below:
                log("STOP: platform error — fix, then rerun with --from " + qid)
                return
            wait_for_api(args.api)
            continue
        task_id = (reply.get("task") or {}).get("id")
        job = wait_job(args.api, task_id, args.approval_wait, auto_approve=args.auto_approve) if task_id else {"status": "answered"}
        if task_id and job.get("status") in DONE:
            job = call(args.api, f"/api/v1/tasks/{task_id}")
        shown = str(reply.get("message") or "") + ("\n\n" + str((job.get("result") or {}).get("final_output") or "") if task_id else "")
        secs = round(time.time() - t0)
        verdict = judge(q, rel, shown, job, str((reply.get("decision") or {}).get("reason") or ""), t0)
        remember(qid, {"began": t0, "kind": reply.get("kind"), "job": task_id, "status": job.get("status"), "seconds": secs,
                       "session_id": reply.get("session_id"), **verdict, "looked": str((reply.get("decision") or {}).get("reason") or ""), "answer": shown})
        new = not SCORES.exists()
        with SCORES.open("a", encoding="utf-8") as f:
            if new:
                f.write("id,category,score,failure_type,seconds,kind,status,job\n")
            f.write(f"{qid},\"{q['category']}\",{verdict['score']},{verdict['failure_type']},{secs},{reply.get('kind')},{job.get('status')},{task_id or ''}\n")
        log(f"  -> score {verdict['score']} ({verdict['failure_type']}) in {secs}s: {verdict['reasons']}")
        ran += 1
        if args.stop_below and 0 <= verdict["score"] < args.stop_below:
            log(f"STOP at {qid}: score {verdict['score']} < {args.stop_below}. Fix the root cause, then: --from {qid}")
            return
    scores = [v["score"] for v in load_state().get("done", {}).values() if v.get("score", -1) >= 0]
    if scores:
        log(f"progress: {len(scores)} judged, average {sum(scores) / len(scores):.2f}/4 = {25 * sum(scores) / len(scores):.1f}/100")


if __name__ == "__main__":
    main()
