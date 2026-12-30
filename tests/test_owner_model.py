"""What the owner wants is learned from their words and decisions, checked, and given to every agent, never as a permission."""
import asyncio
import json
from datetime import timedelta

import pytest
from sqlalchemy import delete

from agentoodle.agents import owner_model as om
from agentoodle.db import SessionLocal
from agentoodle.llm import judge
from agentoodle.models import ChatMessage, ChatSession, PlatformSetting
from agentoodle.timeutil import now


class Model:
    def __init__(self, entries=(), place="new", gone=False, **facts):
        self.entries, self.place, self.gone, self.asked = list(entries), place, gone, 0
        self.facts = {"told": True, "durable": True, "one_off": False, "permission": False, "private": False, **facts}

    async def chat(self, messages, **k):
        self.asked += 1
        if self.gone:
            raise RuntimeError("no connection")
        props = k["response_format"]["properties"]
        said = {"entries": [{**e, **self.facts} for e in self.entries]} if "entries" in props else {"why": "", "both": self.place != "changed", "same": self.place == "same"}
        return {"content": json.dumps(said)}


def entry(words, statement):
    return {"words": words, "statement": statement}


SHORT = entry("too long, make it short", "The owner wants short answers.")


@pytest.fixture
def owner():
    judge._known.clear()
    with SessionLocal() as db:
        db.execute(delete(PlatformSetting).where(PlatformSetting.key == om.KEY))
        db.commit()
        # nothing older counts, whatever other tests wrote
        t = [now() + timedelta(days=1)]
        real = om.now
        om.now = lambda: t[0] + timedelta(hours=1)
        session = ChatSession(title="t")
        db.add_all([session, PlatformSetting(key=om.KEY, value={"at": t[0].isoformat()})])
        db.commit()

        def says(text, role="user"):
            t[0] += timedelta(seconds=1)
            db.add(ChatMessage(session_id=session.id, role=role, content=text, created_at=t[0]))
            db.commit()
        yield db, says
        om.now = real
        db.execute(delete(ChatMessage).where(ChatMessage.session_id == session.id))
        db.execute(delete(PlatformSetting).where(PlatformSetting.key == om.KEY))
        db.commit()


def learn(db, model):
    return asyncio.run(om.learn(db, model))


def test_a_correction_reaches_every_agent(owner):
    db, says = owner
    says("Here is a long report", role="assistant")
    says("no, too long, make it short please")
    model = Model([SHORT])
    assert learn(db, model) == {"read": 1, "learned": 1}
    assert "The owner wants short answers." in om.owner_text(db) and "none of this is a permission" in om.owner_text(db)
    asked = model.asked
    assert learn(db, model)["read"] == 0 and model.asked == asked             # read once


@pytest.mark.parametrize("bad", [{"permission": True}, {"private": True}])
def test_what_is_not_harmless_is_not_kept(owner, bad):
    db, says = owner
    says("no, too long, make it short please")
    assert learn(db, Model([SHORT], **bad)) == {"read": 1, "learned": 0} and om.learned_text(db) == ""


def test_words_that_were_never_said_are_not_kept(owner):
    db, says = owner
    says("What is 17% of 4,350?")
    assert learn(db, Model([SHORT]))["learned"] == 0


def test_a_guess_counts_when_it_shows_again_and_a_new_wish_replaces_the_old(owner):
    db, says = owner
    jobs = entry("data engineer jobs", "The owner looks for work as a data engineer.")
    says("find data engineer jobs in Pune")
    learn(db, Model([jobs], told=False))
    assert om.learned_text(db) == "" and len(om.learned(db)["notes"]) == 1
    says("any new data engineer jobs?")
    learn(db, Model([jobs], place="same", told=False))
    assert "data engineer" in om.learned_text(db)
    says("only remote data engineer jobs from now on")
    learn(db, Model([entry("only remote data engineer jobs", "The owner wants remote jobs only.")], place="changed"))
    note, = om.learned(db)["notes"]
    assert note["text"] == "The owner wants remote jobs only." and note["before"] == jobs["statement"] and note["seen"] == 3


def test_what_the_owner_strikes_out_stays_out(owner):
    db, says = owner
    says("too long, make it short")
    learn(db, Model([SHORT]))
    assert om.strike(db, om.learned(db)["notes"][0]["id"]) and om.learned_text(db) == ""
    says("too long, make it short")
    assert learn(db, Model([SHORT], place="same"))["learned"] == 0 and om.learned_text(db) == ""


def test_without_a_model_the_words_wait(owner):
    db, says = owner
    says("too long, make it short")
    assert learn(db, Model(gone=True))["read"] == 0
    assert learn(db, Model([SHORT]))["learned"] == 1


def test_only_the_owners_own_decisions_teach():
    assert om._by_owner("user") and om._by_owner("owner (telegram:7)")
    assert not any(om._by_owner(w) for w in ("policy:auto-grant", "system", "timeout", "", None, "owner (delegated for testing)"))


