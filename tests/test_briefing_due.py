"""The daily briefing is due from the chosen hour to the end of that day, and never when switched off."""
from datetime import datetime

from agentoodle.overseer.briefing import due


def test_due_from_hour_on():
    cfg = {"enabled": True, "hour": 8}
    assert not due(cfg, datetime(2026, 12, 18, 7, 59))
    assert due(cfg, datetime(2026, 12, 18, 8, 0))
    assert due(cfg, datetime(2026, 12, 18, 21, 30))  # missed at 8: still arrives later that day


def test_off_means_never():
    assert not due({"enabled": False, "hour": 0}, datetime(2026, 12, 18, 12, 0))
