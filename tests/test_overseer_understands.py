"""What the owner writes to the Overseer is understood by the model; dates, quotes and permissions are settled in code."""
from __future__ import annotations

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from agentoodle.llm import judge
from agentoodle.overseer import chat, plans

FRIDAY = datetime(2026, 12, 25, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


def t(words, weekday="none", days=-1, date="", clock=""):
    return {"words": words, "weekday": weekday, "days_from_now": days, "date": date, "clock": clock}


def test_the_calendar_is_worked_out_in_code():
    def day(*times):
        return list(plans.dates_of(list(times), "Asia/Kolkata", FRIDAY).values())

    assert day(t("Friday", "friday")) == ["2027-01-01T09:00:00+05:30"]                    # said on a Friday: the next one
    assert day(t("tomorrow", days=1), t("at 3pm", clock="15:00")) == ["2026-12-26T15:00:00+05:30"]
    assert day(t("in two weeks", days=14, clock="08:30")) == ["2027-01-08T08:30:00+05:30"]
    assert day(t("5 January", date="2027-01-05")) == ["2027-01-05T09:00:00+05:30"]
    assert day(t("some day"), t("bad", date="soon"), t("on 5 January 2025", date="2025-01-05")) == []
    assert day(t("5 January", date="2025-01-05"))[0].startswith("2027-01-05")


def _says(monkeypatch, answer):
    async def ask(*a, **k):
        return answer
    monkeypatch.setattr(judge, "ask", ask)


def test_names_and_orders_that_are_not_in_the_message_are_dropped(monkeypatch):
    text = "Follow up with Priya on Friday if there's no reply"
    _says(monkeypatch, {"times": [t("Friday", "friday"), t("Monday", "monday")], "only_if_no_answer": True, "only_if_answered": False, "who": "Priya", "says_send": False, "subject": ""})
    said = asyncio.run(plans.read(text))
    assert [x["words"] for x in said["times"]] == ["Friday"] and said["who"] == "Priya" and not said["sends"]
    step, = plans.enforce(text, [{"action": "send_email", "params": {"to": "p@x.test"}}], plans.dates_of(said["times"], "Asia/Kolkata", FRIDAY), said)
    assert step["action"] == "draft_message" and step["condition"] == {"type": "no_reply_from", "who": "Priya"} and step["when"].startswith("2027-01-01")


def test_a_plan_sends_only_when_that_was_said(monkeypatch):
    said = {"times": [], "waits_for_reply": "no condition", "who": "", "sends": False, "subject": ""}
    steps = [{"action": "send_email", "title": "Mail"}]
    assert plans.enforce("x", steps, {}, said)[0]["action"] == "draft_message"
    assert plans.enforce("x", steps, {}, {**said, "sends": True})[0]["action"] == "send_email"


def test_without_the_model_nothing_is_guessed(monkeypatch):
    _says(monkeypatch, None)
    assert asyncio.run(chat._wants("yes go ahead and delete it", ""))["wants"] == "talk"
    assert asyncio.run(chat._meant("Shall I look into it?", "yes")) == "other"
