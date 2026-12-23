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
