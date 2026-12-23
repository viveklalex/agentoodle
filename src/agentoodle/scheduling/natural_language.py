from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from agentoodle.scheduling.cron import trigger as cron_trigger
from agentoodle.whereabouts import zone


# A one-time schedule: runs at next_run_at once, then switches itself off.
ONCE = "@once"


@dataclass(frozen=True)
class ParsedSchedule:
    cron_expression: str
    timezone: str
    description: str


class NaturalLanguageScheduler:
    """Deterministic parser for common recurring schedules, backed by APScheduler."""

    _MERIDIEM_TIME = re.compile(r"\b(?:at\s*)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", re.I)
    _24H_TIME = re.compile(r"\b(?:at\s+)?([01]?\d|2[0-3]):([0-5]\d)\b", re.I)
    _HOUR_TIME = re.compile(r"\b(?:at\s+)?(\d{1,2})\s*(?:o'clock|hours?)\b", re.I)

    def parse(self, prompt: str, timezone_name: str = "") -> ParsedSchedule | None:
        text, timezone_name = prompt.lower(), timezone_name or zone()
        interval = self._interval(text, timezone_name)
        if interval:
            return interval
        cadence = self._cadence(text)
        if not cadence:
            return None
        time_match = self._MERIDIEM_TIME.search(text)
        if time_match:
            hour = int(time_match.group(1))
            minute = int(time_match.group(2) or 0)
            meridiem = time_match.group(3).lower()
            if not 1 <= hour <= 12:
                return None
            hour = hour % 12 + (12 if meridiem == "pm" else 0)
        else:
            time_match = self._24H_TIME.search(text)
            if time_match:
                hour, minute = int(time_match.group(1)), int(time_match.group(2))
            else:
                time_match = self._HOUR_TIME.search(text)
                if not time_match:
                    # Common natural phrasing such as "every day at 9".
                    bare_hour = re.search(r"\b(?:at\s+)(\d{1,2})\b", text)
                    if not bare_hour:
                        return None
                    hour, minute = int(bare_hour.group(1)), 0
                else:
                    hour, minute = int(time_match.group(1)), 0
            if not 0 <= hour <= 23:
                return None

        day, description = cadence
        cron = f"{minute} {hour} * * {day}"
        try:
            tz = ZoneInfo(timezone_name)
            cron_trigger(cron, timezone=tz)
        except Exception:
            timezone_name = zone()
            cron_trigger(cron, timezone=ZoneInfo(timezone_name))
        return ParsedSchedule(cron, timezone_name, f"{description} at {hour:02d}:{minute:02d} ({timezone_name})")

    @staticmethod
    def _interval(text: str, timezone_name: str) -> ParsedSchedule | None:
        """"every 5 minutes", "every 2 hours", "hourly", "every minute" -> step cron (minimum 1 minute)."""
        match = re.search(r"\bevery\s+(\d{1,3}|a|one|an)?\s*(minutes?|mins?|hours?|hrs?)\b", text)
        if match:
            raw = match.group(1)
            count = 1 if raw in (None, "a", "an", "one") else int(raw)
            unit = "minute" if match.group(2).startswith("m") else "hour"
        elif "hourly" in text or "every hour" in text:
            count, unit = 1, "hour"
        else:
            return None
        if unit == "minute":
            if not 1 <= count <= 59:
                return None
            cron = "* * * * *" if count == 1 else f"*/{count} * * * *"
        else:
            if not 1 <= count <= 23:
                return None
            cron = "0 * * * *" if count == 1 else f"0 */{count} * * *"
        try:
            cron_trigger(cron, timezone=ZoneInfo(timezone_name))
        except Exception:
            timezone_name = "UTC"
        return ParsedSchedule(cron, timezone_name, f"Every {count} {unit}{'s' if count > 1 else ''}")

    @staticmethod
    def _cadence(text: str) -> tuple[str, str] | None:
        if any(token in text for token in ("every weekday", "every weekdays", "weekdays", "on weekdays")):
            return "mon-fri", "Every weekday"
        for weekday, aliases in {
            "mon": ("every monday", "each monday", "every mon"),
            "tue": ("every tuesday", "each tuesday", "every tue"),
            "wed": ("every wednesday", "each wednesday", "every wed"),
            "thu": ("every thursday", "each thursday", "every thu"),
            "fri": ("every friday", "each friday", "every fri"),
            "sat": ("every saturday", "each saturday", "every sat"),
            "sun": ("every sunday", "each sunday", "every sun"),
        }.items():
            if any(alias in text for alias in aliases):
                return weekday, f"Every {weekday.title()}"
        if any(token in text for token in ("every week", "weekly")):
            return "mon", "Every week (Monday)"
        # Do not silently convert unsupported intervals such as "every 2 days"
        # into a daily schedule. The MVP accepts daily/weekly/weekday cron forms.
        if re.search(r"\bevery\s+\d+\s+(?:minutes?|hours?|days?|weeks?)\b", text):
            return None
        if any(token in text for token in ("every day", "each day", "daily", "everyday")):
            return "*", "Every day"
        return None

    @staticmethod
    def next_run(cron_expression: str, timezone_name: str, run_at: str | None = None) -> datetime:
        tz = ZoneInfo(timezone_name)
        if cron_expression == ONCE:
            when = datetime.fromisoformat(str(run_at))
            when = when.replace(tzinfo=tz) if when.tzinfo is None else when
            return max(when.astimezone(timezone.utc), datetime.now(timezone.utc))
        trigger = cron_trigger(cron_expression, timezone=tz)
        next_fire = trigger.get_next_fire_time(None, datetime.now(tz))
        if next_fire is None:
            raise ValueError("Could not calculate the next scheduled run")
        return next_fire.astimezone(timezone.utc)


natural_language_scheduler = NaturalLanguageScheduler()
