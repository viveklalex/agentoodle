"""Five-field cron as everybody writes it: weekday 0 and 7 are Sunday, 1 is Monday. The scheduling library counts Monday as 0, so a job for Monday
ran on Tuesday and "weekdays" ran from Tuesday to Saturday. Every cron text of the platform is read here."""
from __future__ import annotations

import re

from apscheduler.triggers.cron import CronTrigger

DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")


def _weekdays(field: str) -> str:
    """The weekday field with names in place of numbers (names mean the same day everywhere)."""
    if not re.search(r"\d", field):
        return field
    days: list[str] = []
    for part in field.lower().split(","):
        span, _, step = part.partition("/")
        first, dash, last = span.partition("-")
        number = lambda t: DAYS.index(t[:3]) if t[:3] in DAYS else int(t)  # noqa: E731
        if span == "*":
            low, high = 0, 6
        else:
            low = number(first)
            high = number(last) if dash else (6 if step else low)
        if not (0 <= low <= 7 and 0 <= high <= 7):
            raise ValueError(f"'{field}' is no weekday: 0 or 7 is Sunday, 1 is Monday")
        high += 7 if high < low else 0                      # fri-mon goes over the weekend
        days += [DAYS[d % 7] for d in range(low, high + 1, int(step or 1))]
    return ",".join(dict.fromkeys(days))


def trigger(expression: str, timezone) -> CronTrigger:
    fields = expression.split()
    if len(fields) == 5:
        fields[4] = _weekdays(fields[4])
    return CronTrigger.from_crontab(" ".join(fields), timezone=timezone)
