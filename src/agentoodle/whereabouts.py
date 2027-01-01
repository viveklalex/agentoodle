"""Where the owner is, as far as their own device says it: the time zone, and the country that belongs to it. Found out by itself, nothing is set.

The browser tells the zone each time a page of the platform is opened, so it changes when the owner travels. The country comes from the zone, from the table that every computer has.

The position is taken only when the owner has switched that on in their profile. Their computer says it (mcp_servers/position.py). Every agent then reads the rough area, and gets the exact place by
the tool person_location when a request needs it, so that it does not go to the model's service with every request. Switched off, what was known of it is deleted.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from functools import lru_cache
from importlib.resources import files
from typing import Any
from zoneinfo import available_timezones

from sqlalchemy.orm import Session

KEY = "owner_place"
POSITION = "owner_position"
OLD = 600                                       # seconds after which the position is taken anew when a page is opened
logger = logging.getLogger(__name__)
_taking = threading.Lock()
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


# ------------------------------------------------------------------------------------------------ the position, when the owner shares it
def here(t: datetime | None) -> str:
    """A time as the person's own clock shows it."""
    from zoneinfo import ZoneInfo

    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(ZoneInfo(zone())).strftime("%a %d %b %Y, %H:%M") if t else ""


def position(db: Session) -> dict[str, Any]:
    from agentoodle.evomind import personal

    return {"on": False, **personal.read(POSITION, db)}


def _keep(value: dict[str, Any], only_when_on: bool = False) -> dict[str, Any]:
    from agentoodle.db import SessionLocal
    from agentoodle.evomind import personal

    with SessionLocal() as db:
        row = personal.held(db, POSITION, "highly_sensitive")
        if only_when_on and not (row.value or {}).get("on"):
            return {"on": False}                           # switched off while the computer was being asked: nothing is kept
        row.value = value
        db.commit()
    personal.only_the_last(POSITION)                       # where they were before is not kept
    return value


def shared() -> bool:
    from agentoodle.db import SessionLocal

    try:
        with SessionLocal() as db:
            return position(db)["on"] is True
    except Exception:  # noqa: BLE001 - not known to be shared is not shared
        return False


def share(on: bool) -> dict[str, Any]:
    """The owner's switch. Off: what was known goes."""
    _keep({"on": bool(on)})
    return take() if on else {"on": False}


def _ask() -> dict[str, Any]:
    from agentoodle.cognition.histories import remote
    from agentoodle.mcp_servers import position as here

    helper = remote()
    try:
        return helper.ask_files("position", {}, timeout=40) if helper is not None else here.now()
    except Exception as exc:  # noqa: BLE001 - the helper is not there, or an older one
        logger.warning("the position could not be asked for: %s", type(exc).__name__)
        return {"ok": False, "error": "The helper on the computer did not answer."}


def take() -> dict[str, Any]:
    """Ask the computer now. When it cannot say, the last known place stays, with its time."""
    from agentoodle.db import SessionLocal

    if not shared():
        return {"on": False}
    got = _ask()
    with SessionLocal() as db:
        before = position(db)
    if got.get("ok"):
        value = {"on": True, **{k: got.get(k) for k in ("latitude", "longitude", "accuracy_m", "by", "at")}}
    else:
        value = {**before, "on": True, "error": str(got.get("error") or "The computer could not say where it is.")}
    return _keep(value, only_when_on=True)


def _age(known: dict[str, Any]) -> float:
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(str(known["at"]).replace("Z", "+00:00"))).total_seconds()
    except (KeyError, ValueError, TypeError):
        return float("inf")


def follow() -> None:
    """A page was opened: is the owner still where they were?"""
    from agentoodle.db import SessionLocal

    with SessionLocal() as db:
        known = position(db)
    if known["on"] and _age(known) > OLD and _taking.acquire(blocking=False):
        try:
            take()
        finally:
            _taking.release()


def look() -> dict[str, Any]:
    """For an agent: the exact place, asked for at this moment."""
    known = take()
    if not known["on"]:
        return {"ok": False, "error": "The person does not share their location. They can switch it on in their Profile, under Location access. Do not find it out another way."}
    if "latitude" not in known:
        return {"ok": False, "error": known.get("error")}
    out = {"ok": True, **{k: known.get(k) for k in ("latitude", "longitude", "accuracy_m", "at")}, "country": country(zone())}
    from agentoodle.perception.gather import weather_now

    if sky := weather_now():
        out["weather_in_this_area"] = sky
    return {**out, "note": f"This is where they last were, at the time given. Now it could not be found out: {known['error']}"} if known.get("error") else out


def _area() -> str:
    from agentoodle.db import SessionLocal

    try:
        with SessionLocal() as db:
            known = position(db)
        if not known["on"] or "latitude" not in known:
            return ""
        when = datetime.fromisoformat(str(known["at"]).replace("Z", "+00:00"))
        return (f"Where they are, as their computer said on {when:%d %B %Y at %H:%M} UTC; they share it with you: {country(zone())}, around latitude {known['latitude']:.1f}, longitude {known['longitude']:.1f} "
                "(rounded to some 10 km: enough for the town or region, the weather, the news). For what needs the exact place, such as something near them or a way, use the action person_location. ")
    except Exception:  # noqa: BLE001 - then it is not told
        return ""


def text(profile: dict[str, Any]) -> str:
    """For whoever works for the owner; what the owner said about their place comes first."""
    if area := _area():
        return area
    if profile.get("location"):
        return ""
    where = country(zone())
    return f"Where they are, as their device says: {where} (the town is not known; only a request that depends on it needs a word about that). " if where else ""
