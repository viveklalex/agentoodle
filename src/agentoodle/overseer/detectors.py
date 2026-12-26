"""Deterministic detectors: they do the NOTICING so the LLM only runs when something meaningful happened."""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Task
from agentoodle.overseer.events import task_snapshot
from agentoodle.overseer.models import OverseerEvent
from agentoodle.overseer.settings import get_overseer_settings
from agentoodle.timeutil import aware as _aware


@dataclass
class Finding:
    detector: str
    key: str                      # stable id so the same situation is not re-raised every few seconds
    severity: int
    summary: str
    subject_type: str = ""
    subject_id: str = ""
    event_ids: list[str] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)


def _words(text: str) -> set[str]:
    stop = {"the", "a", "an", "and", "or", "of", "to", "in", "for", "on", "with", "me", "my", "is", "it", "this", "that", "please"}
    return {w for w in re.findall(r"[a-z0-9]{3,}", text.lower()) if w not in stop}


def jaccard(a: str, b: str) -> float:
    x, y = _words(a), _words(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def run_all(db: Session, events: list[OverseerEvent]) -> list[Finding]:
    s = get_overseer_settings()
    now = datetime.now(timezone.utc)
    out: list[Finding] = []
    tasks = task_snapshot(db)

    # 1. stuck agents
    for t in tasks:
        if t["status"] == "running":
            idle = (now - _aware(datetime.fromisoformat(t["last_event"]))).total_seconds() / 60
            if idle >= s.stuck_minutes:
                out.append(Finding("stuck_agent", f"stuck:{t['id']}", 3, f"Job {t['id'][:8]} has made no progress for {idle:.0f} min: {t['prompt'][:120]}",
                                   "task", t["id"], data={"idle_minutes": round(idle, 1), **t}))
    # 2. retry loops
    for t in tasks:
        # Failing the same way twice is a loop. A second attempt alone is not: a job that resumes after a restart, or
        # tries again after one error, is doing what it should.
        errors = t.get("last_errors") or []
        if t["status"] in {"running", "queued"} and len(errors) == 2 and jaccard(errors[0], errors[1]) >= 0.8:
            out.append(Finding("retry_loop", f"retry:{t['id']}:{t['attempts']}", 3,
                               f"Job {t['id'][:8]} failed twice with the same error ({errors[0][:160]}) and is on attempt {t['attempts']}: {t['prompt'][:120]}",
                               "task", t["id"], data=t))
    # 3. duplicate work
    # Whoever has begun to act finishes, and nothing is handed to a job that stands still until the person has said yes: "open google in edge", asked again because the first try
    # was stuck on a question, had just opened it when it was stopped in favour of the stuck one, and no answer came at all (2026-12-26).
    active = [t for t in tasks if t["status"] in {"running", "queued"} and not t.get("merged_into")]
    for i, a in enumerate(active):
        for b in active[i + 1:]:
            sim = jaccard(a["prompt"], b["prompt"])
            if sim >= 0.6:
                keep, dup = sorted([a, b], key=lambda t: (not t.get("acted"), t["status"] != "running"))
                if dup.get("acted") or keep.get("waits_for_person"):
                    continue
                out.append(Finding("duplicate_work", f"dup:{min(a['id'], b['id'])}:{max(a['id'], b['id'])}", 2,
                                   f"Two jobs look like the same work ({sim:.0%} similar): '{a['prompt'][:70]}' and '{b['prompt'][:70]}'",
                                   "task", keep["id"], data={"keep": keep["id"], "duplicates": [dup["id"]], "similarity": round(sim, 2)}))
    # 4-8 from the event window
    by_subject: dict[str, list[OverseerEvent]] = {}
    news: dict[str, list[OverseerEvent]] = {}
    for e in events:
        by_subject.setdefault(f"{e.subject_type}:{e.subject_id}", []).append(e)
        k, msg, d = e.kind.lower(), (e.message or "").lower(), e.data or {}
        if e.source == "guardian" and k in {"agent.blocked", "verdict.deny"} and e.subject_type == "agent":
            out.append(Finding("policy_violation", f"viol:{e.subject_id}:{e.seq}", 4, e.message, "agent", e.subject_id or "", [str(e.id)], d))
        if ("critic" in k or "conflict" in k or d.get("conflict")) and any(w in msg for w in ("contradict", "conflict", "disagree", "inconsistent")):
            out.append(Finding("conflict", f"conflict:{e.subject_id}:{e.seq}", 3, e.message, e.subject_type or "task", e.subject_id or "", [str(e.id)], d))
        if e.source in {"wazuh", "osquery"} and (e.severity >= 4 or k in {"process.unknown", "file.mass_delete", "net.suspicious", "security.alert"}):
            out.append(Finding("security_alert", f"sec:{e.dedupe_key or e.seq}", max(4, e.severity), e.message, e.subject_type or "host",
                               e.subject_id or "", [str(e.id)], {**d, "trigger": "security_alert"}))
        if k in {"system.memory_high", "system.cpu_high", "system.disk_low"}:
            out.append(Finding("resource_pressure", f"res:{k}:{now:%Y%m%d%H}", 3, e.message, "host", "", [str(e.id)], d))
        if e.source in {"gdelt", "bluesky", "rss", "github"} and e.kind == "news.relevant":
            news.setdefault(e.subject_id or "", []).append(e)  # batched per topic below: one think per topic per hour
        if k in {"file.deleted", "file.modified"} and d.get("path"):
            path = str(d["path"]).lower()
            for t in active:
                deps = [str(x).lower() for x in (db.get(Task, uuid.UUID(t["id"])).trigger_json or {}).get("dependencies", [])]
                if path in t["prompt"].lower() or any(path.endswith(x) or x.endswith(path) for x in deps):
                    if d.get("task_id") != t["id"]:
                        out.append(Finding("dependency_violation", f"dep:{t['id']}:{path}", 4,
                                           f"{e.actor or 'Something'} {k.split('.')[1]} {d['path']}, which job {t['id'][:8]} depends on.",
                                           "task", t["id"], [str(e.id)], {"path": d["path"], "by_agent": d.get("agent_id"), "by_task": d.get("task_id")}))
    for topic, evs in news.items():
        titles = [e.message.split(" — relevant to")[0][:100] for e in evs]
        summary = (f"{len(evs)} new item(s) relevant to '{topic}': " + "; ".join(titles[:6]) + (" …" if len(titles) > 6 else ""))
        out.append(Finding("world_change", f"world:{topic}:{now:%Y%m%d%H}", 2, summary, "topic", topic, [str(e.id) for e in evs],
                           {"topic": topic, "items": [{"title": t, "url": (e.data or {}).get("url")} for t, e in zip(titles, evs)][:12],
                            "untrusted_text": True}))
    # error spikes
    for subj, evs in by_subject.items():
        errs = [e for e in evs if e.severity >= 4 and _aware(e.ts) > now - timedelta(minutes=5)]
        if len(errs) >= 5 and subj != "None:None":
            out.append(Finding("error_spike", f"errs:{subj}:{now:%Y%m%d%H}", 3, f"{len(errs)} errors in 5 min for {subj}",
                               subj.split(":")[0], subj.split(":", 1)[1], [str(e.id) for e in errs[:10]]))
    return out


def recent_events(db: Session, minutes: int = 15) -> list[OverseerEvent]:
    since = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    return list(db.scalars(select(OverseerEvent).where(OverseerEvent.ts > since, OverseerEvent.stream == "observation")
                           .order_by(OverseerEvent.seq.asc()).limit(2000)))