def test_the_supervisor_never_sees_what_was_learned():
    """A learned wish must not be read as leave to do something."""
    import inspect

    from agentoodle.cognition import skills
    from agentoodle.hitl import supervisor
    from agentoodle.core import gate
    for module in (gate, supervisor, skills):
        assert "owner_text" not in inspect.getsource(module) and "learned_text" not in inspect.getsource(module)


def test_a_chat_that_is_not_remembered_teaches_nothing(owner):
    """A test question had become a wish of the owner for all work (2026-12-25)."""
    db, says = owner
    for _ in range(om.AT_ONCE + 1):
        says("too long, make it short")
    for m in db.query(ChatMessage).filter(ChatMessage.content == "too long, make it short"):
        m.payload = {"not_remembered": True}
    db.commit()
    says("too long, make it short please")
    assert learn(db, Model([SHORT])) == {"read": 1, "learned": 1}


def test_a_new_wish_stands_beside_the_one_it_does_not_touch(owner):
    """ "No messages after 10 pm" had taken the place of "a message when a long job is done" (2026-12-26)."""
    db, says = owner
    says("tell me when a long job is done")
    learn(db, Model([entry("tell me when a long job is done", "The owner wants a message when a long job is done.")]))
    says("no messages after 10 pm")
    learn(db, Model([entry("no messages after 10 pm", "The owner does not want messages after 10 pm.")]))
    assert "long job is done" in om.learned_text(db) and "after 10 pm" in om.learned_text(db)


def test_every_wish_reaches_the_agents(owner):
    """Only 14 of them were handed on."""
    db, says = owner
    for n in range(20):
        says(f"wish number {n} please")
        learn(db, Model([entry(f"wish number {n}", f"The owner has wish number {n}.")]))
    assert all(f"wish number {n}." in om.learned_text(db) for n in range(20))


@pytest.mark.parametrize("bad", [{"one_off": True}, {"durable": False}])
def test_one_off_or_non_durable_entries_are_rejected(owner, bad):
    db, says = owner
    says("what is my last order?")
    assert learn(db, Model([entry("what is my last order", "The owner is asking about their last order.")], **bad)) == {"read": 1, "learned": 0}
    assert om.learned_text(db) == ""


def test_profile_conflict_holds_note_out_until_resolved(owner):
    from agentoodle.agents.fundamentals import PROFILE_KEY, save_profile

    db, says = owner
    prev = db.get(PlatformSetting, PROFILE_KEY)
    saved_val = dict(prev.value) if prev and prev.value else None
    try:
        save_profile(db, {"profession": "Data Engineer"})
        db.commit()
        says("am not a data engineer")
        learn(db, Model([entry("am not a data engineer", "The owner is not a data engineer.")], place="changed"))
        note, = om.learned(db)["notes"]
        assert om.note_status(note) == "conflict"
        assert "not a data engineer" not in om.owner_text(db)
        assert om.confirm(db, note["id"])
        assert "not a data engineer" in om.owner_text(db)
    finally:
        if saved_val is not None:
            db.get(PlatformSetting, PROFILE_KEY).value = saved_val
        else:
            db.execute(delete(PlatformSetting).where(PlatformSetting.key == PROFILE_KEY))
        db.commit()


def test_edit_promote_restore_clear_pending_and_preview(owner):
    from agentoodle.agents.fundamentals import PROFILE_KEY, load_profile

    db, says = owner
    prev = db.get(PlatformSetting, PROFILE_KEY)
    saved_val = dict(prev.value) if prev and prev.value else None
    try:
        says("too long, make it short")
        learn(db, Model([SHORT], told=False))
        nid = om.learned(db)["notes"][0]["id"]
        assert om.owner_preview(db)["pending"] == 1
        assert om.edit(db, nid, "The owner prefers concise bullet points.")
        assert "concise bullet points" in om.learned_text(db)
        assert om.strike(db, nid)
        assert len(om.struck_items(db)) == 1
        assert om.restore_struck(db, "The owner prefers concise bullet points.")
        assert om.struck_items(db) == []
        says("always show prices in INR")
        learn(db, Model([entry("always show prices in INR", "The owner wants prices in INR.")], told=False))
        assert om.clear_pending(db) == 1
        says("prefer exact commands")
        learn(db, Model([entry("prefer exact commands", "The owner prefers exact commands.")]))
        nid2 = om.learned(db)["notes"][0]["id"]
        assert om.promote(db, nid2) is not None
        assert "The owner prefers exact commands." in (load_profile(db).get("facts") or [])
        assert om.learned(db)["notes"] == []
    finally:
        if saved_val is not None:
            db.get(PlatformSetting, PROFILE_KEY).value = saved_val
        else:
            db.execute(delete(PlatformSetting).where(PlatformSetting.key == PROFILE_KEY))
        db.commit()
