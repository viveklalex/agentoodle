"""One reader before the person gets a result (orchestration/reviewer.py)."""
import asyncio
import json

from agentoodle.db import SessionLocal
from agentoodle.models import PlatformSetting
from agentoodle.orchestration import reviewer

SAVED = [{"name": "document_write", "arguments": {"title": "Offer", "format": "pdf", "markdown": "placeholder"}, "result": {"ok": True, "path_on_computer": "C:/x/Offer.pdf"}}]


class Model:
    def __init__(self, **said):
        self.said, self.asked = {"demands": [], "lost": [], "unfounded": [], "stray": [], "fix": "", "refused": False, **said}, []

    async def chat(self, messages, **k):
        self.asked.append(messages[1]["content"])
        return {"content": json.dumps(self.said)}


def read(model, **k):
    return asyncio.run(reviewer.review(model, "Make an offer for Miller\n\nPREVIOUS RUN OF THIS JOB (completed):\nold numbers", "The offer is finished: C:/x/Offer.pdf", SAVED, **k))


def test_it_sees_what_the_file_really_holds_and_asks_once():
    m = Model(demands=[{"asked": "an offer for Miller", "fitted": False, "shown_by": "", "met": "no"}], fix="Write the offer")
    got = read(m, handed={"finder": "Miller, phone 0471 5550"})
    assert got["verdict"] == "revise" and got["problems"] == ["Not done: an offer for Miller"] and got["fix"] == "Write the offer" and len(m.asked) == 1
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


def test_what_it_says_it_copied_is_looked_up():
    material = "Built a warehouse for sales data with nightly loads and led a team of three people"
    asked = lambda: {"demands": [{"asked": "fitted to the buyer", "fitted": True, "shown_by": "", "met": "yes"}]}  # noqa: E731
    same = reviewer.found(asked(), "", material, material)
    assert len(same) == 1 and same[0].startswith("Not done: fitted to the buyer") and "for_reader" in same[0]
    assert reviewer.found(asked(), "", material, material, ["somebody who leads"]) == []
    call = {"name": "document_write", "arguments": {"title": "Offer", "fitted": ["somebody who leads"]}, "result": {"ok": True}}
    assert reviewer.fitted_for([call]) == ["somebody who leads"] and reviewer.fitted_for([call, {**call, "arguments": {}}]) == []
    said = {"stray": ["Made for: Miller", "Here is your offer"], "lost": ["https://a.example/x", "https://never.example"], "unfounded": ["led forty people"]}
    out = reviewer.found(said, "see https://a.example/x", "Offer. *Made for: Miller*", material)
    assert out == ["Lost from the material: https://a.example/x", "Does not belong into the finished file: Made for: Miller"]        # the message to the person may speak about the file


def test_a_correction_that_is_no_better_does_not_replace_the_answer():
    v = [("all six are made", {"problems": ["a", "b"]}), ("nothing was made", {"problems": ["c", "d"]})]
    assert reviewer.better(v) == 0 and reviewer.better([v[0], ("x", {"problems": ["c"]})]) == 1


def test_it_knows_what_the_platform_knows_about_the_job():
    m = Model()
    read(m, job="- This is one run of a job that is set up and switched on: 0 9 * * *")
    assert "0 9 * * *" in m.asked[0] and "JOB RECORD" in m.asked[0]


def test_it_is_told_what_the_plan_expects_of_the_step():
    m = Model()
    read(m, part="Write the offer", granted=["It names a date of delivery"])
    assert m.asked[0].startswith("ASKED:\nWrite the offer\n- It names a date of delivery\n\nRESULT:")
