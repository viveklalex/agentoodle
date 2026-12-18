"""Benchmark through the chat UI: the question is typed into the Chat screen (so the person watches it), then this
script scores the answer exactly like run_1000.py (same judge, same answer key, same state/score files).

  python benchmarks/ui_bench.py next  --ids-file benchmarks/selected_76.json   -> the next unanswered question (id + prompt)
  python benchmarks/ui_bench.py score --ids-file benchmarks/selected_76.json --id AGENT-0002 --session <chat session id>
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_1000 as rb  # noqa: E402


def setup(ids_file: str, suite: str = "1000"):
    sel = json.loads(Path(ids_file).read_text(encoding="utf-8"))
    tag = f"run{Path(ids_file).stem.replace('selected_', '')}-{suite}"
    rb.STATE, rb.LOG, rb.SCORES = rb.RESULTS / f"{tag}-state.json", rb.RESULTS / f"{tag}.log", rb.RESULTS / f"{tag}-scores.csv"
    if suite == "500":
        rb.FIXTURES = Path.home() / "Documents" / "agentoodle-benchmark-500"
        rb.KEY = Path.home() / "Documents" / "agentoodle-benchmark-500-answer-key.md"
    bench_file = "ai_agent_full_capability_benchmark_500.json" if suite == "500" else "ai_agent_capability_benchmark_1000.json"
    bench = json.loads((rb.ROOT / bench_file).read_text(encoding="utf-8"))
    manifest = json.loads((rb.FIXTURES / "manifest.json").read_text(encoding="utf-8"))["questions"]
    state = json.loads(rb.STATE.read_text(encoding="utf-8")) if rb.STATE.exists() else {"done": {}}
    chosen = set(sel.get(f"suite_{suite}_ids") or [])
    return [q for q in bench["questions"] if q["id"] in chosen], manifest, state


def prompt_for(q, manifest):
    rel = (manifest.get(q["id"]) or {}).get("folder")
    folder = str(rb.FIXTURES / rel).replace("/", "\\") if rel else None
    return q["question"] + (f"\n\nThe material for this task is in this folder on my computer: {folder}" if folder else ""), folder


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["next", "score"])
    ap.add_argument("--ids-file", required=True)
    ap.add_argument("--suite", default="1000")
    ap.add_argument("--id")
    ap.add_argument("--session")
    ap.add_argument("--api", default="http://127.0.0.1:8001")
    ap.add_argument("--ollama", default="http://127.0.0.1:11434")
    ap.add_argument("--judge-model", default="qwen3:8b")
    a = ap.parse_args()
    questions, manifest, state = setup(a.ids_file, a.suite)
    if a.cmd == "next":
        q = next((q for q in questions if q["id"] not in state["done"]), None)
        if not q:
            print(json.dumps({"done": True}))
            return
        prompt, _ = prompt_for(q, manifest)
        print(json.dumps({"id": q["id"], "category": q["category"], "prompt": prompt}, ensure_ascii=False))
        return
    q = next(q for q in questions if q["id"] == a.id)
    prompt, folder = prompt_for(q, manifest)
    t0 = time.time()
    session = rb.call(a.api, f"/api/v1/chat/sessions/{a.session}")
    msgs = session.get("messages") or []
    reply = next((m.get("payload") or {"message": m.get("content")} for m in reversed(msgs) if m.get("role") == "assistant"), {})
    task_id = (reply.get("task") or {}).get("id")
    job = rb.wait_job(a.api, task_id, 30, auto_approve=True) if task_id else {"status": "answered"}
    if task_id and job.get("status") in rb.DONE:
        job = rb.call(a.api, f"/api/v1/tasks/{task_id}")
    shown = str(reply.get("message") or "") + ("\n\n" + str((job.get("result") or {}).get("final_output") or "") if task_id else "")
    verdict = rb.judge(a.ollama, a.judge_model, q, (manifest.get(q["id"]) or {}).get("folder"), shown, job)
    state["done"][q["id"]] = {"kind": reply.get("kind"), "job": task_id, "status": job.get("status"), "via": "ui",
                              "session_id": a.session, **verdict}
    rb.STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")
    new = not rb.SCORES.exists()
    with rb.SCORES.open("a", encoding="utf-8") as f:
        if new:
            f.write("id,category,score,failure_type,seconds,kind,status,job\n")
        f.write(f"{q['id']},\"{q['category']}\",{verdict['score']},{verdict['failure_type']},{round(time.time() - t0)},"
                f"{reply.get('kind')},{job.get('status')},{task_id or ''}\n")
    rb.log(f"{q['id']} (via UI) -> score {verdict['score']} ({verdict['failure_type']}): {verdict['reasons'][:300]}")
    print(json.dumps({"id": q["id"], **verdict}, ensure_ascii=False))


if __name__ == "__main__":
    main()
