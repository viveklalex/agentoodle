"""What stands in front of every agent from the memory, and the memory tool (core/memory.py)."""
import asyncio

from agentoodle.core import memory
from agentoodle.db import SessionLocal
from agentoodle.evomind import wem


async def _older(tool, args):
    return {"ok": True, "tool": tool}


def _run(**args):
    return asyncio.run(memory.run(args, _older))


def test_the_standing_documents_are_there_whole_and_of_the_others_what_they_are_about():
    """They were cut to 280 characters each, thirty at most (2026-12-29)."""
    long = "\n\n".join(f"Fact {i}: " + "z" * 300 for i in range(40))
    assert _run(action="write", name="memory.md", text=long)["ok"] and _run(action="write", name="travel", text="# Trips\nVienna in May")["ok"]
    there = memory.at_hand()
    assert long in there and "- travel.md: Trips" in there and "Vienna" not in there
    assert _run(action="open", name="travel")["text"].endswith("Vienna in May")


def test_a_document_grows_is_found_and_goes_but_its_history_stays():
    _run(action="write", name="notes.md", text="The heron nests by the weir.")
    _run(action="add", name="notes.md", text="The kettle whistles in the key of G.")
    assert _run(action="add", name="notes.md", text="The kettle whistles in the key of G.")["note"]
    assert _run(action="search", query="kettle whistles")["files"] == [{"file": "notes.md", "text": "The kettle whistles in the key of G."}]
    assert _run(action="forget", name="notes.md")["ok"] and not _run(action="open", name="notes.md")["ok"] and "notes.md" not in memory.at_hand()


def test_facts_from_the_vault_stand_there_only_as_long_as_the_vault_holds_them(monkeypatch, tmp_path):
    from agentoodle.evomind.storage import EvoAssertion
    from agentoodle.overseer.vault import service, store

    monkeypatch.setenv("OWNER_VAULT_URL", f"sqlite:///{(tmp_path / 'vault.db').as_posix()}")
    monkeypatch.setenv("OVERSEER_VAULT_KEK", "A" * 43)
    store._sessionmaker.cache_clear()
    try:
        with store.vault_session() as vault:
            kept, gone, quiet = (service.remember_explicit(vault, "preferences", said) for said in ("Likes the sea.", "Dislikes the sea.", "Collects stamps."))
            kept.at_hand = gone.at_hand = True
            vault.commit()
            ids = gone.id
        assert "- Likes the sea." in memory.at_hand() and "- Dislikes the sea." in memory.at_hand() and "stamps" not in memory.at_hand()
        with store.vault_session() as vault:
            service.forget(vault, ids)
        assert "- Likes the sea." in memory.at_hand() and "Dislikes" not in memory.at_hand()
        with SessionLocal() as db:                                      # nothing of it lies in the common memory
            assert not [a for a in db.query(EvoAssertion).all() if "sea" in str(a.value_json)]
    finally:
        store._sessionmaker.cache_clear()
