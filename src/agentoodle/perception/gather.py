"""Acquisition: sources that have no store of their own. What they deliver is kept as it came, sealed in the vault, until it was understood (connect.py) and for some time after."""
from __future__ import annotations

import hashlib
import logging
import re
import uuid
from datetime import datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import DateTime, LargeBinary, String, Uuid, delete, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from agentoodle.evomind.seal import opened, sealed
from agentoodle.overseer.vault.store import VaultBase, state_get, state_put, vault_session
from agentoodle.perception import register
from agentoodle.timeutil import aware, now

logger = logging.getLogger("agentoodle.perception")
KEPT = timedelta(days=90)
WEATHER = "https://api.open-meteo.com/v1/forecast"
# The codes of the World Meteorological Organization, table 4677, as the service gives them
SKY = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "freezing fog", 51: "light drizzle", 53: "drizzle", 55: "dense drizzle", 56: "freezing drizzle", 57: "dense freezing drizzle",
       61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "heavy freezing rain", 71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers", 81: "showers", 82: "violent showers",
       85: "light snow showers", 86: "heavy snow showers", 95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with heavy hail"}


class Perceived(VaultBase):
    __tablename__ = "perceived"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source: Mapped[str] = mapped_column(String(40), index=True)
    mark: Mapped[str] = mapped_column(String(64), unique=True)          # the same thing twice is one
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    body: Mapped[bytes] = mapped_column(LargeBinary)
    understood_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)


def keep(vault: Session, source: str, text: str, at: datetime, mark: str, **more: Any) -> bool:
    """One thing that came in, as it is. False: it was here already."""
    from agentoodle.evomind.utils import scrub_everything

    mark = hashlib.sha256(f"{source}|{mark}".encode()).hexdigest()
    if vault.scalar(select(Perceived.id).where(Perceived.mark == mark)) is not None:
        return False
    vault.add(Perceived(source=source, mark=mark, at=at, body=sealed(scrub_everything({"text": text, **more}))))
    vault.flush()
    return True


def waiting(vault: Session) -> list[tuple[Perceived, dict[str, Any]]]:
    return [(p, opened(p.body)) for p in vault.scalars(select(Perceived).where(Perceived.understood_at.is_(None)).order_by(Perceived.at))]


# ------------------------------------------------------------------------------------------------ calendar
def calendar(vault: Session, events: list[dict[str, Any]], when: Any) -> int:
    """`when` writes an event's time for the person. A moved event is a new one."""
    return sum(keep(vault, "calendar", f"{e['summary']}, {when(e)}" + (f", at {e['location']}" if e["location"] else ""), now(), f"{e['uid']}|{e['start']}|{e['summary']}", start=e["start"], end=e["end"]) for e in events)


def planned() -> list[dict[str, Any]]:
    """What stands in the calendar, as it was read last."""
    try:
        with vault_session() as vault:
            return list(state_get(vault, "calendar_events") or [])
    except Exception as exc:  # noqa: BLE001 - the vault is locked: what lies ahead goes on without it
        logger.warning("the calendar could not be read from the vault: %s", type(exc).__name__)
        return []


# ------------------------------------------------------------------------------------------------ browser
def _open_to_all(address: str) -> bool:
    """Whether the address may be asked for by somebody who is not signed in there: nothing of it was cut off, and no part of it looks like a key."""
    return bool(address) and not any(len(p) > 24 and re.search(r"\d", p) and re.search(r"[A-Za-z]", p) and "-" not in p for p in address.split("/")[3:])


def browser(vault: Session, ask: Any = None) -> dict[str, int]:
    """The pages the person looked at since the last time."""
    from agentoodle.cognition.histories import remote
    from agentoodle.mcp_servers import browsed

    since = state_get(vault, "browser_seen") or (now() - timedelta(days=1)).isoformat()
    if ask is None:
        helper = remote()
        ask = (lambda s: helper.ask_files("browsed", {"since": s}, timeout=60)) if helper is not None else browsed.since
    got = ask(since)
    if not got.get("ok"):
        raise RuntimeError(str(got.get("error") or "the computer gave no answer"))
    new = 0
    for p in got["pages"]:
        new += keep(vault, "browser", f"{p['title']} ({p['site']}), looked at {p['times']} time{'' if p['times'] == 1 else 's'}", aware(datetime.fromisoformat(p["last"])), f"{p['site']}|{p['title']}|{p['last'][:10]}",
                    address=p["address"], readable=not p["cut"] and _open_to_all(p["address"]))
    state_put(vault, "browser_seen", got["until"])
    return {"pages": len(got["pages"]), "new": new}


# ------------------------------------------------------------------------------------------------ weather
def weather(db: Session, vault: Session, get: Any = httpx.get) -> dict[str, Any] | None:
    """Now and the next days, for the area. None: the person does not say where they are."""
    from agentoodle import whereabouts

    place = whereabouts.position(db)
    if place["on"] is not True or "latitude" not in place:
        return None
    r = get(WEATHER, params={"latitude": round(place["latitude"], 1), "longitude": round(place["longitude"], 1), "timezone": "auto", "forecast_days": 4,
                             "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m", "daily": "weather_code,temperature_2m_min,temperature_2m_max,precipitation_probability_max"}, timeout=20)
    r.raise_for_status()
    d = r.json()
    c, day = d["current"], d["daily"]
    out = {"at": now().isoformat(), "now": f"{SKY.get(c['weather_code'], 'unknown sky')}, {c['temperature_2m']:.0f} °C (feels like {c['apparent_temperature']:.0f}), wind {c['wind_speed_10m']:.0f} km/h",
           "days": [{"day": t, "sky": SKY.get(day["weather_code"][i], ""), "from": day["temperature_2m_min"][i], "to": day["temperature_2m_max"][i], "rain_percent": day["precipitation_probability_max"][i]} for i, t in enumerate(day["time"])]}
    state_put(vault, "weather", out)
    return out


def weather_now() -> dict[str, Any]:
    """As it was asked for last; {} when it is not known or too old to be true."""
    try:
        with vault_session() as vault:
            known = state_get(vault, "weather") or {}
    except Exception:  # noqa: BLE001 - good to know, no more
        return {}
    return known if known and aware(datetime.fromisoformat(known["at"])) > now() - timedelta(hours=6) else {}


# ------------------------------------------------------------------------------------------------ one round
def round_(db: Session, vault: Session) -> dict[str, Any]:
    """Every source that is on and has to be asked; one that fails is said on its line and leaves the others alone."""
    out: dict[str, Any] = {}

    def one(key: str, work: Any, says: Any) -> None:
        if not register.is_on(db, key):
            return
        try:
            got = work()
            out[key] = got
            register.alive(db, key, got is not None, says(got))
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s could not be read: %s", key, type(exc).__name__)
            register.alive(db, key, False, _why(key, exc))

    one("browser", lambda: browser(vault), lambda g: f"{g['pages']} page(s) looked at, {g['new']} new")
    one("weather", lambda: weather(db, vault), lambda g: "Location access is off: Profile" if g is None else g["now"])
    out["silent"] = register.watch(db)
    vault.execute(delete(Perceived).where(Perceived.understood_at < now() - KEPT))
    return {k: v for k, v in out.items() if v}


def _why(key: str, exc: Exception) -> str:
    said = str(exc)
    if key == "browser" and ("nknown tool" in said or "browsed" in said):
        return "The program on your computer is an older one: restart it once."
    if isinstance(exc, httpx.HTTPError):
        return "The service did not answer; it is asked again with the next round."          # its address holds the area
    return said[:300]
