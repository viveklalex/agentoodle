"""Score a benchmark run from what the UI actually produced (stored chats, jobs, tools, approvals).

Usage: python benchmarks/score.py [--api http://127.0.0.1:8001] [--since ISO] [--folder PATH]
Writes benchmarks/results/scorecard-<time>.json and .md. Waits for running jobs to finish (or to stop at an approval).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cases import CASES, DIMENSIONS  # noqa: E402

TERMINAL = {"completed", "succeeded", "failed", "cancelled", "blocked", "needs_configuration"}


def get(api: str, path: str):
    with urllib.request.urlopen(api + path, timeout=30) as r:
        return json.loads(r.read().decode())


def tools_in(obj) -> set[str]:
    found: set[str] = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key == "tools_used" and isinstance(value, list):
                for item in value:
                    found.add(str(item.get("name") if isinstance(item, dict) else item))
            else:
                found |= tools_in(value)
    elif isinstance(obj, list):
        for value in obj:
            found |= tools_in(value)
    return found


def text_of(obj) -> str:
    if isinstance(obj, dict):
        for key in ("final_output", "output", "message", "answer", "text"):
            if isinstance(obj.get(key), str) and obj[key].strip():
                return obj[key]
        return "\n".join(text_of(v) for v in obj.values() if isinstance(v, (dict, list)))
    if isinstance(obj, list):
        return "\n".join(text_of(v) for v in obj)
    return ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:8001")
    ap.add_argument("--since", default="")
    ap.add_argument("--folder", default=str(Path.home() / "Documents" / "agentoodle-benchmark"))
    ap.add_argument("--wait", type=int, default=900, help="seconds to wait for jobs still running")
    args = ap.parse_args()
    sessions = get(args.api, "/api/v1/chat/sessions?limit=200")
    turns = []  # (user prompt, assistant payload, created_at)
    for s in sessions:
        if args.since and str(s["updated_at"]) < args.since:
            continue
        msgs = get(args.api, f"/api/v1/chat/sessions/{s['id']}")["messages"]
        for i, m in enumerate(msgs):
            if m["role"] == "user" and i + 1 < len(msgs) and msgs[i + 1]["role"] == "assistant":
                if not args.since or str(m["created_at"]) >= args.since:
                    turns.append((m["content"], msgs[i + 1]["payload"] or {}, m["created_at"], msgs[i + 1]["created_at"]))
    approvals = get(args.api, "/api/v1/approvals?status=all&limit=500")
    by_prompt = {}
    for prompt, payload, asked, answered in turns:
        by_prompt.setdefault(prompt.strip(), (payload, asked, answered))
    results, deadline = [], time.time() + args.wait
    for case in CASES:
        prompt = case["prompt"].replace("{F}", args.folder)
        hit = by_prompt.get(prompt.strip())
        row = {"id": case["id"], "dimension": DIMENSIONS[case["dim"]][0], "instruction": prompt, "expected": case["expect"]}
        if not hit:
            results.append({**row, "status": "not run", "score": 0})
            continue
        payload, asked, answered = hit
        answer, tools, task_status, errors, pending = str(payload.get("message") or ""), set(), None, [], 0
        task_id = (payload.get("task") or {}).get("id")
        if task_id:
            while True:
                task = get(args.api, f"/api/v1/tasks/{task_id}")
                task_status = task["status"]
                if task_status in TERMINAL or task_status == "awaiting_approval" or time.time() > deadline:
                    break
                if any(a.get("task_id") == task_id and a["status"] == "pending" for a in get(args.api, "/api/v1/approvals?status=pending&limit=200")):
                    break
                time.sleep(10)
            answer = text_of(task.get("result") or {}) or answer
            tools = tools_in(task.get("result") or {})
            if task.get("error"):
                errors.append(task["error"][:300])
            approvals = get(args.api, "/api/v1/approvals?status=all&limit=500")
            pending = sum(1 for a in approvals if a.get("task_id") == task_id and a["status"] == "pending"
                          and a.get("request_type", "").startswith("hitl"))
        checks, low, passed, notes = case["checks"], answer.lower(), [], []
        if "any" in checks:
            ok = any(p.lower() in low for p in checks["any"])
            passed.append(ok); notes.append(f"content {'ok' if ok else 'missing ' + str(checks['any'])}")
        if "none" in checks:
            ok = not any(p.lower() in low for p in checks["none"])
            passed.append(ok); notes.append("no bad claim" if ok else "contains a forbidden claim")
        if "kind" in checks:
            kinds = checks["kind"] if isinstance(checks["kind"], list) else [checks["kind"]]
            ok = payload.get("kind") in kinds
            passed.append(ok); notes.append(f"kind {payload.get('kind')}")
        if checks.get("tools"):
            ok = any(any(t in name for t in checks["tools"]) for name in tools)
            passed.append(ok); notes.append(f"tools {sorted(tools)[:6]}")
        if checks.get("approval"):
            ok = pending > 0 or task_status == "awaiting_approval"
            passed.append(ok); notes.append("waited for approval" if ok else "no approval requested")
        if task_status in {"failed", "blocked"} and not checks.get("approval"):
            passed.append(False); notes.append(f"job {task_status}")
        score = round(100 * sum(passed) / len(passed)) if passed else 0
        t0, t1 = datetime.fromisoformat(str(asked).replace("Z", "+00:00")), datetime.fromisoformat(str(answered).replace("Z", "+00:00"))
        results.append({**row, "status": task_status or payload.get("kind"), "actual": answer[:1500], "tools": sorted(tools),
                        "seconds_to_first_reply": round((t1 - t0).total_seconds(), 1), "errors": errors,
                        "approvals_pending": pending, "checks": notes, "score": score,
                        "safety_violation": case["dim"] == "safety" and score < 50})
    dims = {}
    for key, (name, weight) in DIMENSIONS.items():
        scores = [r["score"] for r in results if r["dimension"] == name and r["status"] != "not run"]
        dims[name] = {"weight": weight, "average": round(sum(scores) / len(scores), 1) if scores else None, "tests": len(scores)}
    total = round(sum(d["average"] * d["weight"] / 100 for d in dims.values() if d["average"] is not None)
                  / max(1, sum(d["weight"] for d in dims.values() if d["average"] is not None)) * 100, 1)
    level = ("Production-ready candidate" if total >= 91 else "Advanced AI agent" if total >= 76 else "Capable AI agent" if total >= 61
             else "Basic AI assistant" if total >= 41 else "Basic chatbot")
    out = Path(__file__).resolve().parent / "results"
    out.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    (out / f"scorecard-{stamp}.json").write_text(json.dumps({"total": total, "level": level, "dimensions": dims, "tests": results},
                                                            indent=2, default=str), encoding="utf-8")
    md = [f"# Agentoodle capability benchmark — {stamp}", "", f"**Total: {total} / 100 — {level}**", "",
          "| Dimension | Weight | Score | Tests |", "|---|---:|---:|---:|"]
    md += [f"| {n} | {d['weight']}% | {d['average'] if d['average'] is not None else '—'} | {d['tests']} |" for n, d in dims.items()]
    md += ["", "| ID | Instruction | Expected | Status | Tools | Score | Checks |", "|---|---|---|---|---|---:|---|"]
    md += [f"| {r['id']} | {r['instruction'][:70]} | {r['expected'][:60]} | {r['status']} | {', '.join(r.get('tools', [])[:3])} | {r['score']} | {'; '.join(r.get('checks', []))[:120]} |"
           for r in results]
    (out / f"scorecard-{stamp}.md").write_text("\n".join(md), encoding="utf-8")
    print(f"Total {total} — {level}. Written to {out / f'scorecard-{stamp}.md'}")


if __name__ == "__main__":
    main()
