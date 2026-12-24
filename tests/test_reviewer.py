"""One reader before the person gets a result (orchestration/reviewer.py)."""
import asyncio
import json

from agentoodle.db import SessionLocal
from agentoodle.models import PlatformSetting
from agentoodle.orchestration import reviewer

SAVED = [{"name": "document_write", "arguments": {"title": "Offer", "format": "pdf", "markdown": "placeholder"}, "result": {"ok": True, "path_on_computer": "C:/x/Offer.pdf"}}]


class Model:
    def __init__(self, **said):
        self.said, self.asked = {"problems": [], "fix": "", "refused": False, **said}, []

    async def chat(self, messages, **k):
        self.asked.append(messages[1]["content"])
        return {"content": json.dumps(self.said)}


def read(model, **k):
    return asyncio.run(reviewer.review(model, "Make an offer for Miller\n\nPREVIOUS RUN OF THIS JOB (completed):\nold numbers", "The offer is finished: C:/x/Offer.pdf", SAVED, **k))


def test_it_sees_what_the_file_really_holds_and_asks_once():
    m = Model(problems=[{"what": "The file holds only a stand-in", "shown_by": "placeholder"}], fix="Write the offer")
    got = read(m, handed={"finder": "Miller, phone 0471 5550"})
    assert got["verdict"] == "revise" and got["problems"] == ["The file holds only a stand-in"] and got["fix"] == "Write the offer" and len(m.asked) == 1
    assert "placeholder" in m.asked[0] and "0471 5550" in m.asked[0] and "old numbers" not in m.asked[0]
    assert read(Model(fix="polish it"))["fix"] == "" and read(Model())["verdict"] == "pass"


def test_a_refusal_is_the_owners_decision_and_a_broken_check_vouches_for_nothing():
    assert read(Model(refused=True))["parts"][0]["status"] == "cannot_be_done"

    class Away:
        async def chat(self, *a, **k):
            raise RuntimeError("away")
    assert read(Away())["verdict"] == "unchecked"


def test_what_agents_hand_each_other_is_not_read():
    note = [{"name": "workspace_write", "arguments": {"path": "a.md", "content": "x"}, "result": {"ok": True}}]
    assert not reviewer.due(note, last_step=False) and reviewer.due(note, last_step=True) and reviewer.due(SAVED, last_step=False)


def test_the_full_checks_stay_until_they_are_switched_off():
    with SessionLocal() as db:
        if row := db.get(PlatformSetting, reviewer.KEY):
            db.delete(row)
            db.commit()
        assert reviewer.simple() is False
        db.add(PlatformSetting(key=reviewer.KEY, value={"mode": "simple"}))
        db.commit()
        assert reviewer.simple() is True
        db.delete(db.get(PlatformSetting, reviewer.KEY))
        db.commit()
