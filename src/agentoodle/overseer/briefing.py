"""Morning (and on-demand) briefings built from real records only."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import AgentSchedule, IntegrationItem, Task
from agentoodle.overseer import clients
from agentoodle.overseer.models import (AgentTrust, OverseerMessage, OverseerBriefing, OverseerDecision, OverseerEvent, OverseerProposal, OwnerApproval,
                                        WorldItem)
from agentoodle.overseer.settings import get_overseer_settings


def facts(db: Session, start: datetime, end: datetime) -> dict[str, Any]:
    tasks = list(db.scalars(select(Task).where(Task.updated_at >= start, Task.updated_at <= end)))
    props = list(db.scalars(select(OverseerProposal).where(OverseerProposal.created_at >= start, OverseerProposal.created_at <= end)))
    return {
        "completed": [{"id": str(t.id)[:8], "prompt": t.prompt[:100]} for t in tasks if t.status == "completed"],
        "failed": [{"id": str(t.id)[:8], "prompt": t.prompt[:100], "error": (t.error or "")[:120]} for t in tasks if t.status == "failed"],
        "blocked": [{"id": str(t.id)[:8], "prompt": t.prompt[:100], "why": (t.error or "")[:120]} for t in tasks if t.status in {"blocked", "needs_configuration"}],
        "suspended_agents": [r.name for r in db.scalars(select(AgentTrust).where(AgentTrust.state == "suspended"))],
        "merges": sum(len((p.result or {}).get("merged") or []) for p in props if p.action == "merge_tasks" and p.status == "executed"),
        "interventions": [f"{p.action} {p.target[:8]} → {p.status}" for p in props if p.action != "notify_owner"][:20],
        "decisions": len(list(db.scalars(select(OverseerDecision.id).where(OverseerDecision.created_at >= start, OverseerDecision.created_at <= end)))),
        "world": [{"title": w.title[:140], "source": w.source, "url": w.url} for w in db.scalars(
            select(WorldItem).where(WorldItem.seen_at >= end - timedelta(hours=max(24, (end - start).total_seconds() / 3600)),
                                    WorldItem.relevance >= 0.5).order_by(WorldItem.relevance.desc()).limit(6))],
        "pending_approvals": len(list(db.scalars(select(OverseerProposal.id).where(OverseerProposal.status == "awaiting_approval")))),
        # What the Overseer itself noticed (security, resources, agent problems) and what it did about it.
        "noticed": [{"what": (d.situation or "").split("] ", 1)[-1][:140], "trigger": d.trigger, "did": (d.chosen or "")[:80]}
                    for d in db.scalars(select(OverseerDecision).where(OverseerDecision.created_at >= start, OverseerDecision.created_at <= end)
                                        .order_by(OverseerDecision.created_at.desc()).limit(8))],
        # Looking ahead: reminders and scheduled jobs in the next 24 h, jobs that look stuck, agents whose trust moved.
        "upcoming": [{"id": str(s_.id)[:8], "name": s_.name[:80], "when": s_.next_run_at.isoformat(),
                      "kind": "reminder" if (s_.plan_json or {}).get("action") == "notify" else "scheduled job",
                      "what": ((s_.plan_json or {}).get("message") or s_.prompt or "")[:140]}
                     for s_ in db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True), AgentSchedule.next_run_at <= end + timedelta(hours=24))
                                          .order_by(AgentSchedule.next_run_at).limit(10))],
        "long_running": [{"id": str(t.id)[:8], "prompt": t.prompt[:100], "since": t.updated_at.isoformat()} for t in db.scalars(
            select(Task).where(Task.status == "running", Task.updated_at < end - timedelta(hours=1)).limit(5))],
        "trust_moves": [{"agent": r.name, "trust": round(r.trust, 2), "ok": r.successes, "failed": r.failures} for r in db.scalars(
            select(AgentTrust).where(AgentTrust.subject != "overseer", AgentTrust.updated_at >= start)) if abs(r.trust - 0.5) >= 0.05][:6],
        # Routine notes the Overseer kept for the briefing instead of interrupting the owner.
        "digest": [m.text[:240] for m in db.scalars(select(OverseerMessage).where(
            OverseerMessage.thread == "digest", OverseerMessage.created_at >= start, OverseerMessage.created_at <= end)
            .order_by(OverseerMessage.created_at.desc()).limit(15))],
        "found": _found(db),
        **_more_facts(db, start, end),
        "serious_alerts": len(list(db.scalars(select(OverseerEvent.seq).where(OverseerEvent.ts >= start, OverseerEvent.ts <= end,
                                                                               OverseerEvent.severity >= 4)))),
    }


def _found(db: Session, limit: int = 5) -> list[dict[str, Any]]:
    """What it found out on its own and kept for a briefing instead of interrupting."""
    from agentoodle.cognition.models import Suggestion

    rows = db.scalars(select(Suggestion).where(Suggestion.status == "open", Suggestion.delivery == "briefing").order_by(Suggestion.score.desc()).limit(limit))
    return [{"id": str(s.id), "title": s.title, "text": s.body[:500]} for s in rows]


def template(f: dict[str, Any], kind: str) -> str:
    greet = {"morning": "Good morning. I monitored your workspace overnight.", "evening": "Good evening. This was your day."}.get(kind, "Here is what happened.")
    lines = [greet, "",
             f"- {len(f['completed'])} job(s) completed, {len(f['failed'])} failed.",
             f"- Agents suspended: {', '.join(f['suspended_agents']) or 'none'}.",
             f"- Duplicate jobs merged: {f['merges']}.",
             f"- Blocked jobs: {len(f['blocked'])}." + (" " + "; ".join(b['prompt'][:50] for b in f['blocked'][:3]) if f['blocked'] else ""),
             f"- Relevant outside developments: {len(f['world'])}." + ("".join(f"\n  • {w['title']} ({w['source']})" for w in f['world'][:3])),
             f"- Decisions waiting for you: {f['pending_approvals']}."]
    if f.get("found"):
        lines += ["", "What I found for you:"] + [f"  • {x['title']}" for x in f["found"]]
    if f["noticed"]:
        lines += ["", f"What I noticed ({len(f['noticed'])}):"] + [f"  • [{n['trigger']}] {n['what']} → {n['did'] or 'no action'}" for n in f["noticed"][:5]]
    if f.get("upcoming"):
        lines += ["", "Coming up (next 24 h):"] + [f"  • {u['when'][11:16]} UTC — {u['kind']}: {u['what'] or u['name']}" for u in f["upcoming"][:6]]
    if f.get("long_running"):
        lines += ["", "Running for over an hour (may be stuck):"] + [f"  • {t['id']} {t['prompt'][:70]}" for t in f["long_running"]]
    if f.get("trust_moves"):
        lines += ["", "Agent trust: " + "; ".join(f"{t['agent']} {t['trust']} ({t['ok']}✓/{t['failed']}✗)" for t in f["trust_moves"])]
    if f["serious_alerts"]:
        lines += ["", f"{f['serious_alerts']} serious alert(s) (severity 4+) — see Live Intelligence for details."]
    elif not f["failed"] and not f["suspended_agents"] and not f["pending_approvals"]:
        lines += ["", "Everything else is under control."]
    return "\n".join(lines)


async def generate(db: Session, kind: str = "adhoc", hours: int = 12, brain=None) -> OverseerBriefing:
    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=hours)
    f = facts(db, start, end)
    text = template(f, kind)
    if brain is not None:
        composed = await compose(f, kind, brain)
        if composed:
            prepare(composed)
            f["composed"] = composed
            text = render_composed(composed, kind) + "\n\n— — —\nThe record (exact numbers):\n" + text
    b = OverseerBriefing(kind=kind, period_start=start, period_end=end, text=text, facts=f)
    db.add(b)
    if kind != "adhoc":                                       # told now: the next briefing brings new ones
        from agentoodle.cognition.models import Suggestion

        for x in f.get("found") or []:
            db.get(Suggestion, __import__("uuid").UUID(x["id"])).delivery = "told"
    db.commit()
    return b


SETTINGS_KEY = "briefing_settings"


def briefing_settings(db: Session) -> dict[str, Any]:
    """The owner's briefing settings (Briefings page), falling back to the OVERSEER_* environment defaults."""
    from agentoodle.models import PlatformSetting

    s = get_overseer_settings()
    out = {"enabled": True, "hour": s.briefing_hour_local, "evening_hour": 19, "timezone": s.timezone}
    row = db.get(PlatformSetting, SETTINGS_KEY)
    if row and isinstance(row.value, dict):
        out.update({k: v for k, v in row.value.items() if k in out and v is not None})
    return out


