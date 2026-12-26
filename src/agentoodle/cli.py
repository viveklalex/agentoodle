"""Agentoodle command line: create workflows, chat, follow jobs and approve tools from a terminal.

    agentoodle run "Collect AI news every morning at 8 and save a summary"
    agentoodle chat "What can you do?"
    agentoodle jobs
    agentoodle show <job-id>          # step-by-step trace
    agentoodle approvals              # pending tool requests
    agentoodle approve <request-id>   # or: agentoodle approve --job <job-id>
    agentoodle plugins | skills | agents

Server: AGENTOODLE_URL (default http://localhost:$API_PORT or 8000). API key: AGENTOODLE_API_KEY or API_KEY.
Jobs created here are recorded with trigger "CLI" so Executions and Lineage show where they came from.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
from pathlib import Path

import httpx


def _base() -> str:
    return os.getenv("AGENTOODLE_URL") or f"http://localhost:{os.getenv('API_PORT', '8000')}"


def _client() -> httpx.Client:
    headers = {"X-Agentoodle-Client": "cli", "X-Agentoodle-User": f"cli:{getpass.getuser()}"}
    key = os.getenv("AGENTOODLE_API_KEY") or os.getenv("API_KEY")
    if key:
        headers["X-API-Key"] = key
    return httpx.Client(base_url=_base(), headers=headers, timeout=600)


def _call(method: str, path: str, **kwargs):
    with _client() as client:
        response = client.request(method, path, **kwargs)
    if response.status_code >= 400:
        try:
            detail = response.json().get("detail")
        except ValueError:
            detail = response.text
        sys.exit(f"error {response.status_code}: {detail}")
    return response.json()


def _print_table(rows: list[list[str]], headers: list[str]) -> None:
    widths = [min(60, max(len(str(x)) for x in col)) for col in zip(headers, *rows)] if rows else [len(h) for h in headers]
    line = "  ".join(h.ljust(w) for h, w in zip(headers, widths))
    print(line)
    print("-" * len(line))
    for row in rows:
        print("  ".join(str(c)[:w].ljust(w) for c, w in zip(row, widths)))


def cmd_run(args) -> None:
    body = {"prompt": args.prompt, "timezone": args.tz, "retain_memory": True,
            "run_now": True if args.now else (False if args.schedule_only else None)}
    data = _call("POST", "/api/v1/plans", json=body)
    print(f"Job {data['task_id']}  status={data['status']}")
    for agent in data.get("agents", []):
        print(f"  · {agent['name']} ({agent.get('role')})  tools: {', '.join(t.split('__')[-1] for t in agent.get('requested_tools', [])) or '-'}")
    pending = [a for a in data.get("approval_requests", []) if a["status"] == "pending"]
    if pending:
        print(f"{len(pending)} tool permission(s) wait for approval:  agentoodle approve --job {data['task_id']}")
    if args.follow:
        _follow(data["task_id"])


def cmd_import(args) -> None:
    import json as _json
    from pathlib import Path as _Path

    definition = _json.loads(_Path(args.file).read_text(encoding="utf-8"))
    body = {"definition": definition, "timezone": args.tz, "run_now": True if args.now else None}
    data = _call("POST", "/api/v1/plans/import", json=body)
    print(f"Job {data['task_id']}  status={data['status']}  agents={len(data.get('agents', []))}")
    pending = [a for a in data.get("approval_requests", []) if a["status"] == "pending"]
    if pending:
        print(f"{len(pending)} tool permission(s) wait for approval:  agentoodle approve --job {data['task_id']}")
    if args.follow:
        _follow(data["task_id"])


def _follow(job_id: str) -> None:
    seen = 0
    while True:
        d = _call("GET", f"/api/v1/executions/{job_id}")
        for step in d["steps"][seen:]:
            who = f"[{step['agent']}] " if step.get("agent") else ""
            print(f"{step['at'][11:19]}  {step['kind']:<10} {who}{step['title']}")
        seen = len(d["steps"])
        if d["status"] in {"completed", "failed", "cancelled", "scheduled", "awaiting_approval"}:
            print(f"\n== {d['status']} ==")
            if d.get("final_output"):
                print(d["final_output"])
            return
        time.sleep(2)


def cmd_chat(args) -> None:
    data = _call("POST", "/api/v1/chat", json={"prompt": args.message, "timezone": args.tz, "retain_memory": True})
    decision = data.get("decision") or {}
    if decision:
        print(f"(decided: {decision.get('intent')} {round((decision.get('confidence') or 0) * 100)}% via {decision.get('model')})")
    print(data.get("message", ""))
    if data.get("task"):
        print(f"Job {data['task']['id']} · {data['task']['status']} · {data['task'].get('approval_count', 0)} approvals pending")


def cmd_jobs(args) -> None:
    rows = _call("GET", "/api/v1/executions", params={"limit": args.limit})
    _print_table([[r["id"][:8], r["status"], r["trigger"]["label"], (r["leader"] or {}).get("name", "-"), len(r["agents"]),
                   r["tool_calls"], r["title"]] for r in rows], ["ID", "STATUS", "TRIGGER", "LEADER", "AGENTS", "TOOLS", "JOB"])


def _resolve_job(prefix: str) -> str:
    if len(prefix) >= 32:
        return prefix
    rows = _call("GET", "/api/v1/executions", params={"limit": 300})
    match = [r["id"] for r in rows if r["id"].startswith(prefix)]
    if len(match) != 1:
        sys.exit(f"'{prefix}' matches {len(match)} jobs")
    return match[0]


def cmd_show(args) -> None:
    d = _call("GET", f"/api/v1/executions/{_resolve_job(args.job)}")
    print(f"{d['title']}\nstatus={d['status']}  trigger={d['trigger']['label']} ({d['trigger'].get('detail') or d['trigger'].get('by')})  leader={(d['leader'] or {}).get('name', '-')}")
    for step in d["steps"]:
        who = f"[{step['agent']}] " if step.get("agent") else ""
        print(f"{str(step['at'])[11:19]}  {step['kind']:<10} {who}{step['title']}")
        if args.verbose and step.get("thinking"):
            print("     thinking:", step["thinking"][:400].replace("\n", " "))
        if args.verbose and step.get("output"):
            print("     output:", str(step["output"])[:400].replace("\n", " "))
    if d.get("final_output"):
        print("\n" + d["final_output"])


def cmd_approvals(args) -> None:
    rows = _call("GET", "/api/v1/approvals")
    _print_table([[r["id"][:8], r.get("agent_name") or r.get("agent_id", "")[:8], r["resource_name"], (r.get("task_id") or "")[:8]] for r in rows],
                 ["REQUEST", "AGENT", "TOOL", "JOB"])


def cmd_approve(args) -> None:
    rows = _call("GET", "/api/v1/approvals")
    if args.job:
        job = _resolve_job(args.job)
        targets = [r for r in rows if r.get("task_id") == job]
    else:
        targets = [r for r in rows if r["id"].startswith(args.request or "~")]
    if not targets:
        sys.exit("nothing to approve")
    for r in targets:
        _call("POST", f"/api/v1/approvals/{r['id']}/{'reject' if args.reject else 'approve'}", json={"actor": f"cli:{getpass.getuser()}"})
        print(f"{'rejected' if args.reject else 'approved'}: {r['resource_name']}")


def cmd_list(kind: str):
    def run(_args) -> None:
        if kind == "plugins":
            rows = _call("GET", "/api/v1/plugins")
            _print_table([[r["name"], r["status"], len(r["tools"]), r["source"], ", ".join(a["name"] for a in r["agents"])[:50]] for r in rows],
                         ["PLUGIN", "STATUS", "TOOLS", "SOURCE", "AGENTS"])
        elif kind == "skills":
            rows = _call("GET", "/api/v1/skills")
            _print_table([[r["name"], r["source"], ", ".join(a["name"] for a in r["agents"])[:50], r["description"]] for r in rows],
                         ["SKILL", "SOURCE", "AGENTS", "DESCRIPTION"])
        else:
            rows = _call("GET", "/api/v1/agents")
            rows = rows if isinstance(rows, list) else rows.get("agents", [])
            _print_table([[r["id"][:8], r["name"], r["role"], r["status"], r.get("lifecycle_type", "")] for r in rows], ["ID", "NAME", "ROLE", "STATUS", "LIFECYCLE"])
    return run


def cmd_overseer(args) -> None:
    if args.action == "kill":
        # The flag file works even when the API is down (the worker and Overseer both check it).
        from agentoodle.overseer.settings import get_overseer_settings
        flag = Path(get_overseer_settings().kill_flag)
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text(f"cli: {args.reason}", encoding="utf-8")
        print(f"Kill flag written: {flag}")
        try:
            print(json.dumps(_call("POST", "/api/v1/overseer/kill", json={"reason": args.reason}), indent=2))
        except Exception as exc:  # noqa: BLE001
            print(f"API not reached ({exc}); the flag file alone still stops new work.")
        return
    print(json.dumps(_call("GET", "/api/v1/overseer/status"), indent=2))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="agentoodle", description="Agentoodle command line")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run", help="create a workflow (job) from a request")
    p.add_argument("prompt")
    p.add_argument("--now", action="store_true", help="run once now")
    p.add_argument("--schedule-only", action="store_true")
    p.add_argument("--tz", default=os.getenv("TZ_NAME", "Asia/Kolkata"))
    p.add_argument("-f", "--follow", action="store_true", help="stream the job's steps until it stops")
    p.set_defaults(func=cmd_run)
    p = sub.add_parser("import", help="create a workflow from a JSON definition file (no LLM planning)")
    p.add_argument("file")
    p.add_argument("--now", action="store_true", help="run immediately even if the definition has a schedule")
    p.add_argument("--tz", default=None)
    p.add_argument("-f", "--follow", action="store_true")
    p.set_defaults(func=cmd_import)
    p = sub.add_parser("chat", help="send one message to Agentoodle")
    p.add_argument("message")
    p.add_argument("--tz", default=os.getenv("TZ_NAME", "Asia/Kolkata"))
    p.set_defaults(func=cmd_chat)
    p = sub.add_parser("jobs", help="list recent executions")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_jobs)
    p = sub.add_parser("show", help="step-by-step trace of a job")
    p.add_argument("job")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=cmd_show)
    p = sub.add_parser("follow", help="stream a job's steps")
    p.add_argument("job")
    p.set_defaults(func=lambda a: _follow(_resolve_job(a.job)))
    sub.add_parser("approvals", help="pending permission requests").set_defaults(func=cmd_approvals)
    p = sub.add_parser("approve", help="approve (or --reject) a request or every request of a job")
    p.add_argument("request", nargs="?")
    p.add_argument("--job")
    p.add_argument("--reject", action="store_true")
    p.set_defaults(func=cmd_approve)
    for kind in ("plugins", "skills", "agents"):
        sub.add_parser(kind, help=f"list {kind}").set_defaults(func=cmd_list(kind))
    p = sub.add_parser("overseer", help="The watch over everything: status, or the KILL switch")
    p.add_argument("action", choices=["status", "kill"])
    p.add_argument("--reason", default="cli")
    p.set_defaults(func=cmd_overseer)
    args = parser.parse_args(argv)
    try:
        args.func(args)
    except httpx.ConnectError:
        sys.exit(f"Cannot reach Agentoodle at {_base()} — start the API or set AGENTOODLE_URL")


if __name__ == "__main__":
    main()
