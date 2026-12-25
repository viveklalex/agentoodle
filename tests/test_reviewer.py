"""One reader before the person gets a result (orchestration/reviewer.py)."""
import asyncio
import json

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
    m = Model(problems=["There is no offer for Miller."], fix="Write the offer")
    got = read(m, handed={"finder": "Miller, phone 0471 5550"})
    assert got["verdict"] == "revise" and got["problems"] == ["There is no offer for Miller."] and got["fix"] == "Write the offer" and len(m.asked) == 1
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


def test_a_correction_that_is_no_better_does_not_replace_the_answer():
    v = [("all six are made", {"problems": ["a", "b"]}, 3), ("nothing was made", {"problems": ["c", "d"]}, 3)]
    assert reviewer.better(v) == 0 and reviewer.better([v[0], ("x", {"problems": ["c"]}, 3)]) == 1


def test_an_answer_from_before_more_work_was_done_is_out_of_date():
    v = [("nothing was entered", {"problems": ["a"]}, 3), ("the row stands in a copy", {"problems": ["b", "c"]}, 7)]
    assert reviewer.better(v) == 1 and reviewer.better([*v, ("worse words", {"problems": ["b", "c", "d"]}, 7)]) == 1


def test_it_knows_what_the_platform_knows_about_the_job():
    m = Model()
    read(m, job="- This is one run of a job that is set up and switched on: 0 9 * * *")
    assert "0 9 * * *" in m.asked[0] and "JOB RECORD" in m.asked[0]