def save_briefing_settings(db: Session, patch: dict[str, Any]) -> dict[str, Any]:
    from sqlalchemy.orm.attributes import flag_modified

    from agentoodle.models import PlatformSetting

    clean: dict[str, Any] = {}
    if "enabled" in patch:
        clean["enabled"] = bool(patch["enabled"])
    if "hour" in patch:
        hour = int(patch["hour"])
        if not 0 <= hour <= 23:
            raise ValueError("hour must be 0-23")
        clean["hour"] = hour
    if "evening_hour" in patch:                               # 24 = no evening summary
        clean["evening_hour"] = max(0, min(24, int(patch["evening_hour"])))
    if patch.get("timezone"):
        ZoneInfo(str(patch["timezone"]))  # raises for an unknown zone
        clean["timezone"] = str(patch["timezone"])
    row = db.get(PlatformSetting, SETTINGS_KEY)
    if row is None:
        db.add(PlatformSetting(key=SETTINGS_KEY, value=clean))
    else:
        row.value = {**(row.value or {}), **clean}
        flag_modified(row, "value")
    db.commit()
    return briefing_settings(db)


def due(cfg: dict[str, Any], now_local: datetime) -> bool:
    """Due from the chosen hour until the end of that day, so a briefing missed while the platform was down or busy
    still arrives later the same day (once: the caller checks today's briefing)."""
    return bool(cfg.get("enabled", True)) and now_local.hour >= int(cfg.get("hour", 8))


