"""Perception of the owner's real world: calendar, email, messages and (opt-in) the screen.

Everything here is READ-ONLY and private: what it reads is kept in the encrypted vault and fed to the owner's memory
through the memory engine, where sensitive things are HELD until the owner allows them and anything observed (not
stated by the owner) stays an "observation" that needs confirmation.

  calendar  ICS links or files (OVERSEER_CALENDAR_ICS="url-or-path, url-or-path", or the sensor config "sources").
            Google Calendar: Settings → your calendar → "Secret address in iCal format". Outlook: Publish calendar → ICS.
            Upcoming events (next OVERSEER_CALENDAR_DAYS = 14) are learned as time-limited facts.
  email     IMAP, read-only (BODY.PEEK, nothing is marked read or changed): OVERSEER_IMAP_HOST, OVERSEER_IMAP_USER,
            OVERSEER_IMAP_PASSWORD (an APP password), optional OVERSEER_IMAP_SENT ("[Gmail]/Sent Mail" / "Sent").
            Learns who wrote about what (sender + subject, never bodies) and tracks replies for follow-up plans.
  messages  Chats from integrations already connected in Agentoodle (e.g. Telegram). OFF until the owner enables it.
  screen    The host agent sends a screenshot every few minutes; the local vision model says what kind of work is on
            screen (app + activity, never message contents, numbers or personal data); the image is never stored.
            OFF until the owner enables the "screen" sensor AND starts the host agent with --screen.
"""
from __future__ import annotations

import email
import email.header
import email.utils
import hashlib
import imaplib
import logging
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.overseer.models import SensorStatus
from agentoodle.timeutil import now as _now
from agentoodle.overseer.sensors.computer import sensor_config as config
from agentoodle.whereabouts import zone

logger = logging.getLogger("agentoodle.overseer.personal")
UA = {"User-Agent": "Agentoodle-Overseer/1.0 (local assistant)"}
CALENDARS = "calendar_links"                # who has such a link can read the calendar: it lies in the vault


def _status(db: Session, name: str, healthy: bool, detail: str) -> None:
    row = db.get(SensorStatus, name) or SensorStatus(name=name, enabled=True)
    row.healthy, row.detail, row.last_seen = healthy, detail[:500], _now()
    db.add(row)


def enabled(db: Session, name: str, default: bool) -> bool:
    row = db.get(SensorStatus, name)
    return row.enabled if row is not None else default


# ============================================================================================ calendar (ICS)
def _unfold(text: str) -> list[str]:
    out: list[str] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def _ics_time(value: str, params: str) -> tuple[datetime | None, bool]:
    v = value.strip()
    try:
        if "VALUE=DATE" in params or re.fullmatch(r"\d{8}", v):
            d = datetime.strptime(v[:8], "%Y%m%d")
            return d.replace(tzinfo=timezone.utc), True
        if v.endswith("Z"):
            return datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc), False
        dt = datetime.strptime(v[:15], "%Y%m%dT%H%M%S")
        tz = re.search(r"TZID=([^;:]+)", params)
        if tz:
            try:
                from zoneinfo import ZoneInfo
                return dt.replace(tzinfo=ZoneInfo(tz.group(1))).astimezone(timezone.utc), False
            except Exception:  # noqa: BLE001
                pass
        return dt.replace(tzinfo=timezone.utc), False
    except ValueError:
        return None, False


def _unescape(s: str) -> str:
    return s.replace("\\n", " ").replace("\\N", " ").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\").strip()


def parse_ics(text: str) -> list[dict[str, Any]]:
    """VEVENTs → [{uid, summary, location, start, end, all_day, rrule}]. Weekly/daily RRULEs are expanded later."""
    events, cur = [], None
    for line in _unfold(text):
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT" and cur is not None:
            if cur.get("start"):
                events.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            head, value = line.split(":", 1)
            name, _, params = head.partition(";")
            if name == "DTSTART":
                cur["start"], cur["all_day"] = _ics_time(value, params)
            elif name == "DTEND":
                cur["end"], _ = _ics_time(value, params)
            elif name in ("SUMMARY", "LOCATION", "UID", "RRULE", "STATUS"):
                cur[name.lower()] = _unescape(value)[:300]
    return events


