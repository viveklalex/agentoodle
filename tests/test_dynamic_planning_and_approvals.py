import sys
import types

# The execution sandbox used for these unit tests may not include the optional
# APScheduler dependency; provide a tiny cron-construction stub only in that case.
try:
    import apscheduler  # noqa: F401
except ModuleNotFoundError:
    apscheduler_module = types.ModuleType("apscheduler")
    triggers_module = types.ModuleType("apscheduler.triggers")
    cron_module = types.ModuleType("apscheduler.triggers.cron")

    class _CronTriggerStub:
        @classmethod
        def from_crontab(cls, expression, timezone=None):
            if len(expression.split()) != 5:
                raise ValueError("Expected a five-field cron expression")
            return cls()

    cron_module.CronTrigger = _CronTriggerStub
    sys.modules["apscheduler"] = apscheduler_module
    sys.modules["apscheduler.triggers"] = triggers_module
    sys.modules["apscheduler.triggers.cron"] = cron_module


from agentoodle.db import SessionLocal
from agentoodle.scheduling.natural_language import natural_language_scheduler


def test_risky_actions_still_wait_for_a_person_at_run_time():
    from agentoodle.hitl import controller as hitl

    with SessionLocal() as db:
        assert hitl.effective_tool_policy(db, None, "mcp__terminal__run_command")[0] == "always"
        assert hitl.effective_tool_policy(db, None, "mcp__cua__click")[0] == "always"
        assert hitl.effective_tool_policy(db, None, "mcp__cua__screenshot")[0] == "never"
        files = "mcp__computer_files__files"
        assert hitl.effective_tool_policy(db, None, files, {"action": "read", "path": "~/a.txt"})[0] == "never"
        assert hitl.effective_tool_policy(db, None, files, {"action": "list"})[0] == "never"
        for action in ("write", "delete", "move", "open"):
            assert hitl.effective_tool_policy(db, None, files, {"action": action, "path": "~/a.txt"})[0] == "always"


def test_natural_schedule_supports_daily_weekday_and_rejects_unsupported_intervals():
    daily = natural_language_scheduler.parse("Run this workflow every day at 9 AM", "Asia/Kolkata")
    weekdays = natural_language_scheduler.parse("Every weekday at 08:30", "Asia/Kolkata")
    unsupported = natural_language_scheduler.parse("Every 2 days at 9 AM", "Asia/Kolkata")
    assert daily and daily.cron_expression == "0 9 * * *"
    assert weekdays and weekdays.cron_expression == "30 8 * * mon-fri"
    assert unsupported is None
