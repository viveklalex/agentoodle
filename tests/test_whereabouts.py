"""The platform finds out by itself where the owner is, and follows them when they travel."""
import pytest

from agentoodle import whereabouts
from agentoodle.agents.fundamentals import save_profile
from agentoodle.db import SessionLocal
from agentoodle.models import PlatformSetting
from agentoodle.schemas import ChatRequest


@pytest.fixture(autouse=True)
def fresh():
    def clean():
        with SessionLocal() as db:
            row = db.get(PlatformSetting, whereabouts.KEY)
            if row is not None:
                db.delete(row)
            save_profile(db, {"timezone": "", "location": ""})
            db.commit()
        whereabouts._last.update(at=0.0, zone="")
    clean()
    yield
    clean()


def tell(zone):
    with SessionLocal() as db:
        return whereabouts.seen(db, zone)


def test_the_device_tells_the_zone_and_the_country_follows():
    assert tell("Asia/Calcutta") and whereabouts.zone() == "Asia/Kolkata"            # browsers still use the old name
    assert not tell("Asia/Kolkata")                                                  # the same place
    assert "India" in whereabouts.text({}) and "town is not known" in whereabouts.text({})
    assert tell("Europe/Vienna") and whereabouts.zone() == "Europe/Vienna" and whereabouts.country("Europe/Vienna") == "Austria"
    assert ChatRequest(prompt="x").timezone == "Europe/Vienna"


def test_what_is_no_zone_changes_nothing():
    tell("Europe/Vienna")
    assert not tell("../../etc/passwd") and not tell("") and not tell(None) and whereabouts.zone() == "Europe/Vienna"


def test_what_the_owner_said_comes_first():
    tell("Europe/Vienna")
    with SessionLocal() as db:
        save_profile(db, {"timezone": "Asia/Tokyo"})
        db.commit()
    whereabouts._last.update(at=0.0)
    assert whereabouts.zone() == "Asia/Tokyo" and whereabouts.text({"location": "Osaka"}) == ""


def test_without_any_of_it_there_is_still_a_zone():
    assert whereabouts.proper(whereabouts.zone())


# ------------------------------------------------------------------ the position: only when the owner has switched it on (2026-12-27)
HERE = {"ok": True, "latitude": 48.20849, "longitude": 16.37208, "accuracy_m": 90, "by": "WiFi", "at": "2026-12-27T10:00:00Z"}


@pytest.fixture
def computer(monkeypatch):
    asked, says = [], {"now": HERE}

    def ask():
        asked.append(1)
        return says["now"]
    monkeypatch.setattr(whereabouts, "_ask", ask)
    yield asked, says
    whereabouts.share(False)


def _offered():
    from types import SimpleNamespace

    from agentoodle.tools.gateway import tool_gateway
    return "person_location" in [s["function"]["name"] for s in tool_gateway.available_for(SimpleNamespace(is_system=False, allowed_tools=[]))]


def test_without_the_switch_nobody_is_asked_and_nothing_is_told(computer):
    asked, _ = computer
    whereabouts.follow()
    assert not whereabouts.shared() and whereabouts.look()["ok"] is False and not asked and not _offered()
    assert "town is not known" in whereabouts.text({}) or whereabouts.text({}) == ""


def test_shared_agents_read_the_area_and_get_the_exact_place_when_they_ask(computer):
    asked, _ = computer
    tell("Europe/Vienna")
    assert whereabouts.share(True)["latitude"] == 48.20849 and _offered()
    told = whereabouts.text({"location": "Osaka"})                                       # travelling: where they are is not where they live
    assert "Austria" in told and "48.2," in told and "16.4 " in told and "48.20" not in told      # the exact place does not go along with every request
    got = whereabouts.look()
    assert (got["latitude"], got["longitude"], got["accuracy_m"]) == (48.20849, 16.37208, 90) and len(asked) == 2


def test_switched_off_what_was_known_is_gone(computer):
    whereabouts.share(True)
    whereabouts.share(False)
    from agentoodle.evomind import personal
    from agentoodle.overseer.vault.store import vault_session

    assert personal.get(whereabouts.POSITION) == {"on": False}
    with vault_session() as vault:                        # nor in what stood there before
        assert vault.query(personal.PersonalVersion).count() == 0
    assert not _offered() and "latitude" not in whereabouts.text({})


def test_switched_off_while_the_computer_was_asked_nothing_is_kept(computer, monkeypatch):
    whereabouts.share(True)

    def slow():
        whereabouts._keep({"on": False})
        return HERE
    monkeypatch.setattr(whereabouts, "_ask", slow)
    assert whereabouts.take() == {"on": False} and not whereabouts.shared()


def test_when_the_computer_cannot_say_the_last_place_is_told_with_its_time(computer):
    _, says = computer
    whereabouts.share(True)
    says["now"] = {"ok": False, "error": "No network."}
    got = whereabouts.look()
    assert got["ok"] and got["at"] == HERE["at"] and "last were" in got["note"] and "No network." in got["note"]
    says["now"] = HERE
    assert "note" not in whereabouts.look()


def test_the_page_switches_it_and_only_a_plain_yes_counts(computer):
    from fastapi.testclient import TestClient

    from agentoodle.main import app
    with TestClient(app) as page:
        assert page.get("/api/v1/profile/position").json() == {"on": False}
        assert page.put("/api/v1/profile/position", json={"on": "no"}).json() == {"on": False}
        assert page.put("/api/v1/profile/position", json={"on": True}).json()["accuracy_m"] == 90
        page.put("/api/v1/profile/position", json={"on": False})
        assert page.get("/api/v1/profile/position").json() == {"on": False}


def test_the_agents_hand_has_the_place_but_not_the_platform_s_own_question():
    from agentoodle.core.tools import Hand
    from agentoodle.tools.gateway import tool_gateway
    raw = {"type": "function", "function": {"name": "mcp__computer_files__position", "description": "x", "parameters": {"type": "object", "properties": {}}}}
    hand = Hand([tool_gateway._schemas["person_location"], raw])
    assert hand.can().get("screen") == ["person_location"] and "files" not in hand.groups
    assert hand.real("screen", {"action": "person_location"})[0] == "person_location"
