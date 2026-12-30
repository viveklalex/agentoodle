"""EvoMind Privacy-Safe Habit-to-Workflow Detector & Daily Screen-Time Nudge Engine.

Turns repeated owner routines into 1-click scheduled briefing workflows while keeping privacy strict:
1. Source A — Repeated Agentoodle tasks (`tasks` table, finished non-quiet user chat prompts across >= min_days distinct days).
2. Source B — Opt-in ActivityWatch (`overseer_events` where `source="activitywatch", kind="activity.summary"`):
   - Browser/app routines ONLY when `data.titles` is explicitly present (masked `title_hashes` are NEVER reverse-guessed or leaked).
   - Daily screen-time nudges from `data.apps_minutes` (no titles needed!) when any app/site crosses `daily_nudge_minutes`.
3. Persistence: stores dismissed/automated fingerprints and thresholds in `platform_settings` (`key="evomind_habits_state"`).
4. Automation: 1-click `automate_habit()` creates a real scheduled briefing job via `jobs.service.define()`.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.evomind.utils import scrub_secrets
from agentoodle.models import PlatformSetting, Task
from agentoodle.overseer.models import OverseerEvent
from agentoodle.whereabouts import zone as default_zone

SETTINGS_KEY = "evomind_habits_state"
DEFAULT_MIN_DAYS = 3
DEFAULT_LOOKBACK_DAYS = 30
DEFAULT_NUDGE_MINUTES = 60

_SOCIAL_KEYWORDS = (
    "instagram", "youtube", "reddit", "tiktok", "facebook", "twitter", "x.com",
    "snapchat", "reels", "shorts", "twitch", "netflix",
)
_NOISE_TITLES = frozenset({
    "new tab", "home", "search", "settings", "untitled", "loading", "blank",
})
_SITE_RE = re.compile(r"(?i)\b(hacker\s*news|news\.ycombinator|github|gitlab|instagram|youtube|reddit|linkedin|x\.com|twitter|stack\s*overflow|gmail|outlook|notion|linear|clickup|jira|confluence|figma|blinkit|amazon|flipkart|slack|discord|whatsapp)\b")
_STOP_PREFIX_RE = re.compile(r"(?i)^(?:please\s+|can\s+you\s+|could\s+you\s+|show\s+me\s+|give\s+me\s+|tell\s+me\s+|open\s+|check\s+)+")


def _norm_tz(tz_name: str | None) -> tuple[str, ZoneInfo]:
    name = (tz_name or default_zone() or "UTC").strip()
    try:
        return name, ZoneInfo(name)
    except Exception:
        return "UTC", ZoneInfo("UTC")


def _load_state(db: Session) -> dict[str, Any]:
    row = db.get(PlatformSetting, SETTINGS_KEY)
    raw = dict(row.value or {}) if row and isinstance(row.value, dict) else {}
    return {
        "min_days": max(2, min(14, int(raw.get("min_days") or DEFAULT_MIN_DAYS))),
        "lookback_days": max(7, min(90, int(raw.get("lookback_days") or DEFAULT_LOOKBACK_DAYS))),
        "daily_nudge_minutes": max(15, min(600, int(raw.get("daily_nudge_minutes") or DEFAULT_NUDGE_MINUTES))),
        "dismissed": list(raw.get("dismissed") or []),
        "automated": list(raw.get("automated") or []),
    }


def _save_state(db: Session, state: dict[str, Any]) -> None:
    row = db.get(PlatformSetting, SETTINGS_KEY) or PlatformSetting(key=SETTINGS_KEY, value={})
    row.value = {
        "min_days": int(state["min_days"]),
        "lookback_days": int(state["lookback_days"]),
        "daily_nudge_minutes": int(state["daily_nudge_minutes"]),
        "dismissed": list(dict.fromkeys(str(x) for x in state.get("dismissed") or []))[-200:],
        "automated": list(state.get("automated") or [])[-100:],
    }
    db.add(row)
    db.flush()


def update_settings(
    db: Session,
    *,
    min_days: int | None = None,
    daily_nudge_minutes: int | None = None,
    lookback_days: int | None = None,
) -> dict[str, Any]:
    st = _load_state(db)
    if min_days is not None:
        st["min_days"] = max(2, min(14, int(min_days)))
    if daily_nudge_minutes is not None:
        st["daily_nudge_minutes"] = max(15, min(600, int(daily_nudge_minutes)))
    if lookback_days is not None:
        st["lookback_days"] = max(7, min(90, int(lookback_days)))
    _save_state(db, st)
    return {
        "min_days": st["min_days"],
        "lookback_days": st["lookback_days"],
        "daily_nudge_minutes": st["daily_nudge_minutes"],
    }


def _fingerprint(kind: str, key: str) -> str:
    return f"{kind}:{hashlib.sha256(key.encode('utf-8')).hexdigest()[:12]}"


def _normalize_prompt(text: str) -> str:
    cleaned = scrub_secrets(str(text or "")).lower().strip()
    cleaned = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", "<date>", cleaned)
    cleaned = re.sub(r"\b(?:today|todays|today's|yesterday|this morning|tonight|latest|new)\b", "", cleaned)
    cleaned = _STOP_PREFIX_RE.sub("", cleaned)
    cleaned = re.sub(r"[^a-z0-9\s]+", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _extract_title_topic(title: str) -> str:
    raw = scrub_secrets(str(title or "")).strip()
    if not raw:
        return ""
    m = _SITE_RE.search(raw)
    if m:
        hit = re.sub(r"\s+", " ", m.group(1)).strip().lower()
        return {"news.ycombinator": "hacker news", "x.com": "twitter/x"}.get(hit, hit)
    # Strip trailing browser suffix (` - Google Chrome`, ` - Microsoft Edge`, etc.)
    cleaned = re.sub(r"\s*[-|•—]\s*(?:google\s+chrome|microsoft\s+edge|brave|mozilla\s+firefox|safari).*$", "", raw, flags=re.I).strip()
    cleaned = re.sub(r"\s*\(\d+\+?\)\s*", " ", cleaned).strip()
    if len(cleaned) < 4 or cleaned.lower() in _NOISE_TITLES:
        return ""
    return cleaned.lower()[:60]


def _best_hour(hours: list[int]) -> int:
    if not hours:
        return 9
    return Counter(hours).most_common(1)[0][0]


def _is_social_app(name: str) -> bool:
    low = name.lower()
    return any(k in low for k in _SOCIAL_KEYWORDS)


def detect_habits(
    db: Session,
    *,
    min_days: int | None = None,
    days: int | None = None,
    nudge_minutes: int | None = None,
    tz_name: str | None = None,
) -> dict[str, Any]:
    """Scan repeated tasks and opt-in ActivityWatch summaries for automatable routines and screen-time nudges."""
    st = _load_state(db)
    use_min_days = max(2, min(14, int(min_days if min_days is not None else st["min_days"])))
    use_days = max(7, min(90, int(days if days is not None else st["lookback_days"])))
    use_nudge_min = max(15, min(600, int(nudge_minutes if nudge_minutes is not None else st["daily_nudge_minutes"])))
    tz_str, tz = _norm_tz(tz_name)
    now_utc = datetime.now(timezone.utc)
    cutoff = now_utc - timedelta(days=use_days)
    today_local = now_utc.astimezone(tz).date()

    dismissed = set(st["dismissed"])
    automated_ids = {str(a.get("habit_id")) for a in st["automated"] if isinstance(a, dict)}

    # --- Source A: Repeated Agentoodle chat tasks ---
    task_buckets: dict[str, dict[str, Any]] = defaultdict(lambda: {"days": set(), "hours": [], "samples": []})
    tasks = db.scalars(
        select(Task)
        .where(Task.created_at >= cutoff, Task.status == "completed")
        .order_by(Task.created_at.desc())
        .limit(500)
    ).all()
    for t in tasks:
        trig = t.trigger_json or {}
        if trig.get("quiet") or trig.get("type") in {"schedule", "continuous", "watch"}:
            continue
        prompt = str(t.prompt or "").strip()
        if len(prompt) < 6 or len(prompt) > 220:
            continue
        norm = _normalize_prompt(prompt)
        if len(norm) < 5:
            continue
        ts = t.created_at
        if ts is None:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        local_dt = ts.astimezone(tz)
        b = task_buckets[norm]
        b["days"].add(local_dt.date())
        b["hours"].append(local_dt.hour)
        if len(b["samples"]) < 2:
            b["samples"].append(scrub_secrets(prompt)[:180])

    routines: list[dict[str, Any]] = []
    for norm, b in task_buckets.items():
        day_count = len(b["days"])
        if day_count < use_min_days:
            continue
        hid = _fingerprint("task", norm)
        if hid in dismissed or hid in automated_ids:
            continue
        hour = _best_hour(b["hours"])
        sample = b["samples"][0]
        routines.append({
            "habit_id": hid,
            "source": "tasks",
            "title": sample[:72],
            "suggested_name": f"Daily: {sample[:48]}",
            "suggested_prompt": sample,
            "cron": f"0 {hour} * * *",
            "timezone": tz_str,
            "hour_local": hour,
            "distinct_days": day_count,
            "reason": f"You asked this on {day_count} separate days (usually around {hour:02d}:00 {tz_str}).",
        })

    # --- Source B: Opt-in ActivityWatch (routines from allow_titles + screen-time nudges from apps_minutes) ---
    aw_events = db.scalars(
        select(OverseerEvent)
        .where(
            OverseerEvent.source == "activitywatch",
            OverseerEvent.kind == "activity.summary",
            OverseerEvent.ts >= cutoff,
        )
        .order_by(OverseerEvent.ts.desc())
        .limit(1000)
    ).all()

    title_buckets: dict[str, dict[str, Any]] = defaultdict(lambda: {"days": set(), "hours": []})
    today_app_minutes: dict[str, float] = defaultdict(float)
    titles_opted_in = False
    for ev in aw_events:
        d = ev.data if isinstance(ev.data, dict) else {}
        ts = ev.ts
        if ts is None:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        local_dt = ts.astimezone(tz)
        # Screen-time minutes (safe even when titles are masked!)
        if local_dt.date() == today_local and isinstance(d.get("apps_minutes"), dict):
            for app, mins in d["apps_minutes"].items():
                try:
                    today_app_minutes[str(app)] += max(0.0, float(mins))
                except (TypeError, ValueError):
                    pass
        # Browser/window routines ONLY when owner explicitly enabled allow_titles (data.titles present)
        raw_titles = d.get("titles")
        if isinstance(raw_titles, list) and raw_titles:
            titles_opted_in = True
            seen_this_batch: set[str] = set()
            for raw_t in raw_titles[:15]:
                topic = _extract_title_topic(str(raw_t))
                if not topic or topic in seen_this_batch:
                    continue
                seen_this_batch.add(topic)
                tb = title_buckets[topic]
                tb["days"].add(local_dt.date())
                tb["hours"].append(local_dt.hour)

    for topic, tb in title_buckets.items():
        day_count = len(tb["days"])
        if day_count < use_min_days:
            continue
        # Don't propose automating social scrolling apps — those belong in screen-time nudges!
        if _is_social_app(topic):
            continue
        hid = _fingerprint("aw", topic)
        if hid in dismissed or hid in automated_ids:
            continue
        hour = _best_hour(tb["hours"])
        display = topic.title()
        routines.append({
            "habit_id": hid,
            "source": "activitywatch",
            "title": f"Daily {display} briefing",
            "suggested_name": f"Daily {display} briefing",
            "suggested_prompt": f"Check today's top updates on {display}, summarize the key items in a concise briefing, and highlight anything worth reading.",
            "cron": f"0 {hour} * * *",
            "timezone": tz_str,
            "hour_local": hour,
            "distinct_days": day_count,
            "reason": f"You opened {display} on {day_count} separate days (usually around {hour:02d}:00 {tz_str}).",
        })

    nudges: list[dict[str, Any]] = []
    for app, mins in sorted(today_app_minutes.items(), key=lambda kv: -kv[1]):
        if mins < use_nudge_min:
            continue
        # Social/entertainment apps always nudge at threshold; other apps nudge at 2x threshold so coding IDEs don't spam
        threshold = use_nudge_min if _is_social_app(app) else use_nudge_min * 2
        if mins < threshold:
            continue
        nid = _fingerprint(f"nudge:{today_local.isoformat()}", app.lower())
        if nid in dismissed:
            continue
        nudges.append({
            "nudge_id": nid,
            "app": app,
            "minutes_today": round(mins, 1),
            "threshold_minutes": threshold,
            "is_social": _is_social_app(app),
            "message": f"You spent {round(mins)} min on {app} today (above your {threshold} min daily target).",
        })

    routines.sort(key=lambda r: (-r["distinct_days"], r["hour_local"], r["title"]))
    return {
        "ok": True,
        "routines": routines[:20],
        "nudges": nudges[:10],
        "automated": st["automated"][-20:],
        "activitywatch_events": len(aw_events),
        "activitywatch_titles_enabled": titles_opted_in,
        "settings": {
            "min_days": use_min_days,
            "lookback_days": use_days,
            "daily_nudge_minutes": use_nudge_min,
            "timezone": tz_str,
        },
    }


def automate_habit(
    db: Session,
    *,
    habit_id: str,
    name: str,
    prompt: str,
    cron: str,
    timezone_name: str | None = None,
) -> dict[str, Any]:
    """Turn a detected habit into a real scheduled Agentoodle briefing job."""
    from agentoodle.jobs import service as jobs_service

    clean_hid = str(habit_id or "").strip()
    clean_name = scrub_secrets(str(name or "Automated routine")).strip()[:120]
    clean_prompt = scrub_secrets(str(prompt or "")).strip()[:2000]
    clean_cron = str(cron or "0 9 * * *").strip()
    tz_str, _ = _norm_tz(timezone_name)
    if not clean_hid or not clean_prompt:
        return {"ok": False, "error": "habit_id and prompt are required"}

    sched = jobs_service.define(
        db,
        name=clean_name,
        prompt=clean_prompt,
        kind="schedule",
        cron=clean_cron,
        timezone_name=tz_str,
        retain_memory=True,
    )
    st = _load_state(db)
    st["automated"].append({
        "habit_id": clean_hid,
        "schedule_id": str(sched.id),
        "name": clean_name,
        "cron": clean_cron,
        "timezone": tz_str,
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    _save_state(db, st)
    db.add(OverseerEvent(
        source="overseer",
        kind="habit.automated",
        stream="action",
        actor="EvoMind Habits",
        subject_type="schedule",
        subject_id=str(sched.id),
        severity=1,
        message=f"Automated recurring routine: {clean_name} ({clean_cron} {tz_str})",
        data={"habit_id": clean_hid, "schedule_id": str(sched.id), "cron": clean_cron},
    ))
    db.flush()
    return {
        "ok": True,
        "habit_id": clean_hid,
        "schedule_id": str(sched.id),
        "name": clean_name,
        "cron": clean_cron,
        "timezone": tz_str,
    }


def dismiss_habit(db: Session, habit_id: str) -> dict[str, Any]:
    clean_hid = str(habit_id or "").strip()
    if not clean_hid:
        return {"ok": False, "error": "habit_id is required"}
    st = _load_state(db)
    if clean_hid not in st["dismissed"]:
        st["dismissed"].append(clean_hid)
    _save_state(db, st)
    return {"ok": True, "habit_id": clean_hid, "dismissed": True}