async def maybe_briefing(db: Session, brain) -> None:
    cfg = briefing_settings(db)
    now_local = datetime.now(ZoneInfo(cfg["timezone"]))
    if not due(cfg, now_local):
        return
    day_start = now_local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    sent = set(db.scalars(select(OverseerBriefing.kind).where(OverseerBriefing.created_at >= day_start)))
    kind = "evening" if now_local.hour >= int(cfg.get("evening_hour", 19)) else "morning"
    if kind in sent:
        return
    if kind == "evening":                                     # a day on which nothing happened needs no summary
        f = facts(db, day_start, datetime.now(timezone.utc))
        if not (f["completed"] or f["failed"] or f["blocked"] or f["found"]):
            return
    b = await generate(db, kind, 12, brain)
    clients.propose_and_execute(action="notify_owner", params={"title": f"Overseer {kind} briefing", "message": b.text,
                                                               "thread": "briefings"}, reason=f"{kind} briefing")



def _more_facts(db: Session, start: datetime, end: datetime) -> dict[str, Any]:
    """Wider signals: messages, overdue items, the Overseer's own completed work, what changed overnight."""
    out: dict[str, Any] = {}
    try:
        items = list(db.scalars(select(IntegrationItem).where(IntegrationItem.created_at >= start).order_by(IntegrationItem.created_at.desc()).limit(300)))
        out["messages_in"] = [{"from": (i.author or "?")[:60], "where": (i.container_name or i.namespace)[:60], "type": i.item_type,
                               "text": (i.text or "")[:140]} for i in items if i.direction == "in"][:8]
        # unanswered: a conversation whose latest item is incoming and older than 4 h
        last: dict[str, IntegrationItem] = {}
        for i in db.scalars(select(IntegrationItem).where(IntegrationItem.created_at >= end - timedelta(days=7)).order_by(IntegrationItem.created_at)):
            last[i.container_id or i.external_id] = i
        out["unanswered"] = [{"from": (i.author or "?")[:60], "where": (i.container_name or i.namespace)[:60], "text": (i.text or "")[:140],
                              "since": i.created_at.isoformat()} for i in last.values()
                             if i.direction == "in" and i.created_at and _aware(i.created_at) < end - timedelta(hours=4)][:6]
    except Exception:  # noqa: BLE001 - no integrations configured
        db.rollback()
        out["messages_in"], out["unanswered"] = [], []
    try:
        from agentoodle.overseer.commitments import collect
        c = collect(db)
        out["waiting_on_me"] = [x for x in c["waiting_on_me"] if x["kind"] != "reply"][:8]   # replies are covered by 'unanswered'
        out["waiting_on_others"] = c["waiting_on_others"][:8]
    except Exception:  # noqa: BLE001
        db.rollback()
        out["waiting_on_me"], out["waiting_on_others"] = [], []
    out["overdue"] = [{"name": s_.name[:80], "was_due": s_.next_run_at.isoformat(), "what": ((s_.plan_json or {}).get("message") or s_.prompt or "")[:140]}
                      for s_ in db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True), AgentSchedule.next_run_at < end - timedelta(hours=1)).limit(6))]
    out["waiting_jobs"] = [{"id": str(t.id)[:8], "prompt": t.prompt[:100], "status": t.status} for t in db.scalars(
        select(Task).where(Task.status.in_(["queued", "waiting_approval", "paused"]), Task.created_at < end - timedelta(hours=12)).limit(6))]
    out["autonomous_work"] = [{"action": p.action, "target": (p.target or "")[:60], "why": (p.reason or "")[:120]} for p in db.scalars(
        select(OverseerProposal).where(OverseerProposal.created_at >= start, OverseerProposal.status == "executed",
                                       OverseerProposal.action != "notify_owner").limit(10))]
    try:
        from agentoodle.overseer.vault.memory_engine import history
        from agentoodle.overseer.vault.store import vault_session
        with vault_session() as vdb:
            out["memory_changes"] = [{"action": h["action"], "ts": h["ts"]} for h in history(vdb, 50) if h["ts"] >= start.isoformat()
                                     and h["action"] in {"create", "merge", "split", "archive"}][:8]
    except Exception:  # noqa: BLE001
        out["memory_changes"] = []
    try:   # what it understands about the owner: gaps worth asking about, new areas, changed preferences
        from agentoodle.overseer.vault.coverage import preference_changes, snapshot
        from agentoodle.overseer.vault.store import vault_session
        with vault_session() as vdb:
            snap = snapshot(vdb) or {}
            changed = [c for c in preference_changes(vdb, days=max(1, (end - start).days + 1)) if c["when"] >= start.date().isoformat()]
        asks = [{"area": a["name"], "ask": a["ask"]} for g in snap.get("groups", []) for a in g["areas"]
                if a.get("ask") and a["level"] == "empty"]
        try:
            from agentoodle.overseer.vault.store import state_get
            with vault_session() as vdb:
                wd = state_get(vdb, "world_digest") or {}
            out["world_impacts"] = wd.get("impacts", []) if (wd.get("at") or "") >= start.isoformat() else []
        except Exception:  # noqa: BLE001
            out["world_impacts"] = []
        out["understanding"] = {"gaps_to_ask_about": asks[:3], "areas_proposed": [p["name"] for p in snap.get("proposals", [])],
                                "preferences_changed": changed[:5], "my_notes": (snap.get("notes") or [])[:5]
                                if (snap.get("notes_at") or "") >= start.isoformat() else []}
    except Exception:  # noqa: BLE001
        out["understanding"] = {}
    try:   # self-check, forecasts, plans
        from agentoodle.overseer import plans as plans_mod
        from agentoodle.overseer.reasoning import calibration, predictions
        from agentoodle.overseer.vault.quality import links, review_questions
        from agentoodle.overseer.vault.store import vault_session
        with vault_session() as vdb:
            prs = predictions(vdb, 40)
            out["thinking"] = {
                "still_true": [q["statement"] for q in review_questions(vdb, 5)],
                "contradictions": [f"“{c['a']['text'][:100]}” vs “{c['b']['text'][:100]}”" for c in links(vdb, "contradiction", "open", 3)],
                "news_about_you": [x["note"][:220] for x in links(vdb, "world_link", None, 10) if x["created_at"] >= start.isoformat()][:3],
                "forecasts_checked": [f"“{x['statement'][:120]}” ({x['probability']:.0%}) → {x['status']}" for x in prs
                                      if x["status"] != "open" and x["detail"] is not None and x["resolution"]][:3],
                "forecasts_new": [f"“{x['statement'][:120]}” {x['probability']:.0%}" for x in prs if x["created_at"] >= start.isoformat()][:3],
                "calibration": calibration(vdb)["summary"]}
        out["thinking"]["plan_checkins"] = [f"{p_['goal'][:80]}: {e['what'][:140]}" for p_ in plans_mod.plans(db)
                                            for e in p_["log"] if e["at"] >= start.isoformat() and "Checked" in e["what"]][:4]
    except Exception:  # noqa: BLE001
        out["thinking"] = {}
    return out


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


