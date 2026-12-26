"""Where the owner is, as far as their own device says it: the time zone, and the country that belongs to it. Found out by itself, nothing is set.

The browser tells the zone each time a page of the platform is opened, so it changes when the owner travels. Nobody outside is asked and no position is taken:
the country comes from the zone, from the table that every computer has. The town stays unknown unless the owner says it.
"""
from __future__ import annotations

import time
from functools import lru_cache
from importlib.resources import files
from typing import Any
from zoneinfo import available_timezones

from sqlalchemy.orm import Session

KEY = "owner_place"
_HELD = 60                                      # seconds a process trusts what it read
_last: dict[str, Any] = {"at": 0.0, "zone": ""}


@lru_cache(maxsize=1)
def _tables() -> tuple[dict[str, str], dict[str, str]]:
    """(other name of a zone -> its name today, zone -> country)"""
    base = files("tzdata") / "zoneinfo"
    try:
        links = {p[2]: p[1] for line in (base / "tzdata.zi").read_text(encoding="utf-8").splitlines() if (p := line.split()) and p[0] == "L" and len(p) > 2}
        names = dict(line.split("\t")[:2] for line in (base / "iso3166.tab").read_text(encoding="utf-8").splitlines() if line and line[0] != "#")
        lands = {p[2]: names.get(p[0], "") for line in (base / "zone.tab").read_text(encoding="utf-8").splitlines() if line and line[0] != "#" and len(p := line.split("\t")) > 2}
    except (OSError, ValueError):
        return {}, {}
    return links, lands


def proper(zone: str | None) -> str:
    """The zone by its name of today, or "" when there is none of this name."""
    zone = str(zone or "").strip()
    if zone not in available_timezones():
        return ""
    links, lands = _tables()
    return zone if zone in lands else links.get(zone, zone)


def country(zone: str | None) -> str:
    return _tables()[1].get(proper(zone), "")


def seen(db: Session, zone: str | None) -> bool:
    """The owner's device says where it is. True when that is another zone than before."""
    from agentoodle.models import PlatformSetting

    zone = proper(zone)
    if not zone:
        return False
    row = db.get(PlatformSetting, KEY)
    if row is not None and (row.value or {}).get("zone") == zone:
        return False
    if row is None:
        db.add(PlatformSetting(key=KEY, value={"zone": zone}))
    else:
        row.value = {"zone": zone, "before": (row.value or {}).get("zone")}
    db.commit()
    _last.update(at=0.0)
    return True


def zone() -> str:
    """The owner's time zone: what they said themself, else what their device says, else what is set, else that of this computer."""
    if time.monotonic() - _last["at"] < _HELD and _last["zone"]:
        return _last["zone"]
    from agentoodle.config import get_settings

    found = ""
    try:
        from agentoodle.agents.fundamentals import load_profile
        from agentoodle.db import SessionLocal
        from agentoodle.models import PlatformSetting

        with SessionLocal() as db:
            row = db.get(PlatformSetting, KEY)
            found = proper(load_profile(db).get("timezone")) or proper((row.value or {}).get("zone") if row is not None else "")
    except Exception:  # noqa: BLE001 — no database yet: the settings and the computer still know
        pass
    if not found:
        found = proper(get_settings().default_timezone)
    if not found:
        try:
            import tzlocal

            found = proper(tzlocal.get_localzone_name())
        except Exception:  # noqa: BLE001
            pass
    _last.update(at=time.monotonic(), zone=found or "UTC")
    return _last["zone"]


def text(profile: dict[str, Any]) -> str:
    """For whoever works for the owner; what the owner said about their place comes first."""
    if profile.get("location"):
        return ""
    where = country(zone())
    return f"Where they are, as their device says: {where} (the town is not known; only a request that depends on it needs a word about that). " if where else ""
