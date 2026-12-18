"""Turn host-collector batches (osquery, ActivityWatch, system metrics) and Wazuh alerts into overseer events."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from agentoodle.overseer.events import emit
from agentoodle.overseer.models import SensorStatus


def _status(db: Session, name: str, healthy: bool = True, detail: str = "") -> None:
    row = db.get(SensorStatus, name) or SensorStatus(name=name, enabled=True)
    row.healthy, row.last_seen, row.detail = healthy, datetime.now(timezone.utc), detail[:500]
    db.add(row)


def sensor_config(db: Session, name: str) -> dict[str, Any]:
    row = db.get(SensorStatus, name)
    return dict(row.config or {}) if row else {}


def ingest(db: Session, batch: dict[str, Any]) -> int:
    """batch = {"source": "osquery|activitywatch|system", "items": [...], "host": "...", "error": "..."}"""
    src = batch.get("source", "")
    if batch.get("error"):
        _status(db, src, False, str(batch["error"]))
        db.commit()
        return 0
    row = db.get(SensorStatus, src)
    if row is not None and not row.enabled:
        return 0                                    # owner switched this sensor off: drop everything
    if src == "screen" and row is None:
        return 0                                    # the screen sensor is opt-in: never on until the owner enables it
    n = 0
    for it in batch.get("items") or []:
        if src == "osquery":
            n += _osquery(db, it)
        elif src == "activitywatch":
            n += _activitywatch(db, it)
        elif src == "system":
            n += _system(db, it)
        elif src == "screen" and it.get("image_b64"):   # described by the local vision model, then discarded
            from agentoodle.overseer.sensors.personal import screen_observation
            n += 1 if screen_observation(db, str(it.pop("image_b64")), str(it.get("title") or "")) else 0
            batch["items"] = []               # the image is deleted once described: only the one-line description is kept
            return n
    _status(db, src, True, f"{n} event(s) in last batch")
    db.commit()
    return n


def _osquery(db: Session, it: dict[str, Any]) -> int:
    kind = it.get("kind", "")
    if kind == "process.started":
        known = it.get("known", True)
        emit(db, source="osquery", kind="process.unknown" if not known else "process.started", actor="Computer Observer",
             severity=4 if not known else 1, subject_type="process", subject_id=str(it.get("pid", "")),
             message=f"{'New unknown' if not known else 'Process'} process started: {it.get('name')} ({it.get('path', '')})",
             data=it, dedupe_key=f"proc:{it.get('name')}:{it.get('path')}" if known else None, commit=False)
        return 1
    if kind == "net.connection":
        sus = bool(it.get("suspicious"))
        if not sus:
            return 0                                  # normal connections are not worth an event
        emit(db, source="osquery", kind="net.suspicious", actor="Computer Observer", severity=4, subject_type="process",
             subject_id=str(it.get("pid", "")), message=f"Unusual connection: {it.get('process')} → {it.get('remote_address')}:{it.get('remote_port')}",
             data=it, dedupe_key=f"net:{it.get('process')}:{it.get('remote_address')}:{it.get('remote_port')}", commit=False)
        return 1
    if kind in {"file.modified", "file.deleted", "file.created"}:
        emit(db, source="osquery", kind=kind, actor="Computer Observer", severity=1, subject_type="file", subject_id=it.get("path"),
             message=f"{kind.split('.')[1].capitalize()}: {it.get('path')}", data=it, dedupe_key=f"{kind}:{it.get('path')}", commit=False)
        return 1
    if kind == "file.mass_delete":
        emit(db, source="osquery", kind="file.mass_delete", actor="Computer Observer", severity=5, subject_type="host",
             message=f"{it.get('count')} files deleted in {it.get('seconds')} s under {it.get('folder')}", data=it, commit=False)
        return 1
    if kind == "app.installed":
        emit(db, source="osquery", kind="app.installed", actor="Computer Observer", severity=3, subject_type="host",
             message=f"New program installed: {it.get('name')} {it.get('version', '')}", data=it,
             dedupe_key=f"app:{it.get('name')}:{it.get('version')}", commit=False)
        return 1
    return 0


def _activitywatch(db: Session, it: dict[str, Any]) -> int:
    """Per-app usage summary. Window titles stay masked unless the owner enabled them for this sensor."""
    allow_titles = bool(sensor_config(db, "activitywatch").get("allow_titles"))
    apps = it.get("apps") or {}
    top = sorted(apps.items(), key=lambda kv: -kv[1])[:5]
    data: dict[str, Any] = {"apps_minutes": dict(top), "afk_minutes": it.get("afk_minutes"), "window_minutes": it.get("window_minutes")}
    if allow_titles:
        data["titles"] = it.get("titles", [])[:10]
    else:
        data["title_hashes"] = [hashlib.sha256(t.encode()).hexdigest()[:10] for t in it.get("titles", [])[:10]]
    emit(db, source="activitywatch", kind="activity.summary", actor="Computer Observer", severity=0, subject_type="owner",
         message="Activity: " + ", ".join(f"{a} {m:.0f} min" for a, m in top), data=data, privacy="sensitive", commit=False)
    return 1


def _system(db: Session, it: dict[str, Any]) -> int:
    n = 0
    mem, cpu, disk = it.get("memory_percent"), it.get("cpu_percent"), it.get("disk_free_percent")
    if mem is not None and mem >= 90:
        emit(db, source="system", kind="system.memory_high", actor="Computer Observer", severity=3, subject_type="host",
             message=f"Memory usage at {mem:.0f}%." + (f" Docker: {it.get('docker_memory_percent'):.0f}%." if it.get("docker_memory_percent") else ""),
             data=it, dedupe_key=f"mem:{int(mem // 5)}", commit=False)
        n += 1
    if cpu is not None and cpu >= 95:
        emit(db, source="system", kind="system.cpu_high", actor="Computer Observer", severity=3, subject_type="host",
             message=f"CPU at {cpu:.0f}%.", data=it, dedupe_key="cpu", commit=False)
        n += 1
    if disk is not None and disk <= 5:
        emit(db, source="system", kind="system.disk_low", actor="Computer Observer", severity=4, subject_type="host",
             message=f"Only {disk:.0f}% disk space left.", data=it, dedupe_key="disk", commit=False)
        n += 1
    return n


# ---------------------------------------------------------------------------------------------- Wazuh
WAZUH_ALERTS = Path("/var/ossec/logs/alerts/alerts.json")   # mounted from the wazuh manager volume (compose profile)


def poll_wazuh(db: Session, path: Path | None = None) -> int:
    p = path or WAZUH_ALERTS
    if not p.exists():
        return 0
    cfg = sensor_config(db, "wazuh")
    offset = int(cfg.get("offset", 0))
    size = p.stat().st_size
    if size < offset:
        offset = 0                                     # rotated
    n = 0
    with p.open("r", encoding="utf-8", errors="replace") as fh:
        fh.seek(offset)
        for line in fh:
            try:
                a = json.loads(line)
            except json.JSONDecodeError:
                continue
            rule = a.get("rule") or {}
            level = int(rule.get("level", 0))
            if level < 5:
                continue
            sev = 5 if level >= 12 else 4 if level >= 8 else 2
            emit(db, source="wazuh", kind="security.alert" if sev >= 4 else "security.notice", actor="Wazuh", severity=sev,
                 subject_type="host", subject_id=(a.get("agent") or {}).get("name"),
                 message=f"Wazuh L{level}: {rule.get('description', '')}" + (f" ({(a.get('syscheck') or {}).get('path')})" if a.get("syscheck") else ""),
                 data={"rule_id": rule.get("id"), "groups": rule.get("groups"), "path": (a.get("syscheck") or {}).get("path"),
                       "location": a.get("location")}, dedupe_key=f"wz:{rule.get('id')}:{(a.get('syscheck') or {}).get('path')}", commit=False)
            n += 1
        offset = fh.tell()
    row = db.get(SensorStatus, "wazuh") or SensorStatus(name="wazuh", enabled=True)
    row.config = {**(row.config or {}), "offset": offset}
    row.healthy, row.last_seen, row.detail = True, datetime.now(timezone.utc), f"{n} alert(s) read"
    db.add(row)
    db.commit()
    return n