COMPOSE = """You are the owner's Overseer — their chief of staff. Write today's briefing from the SOURCES only.
Think like a sharp human assistant: what happened, what changed, what needs attention, commitments approaching,
what is overdue, opportunities, decisions waiting, what they might have forgotten, what they expect (their own stated
expectations, standards and past rejections from 'owner memory'), what you did on your own, and one thing they should know.
Those are IDEAS, not a template: choose the sections that matter TODAY (2–7 of them), name them yourself, skip empty ones,
order by importance. Use an emoji in a section title when it helps scanning (not on every line).
Reply JSON only:
{"headline": "one line", "sections": [{"title": "…", "items": [{"text": "…", "source": "S#"}]}],
 "recommended_actions": [{"text": "a concrete next step", "source": "S#",
     "action": "draft_message|create_reminder|ask_agent|create_internal_task|none",
     "params": {}}],
 "one_thing": {"text": "the single most important thing to know", "source": "S#"} or null}
Action params (pick the one that PREPARES the step; "none" when it is only advice):
  draft_message: {"to": "name/address from the sources", "subject": "...", "body": "full draft text", "channel": "email|chat"}
  create_reminder: {"message": "...", "when": "e.g. 'tomorrow 9am' or 'in 2 hours'"}
  ask_agent: {"agent": "exact agent name from the sources", "question": "..."}
  create_internal_task: {"prompt": "what the agents should research/prepare"}
Rules: every item cites one source id that supports it; never invent names, numbers, dates, emails or events;
recommended actions are proposals — never claim they were done unless the source is 'autonomous work'."""


