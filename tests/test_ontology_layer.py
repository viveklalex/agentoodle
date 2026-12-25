"""One permanent ontology for files, JSON and connected databases; boards read it and ask when only the person can say what a word means."""
import asyncio
import json
import sqlite3

import pytest
from sqlalchemy import select

from agentoodle.apps import meaning
from agentoodle.apps.connectors import data_connector_manager
from agentoodle.config import get_settings
from agentoodle.db import SessionLocal, init_db
from agentoodle.knowledge import semantics, service
from agentoodle.knowledge.connectors import DuckStore
from agentoodle.llm.ollama import OllamaClient
from agentoodle.models import ConceptMapping, DataSource, DatasetRelationship, KnowledgeDataset, KnowledgeSource, OntologyConcept

CALLED = {"total": ("the amount paid", "order total", ["order amount", "revenue"]), "city": ("where the customer lives", "customer city", ["town"]), "ordered_on": ("the day the order was placed", "order date", []),
          "gross": ("salary before tax", "gross salary", []), "net": ("salary after tax", "net salary", [])}


@pytest.fixture()
def shop(monkeypatch):
    init_db()
    path = get_settings().workspace_dir / "shop_test.sqlite"
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    con.executescript("CREATE TABLE customers(id INTEGER, name TEXT, city TEXT); CREATE TABLE orders(id INTEGER, customer_id INTEGER, ordered_on DATE, total NUMERIC, status TEXT);"
                      "INSERT INTO customers VALUES (1,'Asha','Kochi'),(2,'Ben','Pune'); INSERT INTO orders VALUES (1,1,'2026-01-02',10,'paid'),(2,2,'2026-01-03',20,'refunded');")
    con.close()
    seen = []

    async def chat(self, messages, **k):
        facts = json.loads(messages[1]["content"])
        seen.append((messages[0]["content"], facts))
        if "COLUMNS" in facts:
            return {"content": json.dumps({"row": facts["TABLE"].rstrip("s"), "columns": [dict(zip(("holds", "called", "also"), CALLED.get(c["column"], (c["column"], c["column"].replace("_", " "), []))), column=c["column"]) for c in facts["COLUMNS"]]})}
        return {"content": json.dumps(replies(messages[0]["content"], facts))}

    replies = lambda system, facts: {}  # noqa: E731

    def answers(f):
        nonlocal replies
        replies = f

    monkeypatch.setattr(OllamaClient, "chat", chat)
    with SessionLocal() as db:
        s = DataSource(name="Shop", kind="sqlite_file", config_json={"sqlite_path": str(path)}, schema_json={})
        db.add(s)
        db.flush()
        s.schema_json = data_connector_manager.discover_sql_schema(s)
        db.commit()
        yield db, s, seen, answers
        db.rollback()
        db.delete(db.merge(s))
        db.commit()
        semantics.sync(db)
    path.unlink(missing_ok=True)


def _tables(db, s):
    return {t.sheet: t for t in semantics.tables_of(db, s)}


def test_a_connected_database_is_part_of_the_graph_with_meanings_and_links(shop):
    db, s, seen, _ = shop
    lines = "\n".join(semantics.dictionary(asyncio.run(semantics.of(db, s))))
    assert "orders.total (NUMERIC): the amount paid = order total, order amount, revenue" in lines
    t = _tables(db, s)
    assert t["orders"].row_count == 2 and db.scalar(select(DatasetRelationship).where(DatasetRelationship.left_dataset_id == t["orders"].id, DatasetRelationship.right_dataset_id == t["customers"].id)).left_column == "customer_id"
    concepts = {c.name: c for c in db.scalars(select(OntologyConcept))}
    assert "revenue" in concepts["Order Total"].synonyms and concepts["Order Total"].kind == "measure"
    # people's names are never sent to the model as samples
    assert "Asha" not in json.dumps(seen) and "db_table" not in {i["type"] for i in service.graph(db)["nodes"] if i["type"] == "table"}
    before = len(seen)
    assert semantics.sync(db) == 0 and asyncio.run(semantics.of(db, s)) and len(seen) == before      # nothing changed: nothing is read again


