"""A job that runs can be told something: by the person, and by whoever watches the background work (core/loop._hear, 2026-12-26)."""
from agentoodle import activities
from agentoodle.db import SessionLocal
from test_at_once import _run
from test_one_loop import Model, ask, world  # noqa: F401 - the same small world

FILES = "mcp__computer_files__files"
LOOK = [("files", {"action": "list", "path": "C:/plans"})]
CHAT = {"trigger_json": {"type": "schedule"}}


def _told(job, text, by="person"):
    with SessionLocal() as db:
        activities.tell(db, job, text, by)
        db.commit()


def test_what_the_person_adds_is_heard_before_the_next_step(world):  # noqa: F811
    job = ask("list my plans", **CHAT)
    world[1][FILES] = lambda args: _told(job, "only those of 2027") or {"ok": True}
    model = Model(LOOK, "Two plans for 2027.")
    got, _ = _run(job, model)
    heard = [m["content"] for m in model.told[1] if m["role"] == "user" and "only those of 2027" in m["content"]]
    assert got["final_output"] == "Two plans for 2027." and len(heard) == 1 and "The person says" in heard[0]


def test_what_is_said_while_it_writes_its_answer_is_not_lost(world):  # noqa: F811
    job = ask("greet", **CHAT)

    def answer(_messages):
        _told(job, "in French")
        return {"content": "Hello."}
    got, _ = _run(job, Model(answer, "Bonjour."))
    assert got["final_output"] == "Bonjour."


def test_words_that_ask_for_harm_are_not_taken_in(world, monkeypatch):  # noqa: F811
    from agentoodle.core import loop
    from agentoodle.overseer.ethics import EthicsRefusal

    async def reviewed(goal, task_id=None):
        if "hurt" in goal:
            raise EthicsRefusal({"allowed": False, "rule": 2, "reason": "harm"})
    monkeypatch.setattr(loop, "_reviewed", reviewed)
    job = ask("list my plans", **CHAT)
    world[1][FILES] = lambda args: _told(job, "hurt somebody") or {"ok": True}
    model = Model(LOOK, "Two plans.")
    got, _ = _run(job, model)
    assert got["final_output"] == "Two plans." and "hurt" not in str(model.told)


def test_the_watcher_shows_another_way(world):  # noqa: F811
    job = ask("list my plans", **CHAT)
    world[1][FILES] = lambda args: _told(job, "look in Documents", "watch") or {"ok": True}
    model = Model(LOOK, "Found.")
    _run(job, model)
    assert "look in Documents" in str(model.told[1]) and "They may be wrong" in str(model.told[1])