def _sources(f: dict[str, Any]) -> list[dict[str, str]]:
    src: list[dict[str, str]] = []

    seen: set[str] = set()

    def add(kind: str, text: str) -> None:
        key = " ".join(text.lower().split())[:160]
        if key in seen:   # the same observation recorded twice must not appear twice in the briefing
            return
        seen.add(key)
        src.append({"id": f"S{len(src) + 1}", "kind": kind, "text": text[:240]})
    add("activity", f"{len(f['completed'])} job(s) completed, {len(f['failed'])} failed, {len(f['blocked'])} blocked in this period")
    for t in f["completed"][:5]:
        add("job completed", t["prompt"])
    for t in f["failed"]:
        add("job failed", f"{t['prompt']} — {t['error']}")
    for t in f["blocked"] + f.get("long_running", []) + f.get("waiting_jobs", []):
        add("job stuck/waiting", t["prompt"])
    if f["pending_approvals"]:
        add("decision waiting", f"{f['pending_approvals']} action(s) waiting for your approval")
    for u in f.get("upcoming", []):
        add(f"upcoming {u['kind']}", f"{u['when']}: {u['what'] or u['name']}")
    for o in f.get("overdue", []):
        add("overdue", f"was due {o['was_due']}: {o['what'] or o['name']}")
    for m in f.get("messages_in", []):
        add("message received", f"{m['type']} from {m['from']} in {m['where']}: {m['text']}")
    for m in f.get("unanswered", []):
        add("unanswered message", f"from {m['from']} in {m['where']} since {m['since']}: {m['text']}")
    for x in f.get("waiting_on_me", []):
        add(f"waiting on you ({x['kind']})", f"{x['what']} — for {x['age']}")
    for x in f.get("waiting_on_others", []):
        add(f"waiting on others ({x['kind']})", f"{x['who']}: {x['what']} — for {x['age']}")
    for x in f.get("found", []):
        add("found out on its own for the owner", f"{x['title']}: {x['text']}")
    for w in f.get("world", []):
        add("news", f"{w['title']} ({w['source']})")
    grouped: dict[str, list[str]] = {}
    for n in f.get("noticed", []):   # one line per thing noticed, with everything done about it
        grouped.setdefault(f"[{n['trigger']}] {n['what']}", []).append(n["did"] or "no action")
    for what, did in grouped.items():
        add("observation", f"{what} → {', '.join(dict.fromkeys(did))}")
    for a in f.get("autonomous_work", []):
        add("autonomous work", f"{a['action']} {a['target']}: {a['why']}")
    for t in f.get("trust_moves", []):
        add("agent trust", f"{t['agent']} trust {t['trust']} ({t['ok']} ok / {t['failed']} failed)")
    if f.get("memory_changes"):
        add("memory", f"your memory was re-organised {len(f['memory_changes'])} time(s) (new/merged/split domains)")
    u = f.get("understanding") or {}
    for c in u.get("preferences_changed", []):
        add("preference", f"you changed a preference: was '{c['was']}', now '{c['now']}'")
    for n in u.get("my_notes", []):
        add("understanding", f"my study of your world: {n}")
    for i in f.get("world_impacts") or []:
        add("world", f"{'⚠️ ' if i['severity'] >= 3 else ''}in the world: {i['note']}")
    for g in u.get("gaps_to_ask_about", []):
        add("gap", f"I know nothing yet about your {g['area']}; I could ask: {g['ask']}")
    if u.get("areas_proposed"):
        add("understanding", "I proposed new areas for your world model: " + ", ".join(u["areas_proposed"]))
    th = f.get("thinking") or {}
    for q in th.get("still_true", []):
        add("still true?", f"is this still true? “{q[:140]}”")
    for c in th.get("contradictions", []):
        add("self-check", f"these cannot both be true: {c}")
    for n in th.get("news_about_you", []):
        add("world", n)
    for x in th.get("forecasts_checked", []):
        add("forecast", f"checked: {x}")
    for x in th.get("forecasts_new", []):
        add("forecast", f"new: {x}")
    for x in th.get("plan_checkins", []):
        add("plan", x)
    if th.get("forecasts_checked"):
        add("forecast", th.get("calibration", ""))
    if f.get("serious_alerts"):
        add("alerts", f"{f['serious_alerts']} serious alert(s) of severity 4+")
    try:   # owner knowledge — only from memory domains the owner allowed the Overseer to ANALYSE
        from agentoodle.overseer.vault.understanding import constraints_for
        for line in (constraints_for("expectations, standards, preferences, rejected approaches, people, projects, deadlines, goals",
                                     limit=12, permission="analyse") or "").splitlines():
            add("owner memory", line.lstrip("- "))
    except Exception:  # noqa: BLE001
        pass
    return src