def _expand(ev: dict[str, Any], start: datetime, end: datetime) -> list[datetime]:
    """Occurrences of an event inside [start, end): plain events, and DAILY/WEEKLY rules (others: first only)."""
    s0: datetime = ev["start"]
    rule = ev.get("rrule") or ""
    if not rule:
        return [s0] if start <= s0 < end else []
    freq = re.search(r"FREQ=(\w+)", rule)
    step = {"DAILY": timedelta(days=1), "WEEKLY": timedelta(weeks=1)}.get(freq.group(1) if freq else "", None)
    until_m = re.search(r"UNTIL=(\d{8}(?:T\d{6}Z?)?)", rule)
    until = _ics_time(until_m.group(1), "")[0] if until_m else None
    count_m = re.search(r"COUNT=(\d+)", rule)
    if step is None:
        return [s0] if start <= s0 < end else []
    out, t, n = [], s0, 0
    while t < end and n < 800:
        if until and t > until or count_m and n >= int(count_m.group(1)):
            break
        if t >= start:
            out.append(t)
        t += step
        n += 1
    return out


def calendar_sources(db: Session) -> list[str]:
    env = [x.strip() for x in os.environ.get("OVERSEER_CALENDAR_ICS", "").split(",") if x.strip()]
    from agentoodle.evomind import personal

    return env + [str(x) for x in (config(db, "calendar").get("sources") or []) + (personal.read(CALENDARS, db).get("links") or []) if str(x).strip()]