def test_a_changed_table_is_read_again_and_a_persons_words_stay(shop):
    db, s, *_ = shop
    asyncio.run(semantics.of(db, s))
    assert semantics.add_word(db, s, "customers.city", "Region!") and not semantics.add_word(db, s, "customers.nothing", "x")
    s.schema_json = {"tables": [{**t, "columns": [*t["columns"], {"name": "vip", "type": "TEXT"}]} if t["name"] == "customers" else t for t in s.schema_json["tables"]]}
    db.commit()
    assert semantics.sync(db) == 1
    city = next(c for c in _tables(db, s)["customers"].columns if c["name"] == "city")
    assert city["words_user"] == ["region"] and semantics.words_for(city)[0] == "region"
    s.status = "deleted"
    db.commit()
    semantics.sync(db)
    assert not _tables(db, s) and not [m for m in db.scalars(select(ConceptMapping)) if db.get(KnowledgeDataset, m.dataset_id) is None]
    s.status = "active"
    db.commit()


def test_a_board_asks_once_when_the_data_has_nothing_for_a_word_and_remembers_the_answer(shop):
    db, s, _, answers = shop
    prompt = "revenue per customer country from the shop"
    entries = [{"words": "revenue", "needs": "", "entry": "orders.total"}, {"words": "customer country", "needs": "", "entry": meaning.NOTHING}, {"words": "never said", "needs": "", "entry": meaning.NOTHING}]
    answers(lambda system, facts: {"things": entries} if "REQUEST" in facts and "DATA" in facts else {"has": "customer", "lacks": "country", "column": "customers.city"})
    with pytest.raises(meaning.NeedsAnswer) as asked:
        asyncio.run(meaning.check(db, prompt, [s]))
    c = asked.value.choose
    assert "no “country”" in c["question"] and c["options"] == ["Use city (customers)", meaning.LEAVE]
    assert not meaning.learn(db, c, meaning.LEAVE)
    assert asyncio.run(meaning.check(db, f"{prompt}\n\n{c['question']} {meaning.LEAVE}", [s]))        # answered for this board: not asked again
    assert meaning.learn(db, c, c["options"][0])
    lines = asyncio.run(meaning.check(db, prompt, [s]))                                              # and for every board after it
    assert any("customers.city" in line and "country" in line for line in lines) and "country" in meaning.told(lines)


def test_a_word_that_fits_two_figures_is_asked_and_a_clear_one_is_not(shop):
    db, s, _, answers = shop
    s.schema_json = {"tables": [{"name": "orders", "columns": [{"name": "gross", "type": "NUMERIC"}, {"name": "net", "type": "NUMERIC"}]}]}
    db.commit()
    said = {"names": "not_said"}
    answers(lambda system, facts: said if "FIRST" in facts else {"things": [{"words": w, "needs": "", "entry": "orders.gross"} for w in ("average salary", "average net salary")]})
    with pytest.raises(meaning.NeedsAnswer) as asked:
        asyncio.run(meaning.check(db, "average salary", [s]))
    assert asked.value.choose["options"] == ["gross (orders)", "net (orders)"]
    said["names"] = "second"
    answers(lambda system, facts: said if "FIRST" in facts else {"things": [{"words": "average net salary", "needs": "", "entry": "orders.net"}]})
    assert asyncio.run(meaning.check(db, "average net salary", [s]))


def test_a_model_that_does_not_answer_never_stops_a_board(shop, monkeypatch):
    db, s, *_ = shop
    asyncio.run(semantics.of(db, s))

    async def down(self, *a, **k):
        raise TimeoutError

    monkeypatch.setattr(OllamaClient, "chat", down)
    assert asyncio.run(meaning.check(db, "orders by status", [s])) == []