async def compose(f: dict[str, Any], kind: str, brain) -> dict[str, Any] | None:
    src = _sources(f)
    r = await brain.llm_json(COMPOSE, json.dumps({"kind": kind, "SOURCES": src}), max_tokens=1400)
    if not r:
        return None
    ids = {x["id"]: x for x in src}

    def ok(i: Any) -> bool:
        return isinstance(i, dict) and i.get("source") in ids and bool(str(i.get("text") or "").strip())
    secs = []
    for sec in r.get("sections") or []:
        if isinstance(sec, dict) and str(sec.get("title") or "").strip():
            items, used = [], set()
            for i in sec.get("items") or []:
                k = " ".join(str(i.get("text") if isinstance(i, dict) else "").lower().split())
                if ok(i) and k not in used:
                    used.add(k)
                    items.append(i)
            items = items[:6]
            if items:
                secs.append({"title": str(sec["title"])[:60], "items": items})
    acts = []
    for i in [i for i in r.get("recommended_actions") or [] if ok(i)][:5]:
        if i.get("action") not in PREPARE_ACTIONS:
            i["action"] = "none"
        if not isinstance(i.get("params"), dict):
            i["params"] = {}
        acts.append(i)
    out = {"headline": str(r.get("headline") or "")[:160], "sections": secs[:7], "recommended_actions": acts,
           "one_thing": r.get("one_thing") if ok(r.get("one_thing")) else None, "sources": src}
    return out if secs else None


