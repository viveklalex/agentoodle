"""What is about the person lies encrypted in the vault, in one place, and is changed together with the work it belongs to (evomind/personal.py)."""
import pytest

from agentoodle.agents import owner_model
from agentoodle.agents.fundamentals import load_profile, save_profile
from agentoodle.db import SessionLocal
from agentoodle.evomind import personal, seal
from agentoodle.overseer.vault import service, store


def _raw():
    with store.vault_session() as vault:
        return b"".join(r.body for r in [*vault.query(personal.PersonalRecord), *vault.query(personal.PersonalVersion)])


def test_a_record_is_kept_with_the_work_and_lost_with_it():
    with SessionLocal() as db:
        save_profile(db, {"goals": "sail round the island"})
        assert load_profile(db)["goals"] == "sail round the island" and personal.get(personal.PROFILE) == {}       # not yet for others
        db.rollback()
        assert load_profile(db) == {}
    with SessionLocal() as db:
        save_profile(db, {"goals": "sail round the island"})                                                       # closed without a word
    assert personal.get(personal.PROFILE) == {}
    with SessionLocal() as db:
        with db.begin_nested():
            save_profile(db, {"goals": "sail round the island"})
        assert personal.get(personal.PROFILE) == {}                                                                # a part that is done is not the whole
        db.commit()
    assert personal.get(personal.PROFILE)["goals"] == "sail round the island"
    assert b"island" not in _raw()


def test_every_record_has_a_key_of_its_own_and_every_version_stays():
    for text in ("one", "two"):
        with SessionLocal() as db:
            personal.held(db, "document:a.md").value = {"text": text}
            db.commit()
    with store.vault_session() as vault:
        now, before = vault.get(personal.PersonalRecord, "document:a.md"), vault.query(personal.PersonalVersion).one()
        assert (now.version, seal.opened(now.body)["text"], seal.opened(before.body)["text"]) == (2, "two", "one")
        assert now.body[:60] != before.body[:60]
        with pytest.raises(Exception):
            seal.opened(before.body[:60] + now.body[60:])                                                          # the key of one opens no other
    personal.erase("document:a.md")
    assert _raw() == b""


def test_a_program_without_the_key_makes_no_new_one(monkeypatch, tmp_path):
    with store.vault_session() as vault:
        service.remember_explicit(vault, "preferences", "Likes the sea.")
    monkeypatch.delenv("OVERSEER_VAULT_KEK")
    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    with pytest.raises(store.VaultLocked):
        store._kek()
    assert not (tmp_path / "vault.kek").exists()
    with SessionLocal() as db:
        assert owner_model.learned(db) == {}                                                                       # and the work goes on


def test_everything_about_the_person_has_one_form():
    with SessionLocal() as db:
        save_profile(db, {"goals": "sail", "facts": ["Has a boat."]})
        owner_model._locked(db).value = {"notes": [{"id": "n1", "text": "Wants short answers.", "told": True, "last": "2026-12-31T00:00:00+00:00", "seen": 2}]}
        db.commit()
    with store.vault_session() as vault:
        service.remember_explicit(vault, "preferences", "Likes the sea.")
    found = {e["text"]: e for e in personal.entries()}
    assert {"goals: sail", "Has a boat.", "Wants short answers.", "Likes the sea."} <= set(found)
    assert all(e["domain"] == "personal" and e["origin"] and e["memory"] and e["status"] == "active" for e in found.values())


def test_what_a_connected_app_brought_is_not_readable_in_the_database_and_is_still_found():
    from sqlalchemy import text

    from agentoodle.api.routes.memory import list_all_memory_nodes
    from agentoodle.evomind import recall
    from agentoodle.evomind.storage import EvoAssertion, EvoEntity
    from agentoodle.integrations.platform import service as apps
    from agentoodle.models import IntegrationConnection

    with SessionLocal() as db:
        conn = IntegrationConnection(provider="letters", name="Letters", namespace="letters_1", account={}, status="connected", config={})
        db.add(conn)
        db.flush()
        node = apps._node(db, conn, "entity", "Quillon Harbour", {"type": "place"}, {"source_items": ["1"]})
        letter = apps._node(db, conn, "message", "Ann: the pier", {"text": "The pier opens in May."}, {"source_items": ["1"]})
        assert apps._node(db, conn, "entity", "quillon harbour", {"type": "place"}, {"source_items": ["2"]}) is node          # the same, however it is written
        db.commit()
        ids = node.assertion_id, letter.assertion_id
    with SessionLocal() as db:
        raw = " ".join(str(tuple(r)) for t in ("evomind_assertions", "evomind_entities", "evomind_evidence", "evomind_lifecycle") for r in db.execute(text(f"select * from {t}")))
        assert not [w for w in ("Quillon", "quillon", "pier", "place") if w in raw]
        row = db.get(EvoAssertion, ids[1])
        assert (row.content["text"], row.label, db.get(EvoEntity, row.entity_id).canonical_name) == ("The pier opens in May.", "Ann: the pier", "Ann: the pier")
        assert [n["id"] for n in list_all_memory_nodes(query="pier OPENS", scope=None, memory_type=None, agent_id=None, limit=5, db=db)] == [ids[1]]
        assert [m.assertion_id for m in recall.relevant(db, None, "when does the pier open", everything=True)] == [ids[1]]
        row.confidence = 0.5                                                                                                   # another change leaves it locked
        db.commit()
        assert "pier" not in str(db.execute(text("select value_json, metadata_json from evomind_assertions")).all())


def test_a_memory_that_is_found_to_be_private_is_locked_from_then_on():
    from sqlalchemy import text

    from agentoodle.evomind import catalogue
    from agentoodle.evomind.storage import EvoAssertion

    with SessionLocal() as db:
        db.add(EvoAssertion(entity_id="e", predicate="p", value_json={"text": "The rash came back."}, metadata_json={"label": "the rash"}, scope="project"))
        db.commit()
        row = db.query(EvoAssertion).one()
        catalogue.label(row, privacy="highly_sensitive")
        db.commit()
        assert "rash" not in str(db.execute(text("select value_json, metadata_json from evomind_assertions")).all())
        db.expire_all()
        assert (row.content["text"], row.label) == ("The rash came back.", "the rash")