def test_files_and_json_fill_the_same_graph_and_a_lost_store_is_loaded_again(tmp_path):
    init_db()
    folder, store = tmp_path / "files", DuckStore(tmp_path / "k" / "x.duckdb")
    folder.mkdir()
    (folder / "sales.csv").write_text("region,amount\nNorth,5\nSouth,7\n")
    (folder / "people.json").write_text(json.dumps({"data": [{"name": "A", "home": {"city": "Kochi"}}, {"name": "B", "home": {"city": "Pune"}}]}))
    (folder / "sales again.csv").write_text((folder / "sales.csv").read_text())                       # the same data twice is one table
    assert store.names() == set()                                                                    # an empty store is no error
    with SessionLocal() as db:
        k = KnowledgeSource(name="t-files", kind="local_folder", config={"path": str(folder)})
        db.add(k)
        db.commit()
        first = service.scan(db, k, store)
        assert first["tables"] == 2 and not first["errors"] and k.status == "ready"
        assert "home_city" in {c["name"] for d in db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.source_id == k.id)) for c in d.columns}
        assert service.scan(db, k, store)["profiled"] == 0
        store.path.unlink()
        assert service.scan(db, k, store)["profiled"] == 2
        (folder).rename(tmp_path / "elsewhere")
        folder.mkdir()                                                                                # a process that does not see the files forgets nothing
        gone = service.scan(db, k, store)
        assert gone["removed"] == 0 and gone["unchanged"] == 2 and len(store.names()) == 2 and k.status == "ready"
        for d in db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.source_id == k.id)):
            db.delete(d)
        db.delete(k)
        db.commit()


def test_the_answer_goes_on_with_the_board_that_was_asked_for(shop, monkeypatch):
    from fastapi.testclient import TestClient

    from agentoodle.api.routes import chat as route
    from agentoodle.main import app

    ran = []

    async def run(payload, db, **k):
        ran.append((payload.prompt, payload.app_id, k))
        return {"kind": "answer", "message": "ok"} if len(ran) > 1 else route.ask_about_board(meaning.NeedsAnswer("Shop has no “country”. What should I do?", ["Use city (customers)", meaning.LEAVE], "country", "", {}), payload.prompt)

    async def none(*a, **k):
        return None

    from agentoodle import chatcaps
    from agentoodle.llm.decider import Decision

    async def board(*a, **k):
        return Decision(intent="board", reason="", reply="", model="t", source="t")

    monkeypatch.setattr(route, "_run_request", run)
    monkeypatch.setattr(route, "decide_intent", board)
    from types import SimpleNamespace

    async def understood(*a, **k):
        return SimpleNamespace(full_text="")

    monkeypatch.setattr(chatcaps, "understand", understood)
    monkeypatch.setattr(chatcaps, "run", none)
    client = TestClient(app)
    first = client.post("/api/v1/chat", json={"prompt": "Create a board: revenue per country"}).json()
    assert "choose" in first, first
    assert first["choose"]["goes_on"] == {"board": None, "schedule": False}
    client.post("/api/v1/chat", json={"prompt": "Use city (customers)", "session_id": first["session_id"]})
    prompt, board_id, how = ran[1]
    assert board_id is None and how["board_override"] is True and prompt.startswith("Create a board: revenue per country") and prompt.endswith("Use city (customers)")


def test_a_period_is_cut_by_the_unit_it_is_named_after_and_left_out_means_left_out():
    from agentoodle.apps.generator import _CUT

    assert _CUT.findall("SELECT date_trunc('day', ordered_on) AS month, SUM(x)") == [("day", "month")]
    assert _CUT.findall("SELECT date_trunc('month', CAST(d AS date))::date AS \"month\"") == [("month", "month")]
    asked = f"a board\n\nShop has no “country”. The nearest it has is city (customers). What should I do? {meaning.LEAVE}"
    assert "No widget for “country”" in meaning.told([], asked) and meaning.told([], "a board") == ""
