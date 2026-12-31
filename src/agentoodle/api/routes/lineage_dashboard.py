"""The Lineage dashboard: agents, who talked to whom, job flow, throughput and latency, all counted from recorded events.

Nothing here is estimated: every number, node and edge has rows in execution_events, tasks or a job's plan behind it. What has no
records in the period is absent, not zero-filled with a guess.
  Tasks           = tool calls carried out by agents
  Communications  = work handed to an agent, results passed between agents, and memories shared with an agent
  Latency         = time of one model answer
Without a chosen job the graph is drawn by job (jobs/live.py): what is active now, each job with its own agents; with one, by kind of agent.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.api.routes.lineage import plan_of
from agentoodle.jobs import live as live_work
from agentoodle.models import Agent, ApprovalRequest, ExecutionEvent as E, Task
from agentoodle.security import require_api_key
from agentoodle.services import event_rows, held, job_rows
from agentoodle.timeutil import aware as _aware
from agentoodle.timeutil import iso as _iso

router = APIRouter(prefix="/api/v1/lineage/dashboard", tags=["lineage dashboard"], dependencies=[Depends(require_api_key)])

CENTER = "orchestrator"
TOOL_DONE = ("tool.completed", "tool.failed")
TALK = ("agent.delegated", "agent.message.relayed", "memory.shared_to_agent")
RUN_END = {"agent.completed": "completed", "agent.failed": "failed", "agent.lifecycle.failed": "failed", "node.failed": "failed",
           "node.cancelled": "cancelled"}
MANY = {*TOOL_DONE, "llm.response"}
LIVE = {"running", "queued", "retrying", "cancel_requested"}
OVER = {"completed", "failed", "cancelled"}
MOST_JOBS = 60                                                 # drawn at once (keeps SVG responsive); the sidebar lists them all
GROUPS = 7                                                     # more kinds of agents than this are shown together as "Other"


def _title(t: Task) -> str:
    plan = t.plan_json or {}
    return str((plan.get("job") or {}).get("title") or plan.get("summary") or t.prompt or "")[:140]


_number = event_rows.number


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _events(db: Session, since: datetime | None, job: UUID | None) -> list:
    return event_rows.read(db, E.task_id == job) if job else event_rows.since(db, since)


def _told(rows: list) -> list:
    """Without the tool calls and the answers of the model: nine of ten rows, and they say nothing about who works for whom."""
    return [r for r in rows if r.event_type not in MANY]


def _agents(rows: list, names: dict[str, str]) -> set[str]:
    """Agents that worked, or that were given work or a message. The same ones the graph draws."""
    rows = _told(rows)
    return set(_states(rows, set(), set())) & set(names) | {x for pair in _pairs(rows, names) for x in pair if x != CENTER}


def _figures(rows: list, tasks: list[Task], names: dict[str, str]) -> dict[str, float | None]:
    ended = [t for t in tasks if t.status in {"completed", "failed"}]
    return {"jobs": len(tasks), "agents": len(_agents(rows, names)),
            "tasks": sum(r.event_type in TOOL_DONE for r in rows),
            "success": 100 * sum(t.status == "completed" for t in ended) / len(ended) if ended else None,
            "failed": sum(t.status == "failed" for t in tasks),
            "latency": (lambda m: m / 1000 if m is not None else None)(_mean([x for r in rows if r.event_type == "llm.response" and (x := _number(r.latency)) is not None])),
            "communications": sum(r.event_type in TALK for r in rows)}


def _kpis(now: dict, before: dict | None, active: dict[str, int]) -> list[dict]:
    out = []
    for key, label, unit, better, hint in (
            ("jobs", "Jobs", "", "up", "Jobs created in this period"), ("agents", "Agents", "", "up", "Agents that worked or were given work in this period"),
            ("tasks", "Tasks", "", "up", "Tool calls carried out by agents"), ("success", "Success", "%", "up", "Finished jobs that completed"),
            ("failed", "Failed", "", "down", "Jobs that failed"), ("latency", "Avg latency", "s", "down", "Average time of one model answer"),
            ("communications", "Communications", "", "up", "Work handed over, results passed on and memories shared between agents")):
        value, old = now[key], (before or {}).get(key)
        change = None
        if value is not None and old is not None:
            if key in {"success", "failed"}:
                change = {"value": round(value - old, 1), "unit": "pp" if key == "success" else ""}
            elif old:
                change = {"value": round(100 * (value - old) / old, 1), "unit": "%"}
        if change:
            change["good"] = None if not change["value"] else (change["value"] > 0) == (better == "up")
        item = {"key": key, "label": label, "value": None if value is None else round(value, 1), "unit": unit, "change": change, "hint": hint}
        if key in active:                                      # these two say what is on now; how many the period had stands below
            item |= {"label": f"Active {label.lower()}", "value": active[key], "change": None, "note": f"{value:,}",
                     "hint": f"Running, waiting, watching or scheduled now. {hint}: {value:,}"}
        out.append(item)
    return out


def _pairs(rows: list, names: dict[str, str]) -> dict[tuple[str, str], dict]:
    """Who sent something to whom, and how often. The main agent is the sender where an event names no other."""
    out: dict[tuple[str, str], dict] = {}
    for r in rows:
        if r.event_type == "agent.message.relayed":
            a, b, kind = r.sender, r.recipient, "communication"
        elif r.event_type == "agent.delegated":
            a, b, kind = CENTER, r.child, "control"
        elif r.event_type == "memory.shared_to_agent":
            a, b, kind = CENTER, str(r.agent_id) if r.agent_id else None, "data"
        else:
            continue
        a = a if a in names else CENTER
        if not b or b not in names or a == b:
            continue
        item = out.setdefault((a, b), {"from": a, "to": b, "count": 0, "kinds": defaultdict(int)})
        item["count"] += 1
        item["kinds"][kind] += 1
    return out


def _states(rows: list, live: set, waiting: set[str]) -> dict[str, str]:
    """active = working now, busy = waiting (for a person or another agent), failed = its last run failed, idle = finished."""
    last: dict[str, tuple[str, object]] = {}
    for r in rows:
        if not r.agent_id:
            continue
        if r.event_type in RUN_END:
            last[str(r.agent_id)] = ("failed" if RUN_END[r.event_type] == "failed" else "idle", r.task_id)
        elif r.event_type in {"agent.started", "node.running"}:
            last[str(r.agent_id)] = ("active", r.task_id)
        elif r.event_type in {"node.awaiting_human", "node.waiting"}:
            last[str(r.agent_id)] = ("busy", r.task_id)
    return {a: "busy" if a in waiting and task in live else s if s not in {"active", "busy"} or task in live else "idle" for a, (s, task) in last.items()}


IN_JOB = {"running": "active", "needs_you": "busy", "finished": "idle"}      # the state of an agent whose job says it; other jobs lend it their own word
RANK = ("active", "busy", "failed", "watching", "queued", "scheduled", "paused", "ready", "idle", "stopped")


def _place(a: str, drawn: list[dict], states: dict[str, str]) -> dict:
    """The jobs an agent belongs to and its state: the liveliest one among them."""
    mine = [(w, x) for w in drawn for x in w["agents"] if x["id"] == a]
    said = [x["state"] or (states.get(a, "idle") if w["state"] == "running" else IN_JOB.get(w["state"], w["state"])) for w, x in mine]
    return {"jobs": [w["id"] for w, _ in mine], "job": mine[0][0]["run"], "job_title": mine[0][0]["title"], "state": min(said, key=lambda s: RANK.index(s) if s in RANK else 99)}


def _plan_agents(t: Task, helpers: dict | None = None) -> list[dict]:
    plan = plan_of(t, helpers)
    ids = plan.get("agent_id_map") or {}
    return [{**n, "agent_id": str(n.get("agent_id") or ids.get(n.get("key"), "") or "")} for n in plan.get("agents") or [] if isinstance(n, dict)]


def _runs(rows: list) -> dict[str, dict]:
    """First start and last end of every agent of one job."""
    out: dict[str, dict] = {}
    for r in rows:
        if not r.agent_id:
            continue
        item = out.setdefault(str(r.agent_id), {"start": None, "end": None, "state": "waiting", "tools": 0})
        if r.event_type == "agent.started":
            item["start"], item["end"], item["state"] = item["start"] or r.created_at, None, "running"
        elif r.event_type in RUN_END:
            item["end"], item["state"] = r.created_at, RUN_END[r.event_type]
        elif r.event_type in TOOL_DONE:
            item["tools"] += 1
    return out


def _flow(t: Task, nodes: list[dict], rows: list, names: dict[str, str], helper_runs: dict[str, dict] | None = None) -> dict:
    """The agents of one job in the order they depend on each other, with the time each one really took."""
    runs, stage = _runs(rows), {}
    if helper_runs:
        for hid, hrun in helper_runs.items():
            runs.setdefault(hid, hrun)
    by_key = {n.get("key"): n for n in nodes}

    def level(key, seen=()) -> int:
        if key in stage or key in seen:
            return stage.get(key, 0)
        n = by_key[key]
        before = [d for d in [*(n.get("depends_on") or []), n.get("parent_key")] if d in by_key and d != key]
        stage[key] = 1 + max((level(d, (*seen, key)) for d in before), default=-1)
        return stage[key]

    steps = []
    now = datetime.now(timezone.utc)
    for n in nodes:
        run = runs.get(n["agent_id"]) or {}
        start, end = _aware(run.get("start")), _aware(run.get("end"))
        state = run.get("state") or ("skipped" if t.status in OVER else "waiting")
        if state == "running" and t.status in OVER:
            state, end = t.status, _aware(t.finished_at) or start
        steps.append({"agent_id": n["agent_id"], "name": names.get(n["agent_id"]) or n.get("name") or n.get("key"), "role": n.get("role"), "stage": level(n.get("key")),
                      "state": state, "start": _iso(start), "end": _iso(end), "tools": run.get("tools", 0),
                      "seconds": round(((end or now) - start).total_seconds(), 1) if start else None,
                      "after": [names.get(by_key[d]["agent_id"]) or d for d in n.get("depends_on") or [] if d in by_key]})
    steps.sort(key=lambda s: (s["stage"], s["start"] or "9"))
    return {"id": str(t.id), "title": _title(t), "status": t.status, "start": _iso(t.started_at or t.created_at), "end": _iso(t.finished_at), "steps": steps}


def _series(rows: list, start: datetime, end: datetime) -> dict:
    """Tool calls per minute and mean answer time, in at most 24 equal slices of the period."""
    span = max((end - start).total_seconds(), 60.0)
    n = 24 if span > 1800 else 12
    width = span / n
    # The rows come oldest first: each slice is a piece of them, and what lies before or after the period counts with the first or the last.
    edges = [0, *(bisect_left(rows, start + timedelta(seconds=width * i), key=lambda r: r.created_at) for i in range(1, n)), len(rows)]
    slices = [rows[a:b] for a, b in zip(edges, edges[1:])]
    work = [sum(r.event_type in TOOL_DONE for r in part) for part in slices]
    waits = [[r.latency / 1000 for r in part if r.event_type == "llm.response" and r.latency is not None] for part in slices]
    return {"slice_minutes": round(width / 60, 2), "points": [
        {"at": (start + timedelta(seconds=width * i)).isoformat(), "throughput": round(work[i] / (width / 60), 3), "tasks": work[i],
         "latency": None if not waits[i] else round(_mean(waits[i]), 2)} for i in range(n)]}


@router.get("")
def page(job: UUID | None = None, hours: int = 168, show: str = "active", db: Session = Depends(get_db)):
    return held.answer(db, ("graph", job, hours, show), lambda: dashboard(job, hours, show, db), lambda whole: {"now": datetime.now(timezone.utc).isoformat()})


def dashboard(job: UUID | None = None, hours: int = 168, show: str = "active", db: Session | None = None):
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=hours) if hours > 0 else None
    chosen = db.get(Task, job) if job else None
    if job and chosen is None:
        raise HTTPException(status_code=404, detail="Job not found")

    everyone = list(db.scalars(select(Agent)))
    main = next((a for a in everyone if a.is_system), None)
    names = {str(a.id): a.name for a in everyone if a is not main}
    # Every job that is needed below, read once: the newest ones, those of the period and those of the period before it.
    newest = select(Task.id).order_by(Task.created_at.desc()).limit(200)
    all_jobs = job_rows.jobs(db, (Task.created_at >= since - timedelta(hours=hours)) | Task.status.not_in(OVER) | Task.id.in_(newest) if since else None)
    all_jobs.sort(key=lambda t: _aware(t.created_at), reverse=True)
    latest = all_jobs[:200]
    period = [t for t in all_jobs if since is None or _aware(t.created_at) >= since]
    agents_in: dict = {}
    helpers = job_rows.helpers(db, list({t.id: t for t in [*period, *latest, *([chosen] if chosen else [])]}.values()))

    def plan_agents(t: Task) -> list[dict]:
        if t.id not in agents_in:
            agents_in[t.id] = _plan_agents(t, helpers if t.id in helpers else None)
        return agents_in[t.id]

    both = _events(db, since - timedelta(hours=hours) if since else None, None)
    cut = bisect_left(both, since, key=lambda r: r.created_at) if since else 0
    rows = both[cut:]
    before = None
    if since:
        earlier = both[:cut]
        old_tasks = [t for t in all_jobs if since - timedelta(hours=hours) <= _aware(t.created_at) < since]
        before = _figures(earlier, old_tasks, names) if earlier or old_tasks else None
    shown = _events(db, None, job) if job else rows

    # ---- agents and edges of the graph
    waiting = {str(a) for a in db.scalars(select(ApprovalRequest.agent_id).where(ApprovalRequest.status == "pending")) if a}
    live = {t.id for t in latest if t.status in LIVE}
    told = _told(shown)
    states = _states(told, live, waiting)
    pairs = _pairs(told, names)
    tasks_of = [chosen] if chosen else period
    member: dict[str, Task] = {}
    plan_edges: dict[tuple[str, str], dict] = {}
    helper_runs: dict[str, dict] = {}
    if chosen is not None:
        for ev_type, ev_at, ev_msg, ev_det in db.execute(
            select(E.event_type, E.created_at, E.message, E.details)
            .where(E.task_id == chosen.id, E.event_type.in_(("agent.started", "agent.completed", "agent.failed")))
            .order_by(E.created_at)
        ):
            d = ev_det or {}
            hn = str(d.get("helper_name") or "").strip()
            if not hn and ev_type == "agent.started" and str(ev_msg or "").endswith(" started"):
                hn = str(ev_msg)[: -len(" started")].strip()
            if not hn or str(d.get("helper_agent_id") or "").strip():
                continue
            hk = f"helper:{hn}"
            item = helper_runs.setdefault(hk, {"start": None, "end": None, "state": "waiting", "tools": 0})
            if ev_type == "agent.started":
                item["start"], item["end"], item["state"] = item["start"] or ev_at, None, "running"
            elif ev_type == "agent.completed":
                item["end"], item["state"] = ev_at, "completed"
            elif ev_type == "agent.failed":
                item["end"], item["state"] = ev_at, "failed"
    for t in tasks_of:
        nodes = plan_agents(t)
        ids = {n.get("key"): n["agent_id"] for n in nodes}
        for n in nodes:
            aid = n["agent_id"]
            if chosen is not None and aid.startswith("helper:") and aid not in names:
                names[aid] = str(n.get("name") or aid.removeprefix("helper:"))
            if aid in names:
                member[aid] = t
            links = [(d, "data") for d in [*(n.get("depends_on") or []), *(n.get("optional_dependencies") or [])]] + [(n.get("parent_key"), "control")]
            for other, kind in links:
                a, b = ids.get(other), aid
                if a in names and b in names and a != b:
                    plan_edges.setdefault((a, b), {"from": a, "to": b, "count": 0, "kinds": defaultdict(int)})["kinds"][kind] += 1
    present = _agents(shown, names) | (set(member) if chosen else set())
    if chosen is not None:
        for hk, hrun in helper_runs.items():
            if hk in names:
                states.setdefault(hk, "active" if hrun["state"] == "running" else hrun["state"])
                member.setdefault(hk, chosen)
    calls, slow, last_seen = defaultdict(lambda: [0, 0]), defaultdict(list), {}
    for r in shown:
        a = str(r.agent_id) if r.agent_id else ""
        if a and a not in names:
            a = CENTER
        last_seen[a] = r.created_at
        if r.event_type in TOOL_DONE:
            calls[a][r.event_type == "tool.failed"] += 1
        elif r.event_type == "llm.response" and (x := _number(r.latency)) is not None:
            slow[a].append(x / 1000)
    first_seen: dict[str, datetime] = {}
    for a in everyone:                                         # a kind of agent keeps its colour: the order they first appeared in
        role = (a.role or "agent").strip().lower()
        if a is not main and (role not in first_seen or a.created_at < first_seen[role]):
            first_seen[role] = a.created_at
    slots = {role: i for i, role in enumerate(sorted(first_seen, key=first_seen.get))}
    role_of = {str(a.id): (a.role or "agent").strip().lower() for a in everyone}
    def _members(t: Any) -> list[tuple[str, str, str]]:
        if not isinstance(t, Task):
            return [(str(aid), names[str(aid)], role_of[str(aid)]) for aid in (getattr(t, "agent_ids", None) or []) if str(aid) in names]
        out_m: list[tuple[str, str, str]] = []
        for n in plan_agents(t):
            aid = str(n.get("agent_id") or "")
            if aid in names:
                out_m.append((aid, names[aid], role_of.get(aid, "helper" if aid.startswith("helper:") else "agent")))
            elif aid.startswith("helper:"):
                hname = str(n.get("name") or aid.removeprefix("helper:"))
                out_m.append((aid, hname, "helper"))
        return out_m

    work = live_work.work(db, _members, since, _title, known=all_jobs)
    drawn, extra = [], {}
    if not chosen:                                             # drawn by job: what is active, or everything the period had
        pool = [w for w in work if w["agents"] and (show == "all" or w["active"])]
        if show == "all":
            # Keep active work and recent multi-agent finished runs ahead of old paused schedules.
            def _all_rank(w: dict) -> tuple[int, int]:
                st = w.get("state") or ""
                many = len(w.get("agents") or []) > 1
                if st in {"running", "needs_you"}:
                    tier = 0
                elif st in {"watching", "scheduled"}:
                    tier = 1
                elif st == "finished" and many:
                    tier = 2
                elif st == "queued":
                    tier = 3
                elif st == "finished":
                    tier = 4
                elif st in {"failed", "stopped"}:
                    tier = 5
                else:
                    tier = 6
                return (tier, -len(w.get("agents") or []) if tier == 2 else 0)

            pool.sort(key=_all_rank)
        drawn = pool[:MOST_JOBS]
        for w in drawn:
            for a in w["agents"]:
                extra.setdefault(a["id"], a)
                if a["id"] not in role_of:
                    role_of[a["id"]] = a["role"]
                    slots.setdefault(a["role"], len(slots))
        present = set(extra)
    if chosen is not None:
        for aid in list(present):
            role_of.setdefault(aid, "helper" if aid.startswith("helper:") else "agent")
            if aid in helper_runs and (h_last := helper_runs[aid].get("end") or helper_runs[aid].get("start")):
                last_seen.setdefault(aid, h_last)
        if any(role_of[a] == "helper" for a in present):
            slots.setdefault("helper", len(slots))
    size = defaultdict(int)
    for a in present:
        size[role_of[a]] += 1
    kept = set(sorted(size, key=lambda k: (-size[k], k))[:GROUPS if len(size) <= GROUPS else GROUPS - 1])
    group = {a: role_of[a] if role_of[a] in kept else "other" for a in present}
    groups = defaultdict(int)
    for g in group.values():
        groups[g] += 1

    def talk(a: str) -> int:
        return sum(p["count"] for k, p in pairs.items() if a in k)

    def node(a: str, **more) -> dict:
        t = member.get(a)
        return {"id": a, "tasks": sum(calls[a]), "failed_tasks": calls[a][1], "latency": round(m, 2) if (m := _mean(slow[a])) is not None else None,
                "messages": talk(a), "last_seen": _iso(last_seen.get(a)), "job": str(t.id) if t else None, "job_title": _title(t) if t else None, **more}

    nodes = [node(a, label=names[a], role=role_of[a], group=group[a], state=states.get(a, "idle")) for a in sorted(present, key=names.get)] if chosen else [
        node(a, label=x["label"], role=role_of[a], group=group[a], note=x["note"], **_place(a, drawn, states)) for a, x in extra.items()]
    if not chosen:
        for n in nodes:
            n["last_seen"] = n["last_seen"] or extra[n["id"]]["last_seen"]
    edges = {}
    for source in (plan_edges, pairs):
        for k, e in source.items():
            if (k[0] == CENTER and chosen or k[0] in present) and k[1] in present:
                item = edges.setdefault(k, {"from": k[0], "to": k[1], "count": 0, "kinds": defaultdict(int)})
                item["count"] += e["count"]
                for kind, c in e["kinds"].items():
                    item["kinds"][kind] += c
    for w in drawn:                                            # the main agent has jobs, a job has agents; who starts is who waits for nobody in it
        key, own = f"job:{w['id']}", {a["id"] for a in w["agents"]}
        edges[(CENTER, key)] = {"from": CENTER, "to": key, "count": max(1, len(w["task_ids"])), "kinds": {"control": 1}}
        led = {b for a, b in edges if a in own and b in own}
        for a in sorted((own - led) or own):
            edges[(key, a)] = {"from": key, "to": a, "count": max(1, pairs.get((CENTER, a), {"count": 1})["count"]), "kinds": {"control": 1}}
    kinds, taken = [], set()
    for g, n in sorted(groups.items(), key=lambda x: (x[0] == "other", -x[1])):   # its usual colour, unless another kind on the screen has it
        slot = next((c for c in ((slots.get(g, 7) + i) % 8 for i in range(8)) if c not in taken), 7)
        taken.add(slot)
        kinds.append({"key": g, "label": g.replace("_", " ").capitalize(), "count": n, "slot": slot})
    colour = {k["key"]: k["slot"] for k in kinds}
    order = {"communication": 0, "data": 1, "control": 2}
    links = [{"from": e["from"], "to": e["to"], "count": e["count"], "kind": min(e["kinds"], key=lambda k: (order[k] if e["from"] != CENTER else -order[k]))}
             for e in edges.values()]
    working = sum(t.status in LIVE for t in latest)
    center = node(CENTER, label=main.name if main else "Agentoodle", role="main agent", state="active" if (chosen.status in LIVE if chosen else working) else "idle")
    center["messages"] = sum(p["count"] for p in pairs.values())

    # ---- lists beside and below it
    done = defaultdict(int)
    for r in db.execute(select(E.task_id, func.count()).where(E.task_id.in_([t.id for t in latest]), E.event_type.in_(TOOL_DONE)).group_by(E.task_id)):
        done[r[0]] = done[str(r[0])] = r[1]
    jobs = [{"id": str(t.id), "title": _title(t), "status": t.status, "agents": len(plan_agents(t)), "tasks": done[t.id], "created_at": _iso(t.created_at),
             "started_at": _iso(t.started_at), "finished_at": _iso(t.finished_at), "scheduled": bool(t.schedule_id), "schedule_id": str(t.schedule_id) if t.schedule_id else None}
            for t in latest]
    jobs.sort(key=lambda j: j["status"] not in LIVE)           # running ones first; newest first within both
    label = {**names, CENTER: center["label"]}
    talks = [{"from": label[p["from"]], "to": label[p["to"]], "from_id": p["from"], "to_id": p["to"], "messages": p["count"], "kinds": dict(p["kinds"]),
              "from_group": group.get(p["from"], CENTER), "to_group": group.get(p["to"], CENTER),
              "latency": round(m, 2) if (m := _mean(slow[p["to"]])) is not None else None} for p in sorted(pairs.values(), key=lambda p: -p["count"])]
    flow_task = chosen or next((t for t in latest if t.status in LIVE and plan_agents(t)), None) or next((t for t in latest if len(plan_agents(t)) > 1), None)
    flow = _flow(flow_task, plan_agents(flow_task), shown if chosen else _events(db, None, flow_task.id), names, helper_runs=helper_runs if chosen else None) if flow_task else None
    if chosen:
        start, end = _aware(chosen.started_at or chosen.created_at), _aware(chosen.finished_at) or now
    else:
        start, end = since or (_aware(rows[0].created_at) if rows else now - timedelta(hours=24)), now
    return {"now": now.isoformat(), "hours": hours, "scope": {"job": str(chosen.id), "title": _title(chosen), "status": chosen.status} if chosen else None,
            "kpis": _kpis(_figures(rows, period, names), before, {"jobs": sum(w["active"] for w in work), "agents": len({a["id"] for w in work if w["active"] for a in w["agents"]})}),
            "running": working, "jobs": jobs, "work": [{**{k: v for k, v in w.items() if k not in {"agents", "task_ids"}}, "agents": len(w["agents"]), "tasks": sum(done[t] for t in w["task_ids"])} for w in work],
            "graph": {"by": "kind" if chosen else "job", "center": center, "nodes": nodes, "edges": links, "roles": kinds,
                      "groups": kinds if chosen else [{"key": w["id"], "label": w["title"], "count": len(w["agents"]), "state": w["state"], "state_text": w["state_text"], "next_run": w["next_run"],
                                                       "slot": colour[group[max(w["agents"], key=lambda a: [x["role"] for x in w["agents"]].count(a["role"]))["id"]]]} for w in drawn],
                      "left_out": 0 if chosen else sum(1 for w in work if w["agents"] and (show == "all" or w["active"])) - len(drawn)},
            "communications": talks[:200], "flow": flow, "series": _series(shown, start, end)}


@router.get("/agent/{agent_id}")
def agent_detail(agent_id: str, job: UUID | None = None, limit: int = 60, db: Session = Depends(get_db)):
    """The last things one agent did: its log and its tool calls."""
    if ":" in agent_id:
        return _watched(agent_id, min(max(limit, 1), 200), db)
    q = select(E)
    if agent_id == CENTER:
        main = db.scalar(select(Agent.id).where(Agent.is_system.is_(True)))
        q = q.where((E.agent_id.is_(None)) | (E.agent_id == main))
    else:
        try:
            q = q.where(E.agent_id == UUID(agent_id))
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Agent not found") from exc
    if job:
        q = q.where(E.task_id == job)
    limit = min(max(limit, 1), 200)
    log = list(db.scalars(q.order_by(E.created_at.desc()).limit(limit)))
    tools = list(db.scalars(q.where(E.event_type.in_(TOOL_DONE)).order_by(E.created_at.desc()).limit(limit)))
    return {"logs": [{"at": _iso(e.created_at), "type": e.event_type, "level": e.level, "message": e.message} for e in log],
            "tasks": [{"at": _iso(e.created_at), "tool": str((e.details or {}).get("tool") or ""), "ok": e.event_type == "tool.completed",
                       "note": str((e.details or {}).get("error") or "")[:200]} for e in tools]}


def _watched(key: str, limit: int, db: Session) -> dict:
    """What one of the platform's own watchers saw last."""
    from agentoodle.cognition.models import Episode, Investigation
    from agentoodle.overseer.models import WorldItem

    kind, _, ref = key.partition(":")
    log: list[dict] = []
    if kind == "topic":
        log = [{"at": _iso(i.seen_at), "type": i.source, "level": "info", "message": i.title[:300]} for i in db.scalars(
            select(WorldItem).where(WorldItem.topic_id == UUID(ref)).order_by(WorldItem.seen_at.desc()).limit(limit))]
    elif kind == "folder":
        inside = ref.replace("\\", "/").rstrip("/").lower()
        seen = db.scalars(select(Episode).where(Episode.source == "workspace").order_by(Episode.ts.desc()).limit(1500))
        log = [{"at": _iso(e.ts), "type": e.kind, "level": "info", "message": e.summary[:300]} for e in seen if str((e.data or {}).get("path") or "").replace("\\", "/").lower().startswith(inside)][:limit]
    elif kind == "waiting":
        i = db.get(Investigation, UUID(ref))
        log = [{"at": p.get("at"), "type": "waiting", "level": "info", "message": p.get("event", "")} for p in (i.progress if i else [])]
    return {"logs": log, "tasks": []}