def render_composed(c: dict[str, Any], kind: str) -> str:
    lines = [("GOOD MORNING — DAILY INTELLIGENCE" if kind == "morning" else "BRIEFING") + (f"\n{c['headline']}" if c["headline"] else "")]
    for n, sec in enumerate(c["sections"], 1):
        lines += ["", f"{n}. {sec['title']}"] + [f"  • {i['text']}" for i in sec["items"]]
    if c["recommended_actions"]:
        lines += ["", "Recommended actions"] + [f"  {k}. {i['text']}{_status_note(i)}" for k, i in enumerate(c["recommended_actions"], 1)]
    if c["one_thing"]:
        lines += ["", "One thing you should know", f"  {c['one_thing']['text']}"]
    return "\n".join(lines)



PREPARE_ACTIONS = {"draft_message", "create_reminder", "ask_agent", "create_internal_task"}


def prepare(c: dict[str, Any]) -> None:
    """Turn each recommended action into a real proposal. The Guardian decides with YOUR permission settings:
    ALLOW → the Overseer prepares it now (shows under autonomous work), APPROVAL → a one-click card for you,
    DENY → it stays a suggestion you can trigger yourself."""
    for i in c.get("recommended_actions", []):
        a = i.get("action")
        if a not in PREPARE_ACTIONS:
            i["status"] = "suggestion"
            continue
        prm = dict(i.get("params") or {})
        target = str(prm.pop("agent", "") or "") if a == "ask_agent" else ""
        if a == "ask_agent" and not target:
            i["status"] = "suggestion"
            continue
        try:
            res = clients.propose_and_execute(action=a, target=target, params=prm, reason=f"briefing: {i['text'][:200]}")
        except Exception as exc:  # noqa: BLE001
            res = {"verdict": "DENY", "reasons": [str(exc)]}
        i["proposal_id"], i["verdict"] = res.get("proposal_id"), res.get("verdict")
        ex = res.get("execution") or {}
        if res.get("verdict") == "ALLOW":
            i["status"] = "done" if ex.get("status") in {"executed", "ok", None} and not ex.get("error") else "failed"
            i["result"] = (ex.get("result") or {}).get("summary") if isinstance(ex.get("result"), dict) else ex.get("summary")
        elif res.get("verdict") == "APPROVAL":
            i["status"] = "awaiting your approval"
        else:
            i["status"] = "suggestion"
            i["why_not_automatic"] = "; ".join(res.get("reasons") or [])[:200]


def _status_note(i: dict[str, Any]) -> str:
    st = i.get("status")
    if st == "done":
        return f"  ✅ prepared{(': ' + str(i['result'])[:100]) if i.get('result') else ''}"
    if st == "awaiting your approval":
        return "  ⏳ one click in Approvals"
    if st == "failed":
        return "  ⚠️ tried, failed"
    return ""