def read_calendar(db: Session, days: int | None = None) -> list[dict[str, Any]]:
    days = days or int(os.environ.get("OVERSEER_CALENDAR_DAYS", "14") or 14)
    start, end = _now() - timedelta(hours=2), _now() + timedelta(days=days)
    out = []
    for src in calendar_sources(db):
        try:
            if re.match(r"(?i)^(https?|webcal)://", src):
                text = httpx.get(re.sub(r"(?i)^webcal://", "https://", src), headers=UA, timeout=30, follow_redirects=True).text
            else:
                text = Path(src).read_text(encoding="utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"cannot read calendar {'link' if '://' in src else src}: {type(exc).__name__}") from exc
        for ev in parse_ics(text):
            if (ev.get("status") or "").upper() == "CANCELLED":
                continue
            dur = (ev["end"] - ev["start"]) if ev.get("end") else timedelta(hours=1)
            for t in _expand(ev, start, end):
                out.append({"uid": ev.get("uid") or ev.get("summary", ""), "summary": ev.get("summary") or "(no title)",
                            "location": ev.get("location") or "", "start": t.isoformat(), "end": (t + dur).isoformat(),
                            "all_day": bool(ev.get("all_day"))})
    out.sort(key=lambda e: e["start"])
    return out


def _fmt_when(e: dict[str, Any], tzname: str) -> str:
    from zoneinfo import ZoneInfo
    try:
        tz = ZoneInfo(tzname)
    except Exception:  # noqa: BLE001
        tz = timezone.utc
    s = datetime.fromisoformat(e["start"]).astimezone(tz)
    if e["all_day"]:
        return s.strftime("%a %d %b %Y (all day)")
    return s.strftime("%a %d %b %Y %H:%M") + "–" + datetime.fromisoformat(e["end"]).astimezone(tz).strftime("%H:%M")


# ============================================================================================ email (IMAP)
def _hdr(v: str | None) -> str:
    if not v:
        return ""
    return "".join((t.decode(enc or "utf-8", errors="replace") if isinstance(t, bytes) else t)
                   for t, enc in email.header.decode_header(v)).strip()


def imap_configured() -> bool:
    return all(os.environ.get(k, "").strip() for k in ("OVERSEER_IMAP_HOST", "OVERSEER_IMAP_USER", "OVERSEER_IMAP_PASSWORD"))


def read_email(days: int = 3, limit: int = 60) -> list[dict[str, Any]]:
    """Headers only (From/To/Subject/Date), read-only. direction: in (INBOX) | out (Sent)."""
    host = os.environ["OVERSEER_IMAP_HOST"].strip()
    user, pw = os.environ["OVERSEER_IMAP_USER"].strip(), os.environ["OVERSEER_IMAP_PASSWORD"].strip()
    since = (date.today() - timedelta(days=days)).strftime("%d-%b-%Y")
    out: list[dict[str, Any]] = []
    m = imaplib.IMAP4_SSL(host, int(os.environ.get("OVERSEER_IMAP_PORT", "993") or 993), timeout=30)
    try:
        m.login(user, pw)
        for folder, direction in (("INBOX", "in"), (os.environ.get("OVERSEER_IMAP_SENT", "").strip(), "out")):
            if not folder:
                continue
            typ, _ = m.select(f'"{folder}"', readonly=True)        # readonly: nothing is changed on the server
            if typ != "OK":
                continue
            typ, data = m.search(None, "SINCE", since)
            ids = (data[0].split() if typ == "OK" and data and data[0] else [])[-limit:]
            for i in ids:
                typ, msg = m.fetch(i, "(BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE MESSAGE-ID IN-REPLY-TO)])")
                if typ != "OK" or not msg or not isinstance(msg[0], tuple):
                    continue
                h = email.message_from_bytes(msg[0][1])
                when = email.utils.parsedate_to_datetime(h.get("Date")) if h.get("Date") else None
                out.append({"id": (h.get("Message-ID") or hashlib.sha1(msg[0][1]).hexdigest()).strip()[:200],
                            "direction": direction, "from": _hdr(h.get("From"))[:200], "to": _hdr(h.get("To"))[:300],
                            "subject": _hdr(h.get("Subject"))[:300], "in_reply_to": (h.get("In-Reply-To") or "").strip()[:200],
                            "at": (when.astimezone(timezone.utc) if when and when.tzinfo else _now()).isoformat()})
    finally:
        try:
            m.logout()
        except Exception:  # noqa: BLE001
            pass
    return out


def contacts_match(who: str, text: str) -> bool:
    """'Priya' matches 'Priya Sharma <priya@freightlane.com>'; an email address matches exactly."""
    who = who.strip().lower()
    t = text.lower()
    if not who:
        return False
    if "@" in who:
        return who in t
    return all(re.search(r"(?<![\w])" + re.escape(w) + r"(?![\w])", t) for w in who.split())


# ============================================================================================ messages (integrations)
def read_messages(main_db: Session, hours: float = 26, limit: int = 80) -> list[dict[str, Any]]:
    from agentoodle.models import IntegrationItem
    since = _now() - timedelta(hours=hours)
    return [{"id": str(i.id), "direction": i.direction, "who": i.author or i.container_name or "?", "where": i.container_name or i.namespace,
             "text": (i.text or "")[:300], "at": (i.occurred_at or i.created_at).isoformat()}
            for i in main_db.scalars(select(IntegrationItem).where(IntegrationItem.created_at >= since)
                                     .order_by(IntegrationItem.created_at.desc()).limit(limit))]


# ============================================================================================ screen (opt-in)
SCREEN = ("Describe in ONE short sentence what kind of work is on this screen: the application and the activity "
          "(e.g. 'Editing Python code in VS Code', 'Reading a news site in a browser', 'In a video call'). Do NOT copy any "
          "text, names, numbers, message contents, email addresses or personal data from the screen.")


def describe_screen(image_b64: str) -> str:
    from agentoodle.llm import llamacpp, registry
    target = registry.role_target("vision")
    if target is None and not registry.local_default_allowed():
        raise RuntimeError("No vision model is chosen in the Model registry")
    payload = {"messages": [{"role": "user", "content": SCREEN, "images": [image_b64]}], "stream": False,
               "options": {"temperature": 0.1, "num_predict": 60}}
    if target is not None and target.adapter == "openai":       # the Model registry's vision model
        registry.take_sync(target)
        r = httpx.post(target.url("chat/completions"), headers=target.headers(), timeout=180,
                       json=llamacpp.to_openai({**payload, "model": target.model}, target))
        r.raise_for_status()
        text = str(llamacpp.from_openai(r.json(), target.model)["message"]["content"]).strip().split("\n")[0][:200]
    else:
        model = target.model if target is not None else os.environ.get("OVERSEER_VISION_MODEL", "qwen2.5vl:3b")
        base = (target.base_url if target is not None else os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434")).rstrip("/")
        r = httpx.post(f"{base}/api/chat", json={**payload, "model": model}, timeout=180)
        r.raise_for_status()
        text = str(((r.json() or {}).get("message") or {}).get("content") or "").strip().split("\n")[0][:200]
    # last line of defence: drop anything that looks like an address, number or handle
    return re.sub(r"\S+@\S+|\b\d[\d ,.:/-]{3,}\b|@\w+", "…", text)


def screen_observation(main_db: Session, image_b64: str, title: str = "") -> dict[str, Any] | None:
    """Called by the ingest endpoint for source 'screen'. Image is described and discarded."""
    from agentoodle.overseer.events import emit
    if not enabled(main_db, "screen", False):
        return None
    try:
        what = describe_screen(image_b64)
    except Exception as exc:  # noqa: BLE001
        _status(main_db, "screen", False, f"vision model failed: {type(exc).__name__}")
        main_db.commit()
        return None
    emit(main_db, source="screen", kind="activity.screen", actor="Computer Observer", severity=0, subject_type="owner",
         message=f"On screen: {what}", data={"what": what}, privacy="sensitive")
    _status(main_db, "screen", True, f"last: {what[:80]}")
    main_db.commit()
    return {"what": what}


# ============================================================================================ the poll
async def poll(main_db: Session, vdb: Session) -> dict[str, Any]:
    """Read every enabled source and teach the owner's memory what is new. Returns counts per source."""
    from agentoodle.overseer.vault.memory_engine import ingest
    from agentoodle.overseer.vault.store import state_get, state_put
    from agentoodle.perception.gather import calendar as take_in
    tz = zone()
    seen: dict[str, str] = state_get(vdb, "perceived", {}) or {}
    out: dict[str, Any] = {}

    # calendar → time-limited facts, plus the full upcoming list (for what-if, briefings, plans)
    if calendar_sources(main_db) and enabled(main_db, "calendar", True):
        try:
            evs = read_calendar(main_db)
            state_put(vdb, "calendar_events", evs)
            take_in(vdb, evs, lambda e: _fmt_when(e, tz))
            new = [e for e in evs if hashlib.sha1(f"{e['uid']}|{e['start']}|{e['summary']}".encode()).hexdigest()[:16] not in seen][:15]
            if new:
                text = "From the owner's calendar (upcoming events; each fact is temporary and ends when the event ends):\n" + "\n".join(
                    f"- {e['summary']} on {_fmt_when(e, tz)}" + (f" at {e['location']}" if e["location"] else "") for e in new)
                await ingest(vdb, text, source="calendar", actor="overseer")
                for e in new:
                    seen[hashlib.sha1(f"{e['uid']}|{e['start']}|{e['summary']}".encode()).hexdigest()[:16]] = e["end"]
            out["calendar"] = {"upcoming": len(evs), "learned": len(new)}
            _status(main_db, "calendar", True, f"ok · {len(evs)} upcoming event(s), {len(new)} new")
        except Exception as exc:  # noqa: BLE001
            _status(main_db, "calendar", False, str(exc)[:300])
    # email → who wrote about what (headers only), and reply tracking for plans/commitments
    if imap_configured() and enabled(main_db, "email", True):
        try:
            mails = read_email()
            keep = {m["id"]: m for m in (state_get(vdb, "email_items", []) or []) + mails}
            items = sorted(keep.values(), key=lambda m: m["at"])[-400:]
            state_put(vdb, "email_items", items)
            new = [m for m in mails if "e:" + m["id"][:60] not in seen and m["direction"] == "in"][:20]
            if new:
                text = "Emails the owner received (sender and subject only; observed, not stated by the owner):\n" + "\n".join(
                    f"- From {m['from']}: {m['subject']}" for m in new)
                await ingest(vdb, text, source="email", actor="overseer")
            for m in mails:
                seen["e:" + m["id"][:60]] = m["at"]
            out["email"] = {"read": len(mails), "learned": len(new)}
            _status(main_db, "email", True, f"ok · {len(mails)} message header(s), {len(new)} new")
        except Exception as exc:  # noqa: BLE001
            _status(main_db, "email", False, f"{type(exc).__name__}: {str(exc)[:200]}")
    # messages from connected chat integrations (opt-in)
    if enabled(main_db, "messages", False):
        try:
            msgs = [m for m in read_messages(main_db) if "m:" + m["id"] not in seen]
            if msgs:
                text = "Messages in the owner's connected chats (observed, not stated by the owner):\n" + "\n".join(
                    f"- [{m['where']}] {'(owner) ' if m['direction'] == 'out' else ''}{m['who']}: {m['text'][:200]}" for m in msgs[:30])
                await ingest(vdb, text, source="messages", actor="overseer")
                for m in msgs:
                    seen["m:" + m["id"]] = m["at"]
            out["messages"] = {"learned_from": len(msgs)}
            _status(main_db, "messages", True, f"ok · {len(msgs)} new message(s)")
        except Exception as exc:  # noqa: BLE001
            _status(main_db, "messages", False, f"{type(exc).__name__}: {str(exc)[:200]}")
    # screen: summarise the day's screen observations into one behaviour observation
    if enabled(main_db, "screen", False):
        from agentoodle.overseer.models import OverseerEvent
        last = seen.get("screen_summary")
        if not last or _now() - datetime.fromisoformat(last) > timedelta(hours=12):
            obs = [e.message.removeprefix("On screen: ") for e in main_db.scalars(select(OverseerEvent).where(
                OverseerEvent.kind == "activity.screen", OverseerEvent.ts >= _now() - timedelta(hours=12)))]
            if len(obs) >= 3:
                from collections import Counter
                top = Counter(obs).most_common(5)
                await ingest(vdb, "What the owner's screen showed over the last 12 hours (observed): " +
                             "; ".join(f"{w} ({n}×)" for w, n in top), source="behaviour", actor="overseer")
                out["screen"] = {"observations": len(obs)}
            seen["screen_summary"] = _now().isoformat()
    cutoff = (_now() - timedelta(days=30)).isoformat()
    seen = {k: v for k, v in seen.items() if v >= cutoff or k == "screen_summary"}
    state_put(vdb, "perceived", seen)
    vdb.commit()
    main_db.commit()
    return out
