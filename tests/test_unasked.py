"""What it says by itself: it weighs what happened, says it once in its own words, and is silent where nothing follows from it."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from test_conversation import client  # noqa: F401
from agentoodle import activities
from agentoodle.db import PlatformSession
from agentoodle.overseer import aware, unasked
from agentoodle.services.execution_events import add_execution_event
from agentoodle.voice import identity


@pytest.fixture
def told(client, monkeypatch):  # noqa: F811
    """What the model was shown, and what it answers next."""
    seen, says = [], []

    async def ask(role, messages, schema="json", on_text=None):
        seen.append({"how": messages[0]["content"], **json.loads(messages[1]["content"])})
        return {"content": json.dumps(says.pop(0) if says else {"why": "nothing follows", "aloud": False, "say": ""})}
    monkeypatch.setattr(activities, "ask", ask)
    unasked._weighed.clear()
    with PlatformSession() as db:
        from sqlalchemy import delete

        from agentoodle.models import ExecutionEvent
        db.execute(delete(ExecutionEvent).where(ExecutionEvent.event_type.in_(("notify", unasked.KIND))))
        identity.settings(db, {"news": True})
        identity._put(db, unasked.UNTIL, {"at": datetime.now(timezone.utc).isoformat()})
        db.commit()
    return seen, says


def _happens(text, ago=0, **details):
    with PlatformSession() as db:
        e = add_execution_event(db, "notify", text, details={"title": "Space on your drive", "message": text, "source": "jobs", **details})
        db.flush()
        if ago:
            e.created_at = datetime.now(timezone.utc) - timedelta(minutes=ago)
        db.commit()


def _news(client, since):  # noqa: F811
    return [(n["rank"], n["text"]) for n in client.get("/api/v1/voice/news", params={"since": since.isoformat()}).json()["items"]]


def test_what_matters_is_said_once_in_its_own_words(client, told):  # noqa: F811
    (seen, says), since = told, datetime.now(timezone.utc) - timedelta(seconds=2)
    says.append({"why": "his jobs stand still", "aloud": True, "say": "Your drive is full, so I paused your jobs. Shall I look what can go?"})
    _happens("The drive is almost full: 269 MB free. I have paused all jobs.")
    assert _news(client, since) == [("informational", "The drive is almost full: 269 MB free. I have paused all jobs.")]                # shown at once; weighed meanwhile
    assert ("important", "Your drive is full, so I paused your jobs. Shall I look what can go?") in _news(client, since) and len(seen) == 1
    assert seen[0]["happened"][0]["text"].startswith("The drive is almost full") and "They were away" not in seen[0]["how"]
    with PlatformSession() as db:
        assert "paused your jobs" in aware.going_on(db)["you_said_by_yourself_today"][0]["said"]                # "tell me more about that" is understood
    _happens("A note was sorted.")
    _news(client, since)
    assert len(seen) == 2 and "paused your jobs" in seen[1]["you_said_by_yourself"][0]["said"] and [r for r, _ in _news(client, since)].count("important") == 1
    _news(client, since)
    assert len(seen) == 2


def test_after_an_absence_all_of_it_is_weighed_as_one_and_quiet_means_quiet(client, told):  # noqa: F811
    seen, says = told
    with PlatformSession() as db:
        identity._put(db, unasked.UNTIL, {"at": (datetime.now(timezone.utc) - timedelta(hours=9)).isoformat()})
        db.commit()
    _happens("Ravi wrote: the call is at ten.", ago=300)
    _happens("The report is written.", ago=200)
    says.append({"why": "the call", "aloud": True, "say": "Good morning. Ravi moved the call to ten."})
    now = datetime.now(timezone.utc)
    _news(client, now)
    assert len(seen) == 1 and len(seen[0]["happened"]) == 2 and "They were away" in seen[0]["how"] and ("important", "Good morning. Ravi moved the call to ten.") in _news(client, now)
    with PlatformSession() as db:
        identity.settings(db, {"quiet_until": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()})
        db.commit()
    _happens("Something else.")
    assert {r for r, _ in _news(client, now - timedelta(seconds=1))} == {"informational"} and len(seen) == 1
    with PlatformSession() as db:
        identity.settings(db, {"quiet_until": "", "news": False})
        db.commit()
    _news(client, now - timedelta(seconds=1))
    assert len(seen) == 1


def test_when_it_could_not_be_weighed_it_only_stands_on_the_screen(client, told, monkeypatch):  # noqa: F811
    async def broken(*a, **k):
        raise RuntimeError("refused")
    since = datetime.now(timezone.utc) - timedelta(seconds=2)
    monkeypatch.setattr(activities, "ask", broken)
    _happens("The drive is almost full.")
    _news(client, since)
    assert not unasked._weighed
