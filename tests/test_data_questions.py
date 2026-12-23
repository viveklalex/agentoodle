"""Which tables a question needs, and which names it holds, is read by the model; the code checks that against the data."""
import asyncio
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from agentoodle.db import Base
from agentoodle.knowledge import ontology
from agentoodle.knowledge.planner import QueryEngine
from agentoodle.models import KnowledgeDataset, KnowledgeSource


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        src = KnowledgeSource(name="files", kind="folder", config={})
        s.add(src)
        s.flush()
        for name, cols in (("products", ["id", "name"]), ("orders", ["id", "product_id", "quantity"])):
            s.add(KnowledgeDataset(source_id=src.id, kind="table", name=name, path=name, format="csv", status="ready", row_count=9, columns=[{"name": c, "type": "TEXT"} for c in cols]))
        s.commit()
        yield s


def engine_that_says(**said):
    class Model:
        async def chat(self, messages, **kw):
            if "tables" in kw["response_format"]["properties"]:
                return {"content": json.dumps(said)}
            return {"content": json.dumps({n: "no_name" for n in kw["response_format"]["required"]})}
    e = QueryEngine.__new__(QueryEngine)
    e.ollama = Model()
    return e


def test_the_table_with_the_answer_goes_before_the_one_that_shares_a_word(db):
    q = "welche products gehen am besten?"
    e = engine_that_says(tables=[1, 99], answer_from="rows", parts=[{"words": "am besten", "is": "amount"}])
    words_only = e.understand(db, q)
    assert [t["dataset"].name for t in words_only["tables"]] == ["products", "orders"][:len(words_only["tables"])]
    read = asyncio.run(e.read(db, q))
    listed = e.understand(db, q, read=read)
    assert read["kind"] == "numbers" and len(read["tables"]) == 1 and listed["tables"][0]["dataset"].name == read["tables"][0]


def test_only_names_that_stand_in_the_question_are_searched_and_missing_ones_are_judged_twice(db):
    e = engine_that_says(tables=[0], answer_from="rows", parts=[{"words": "Acme", "is": "proper_name"}, {"words": "Bolt Ltd", "is": "proper_name"}, {"words": "March", "is": "time"}])
    assert asyncio.run(e.read(db, "orders of Acme in March"))["names"] == ["Acme"]
    assert asyncio.run(e.really_names(["Which product"])) == []


def test_a_column_is_what_the_model_read_not_what_its_name_sounds_like():
    col = {"name": "wert", "type": "DOUBLE", "distinct": 90}
    assert ontology.semantic_type(col, 100) == "measure"
    assert ontology.semantic_type({**col, "is": "money"}, 100) == "money"
    assert ontology.semantic_type({"name": "total_id", "type": "BIGINT", "is": ""}, 100) == "identifier"
    assert ontology.concept_for({"name": "cust_name", "distinct": 5}, "text", "Order")[0] == "Customer Name"


def test_a_dashboard_asks_what_the_request_names_and_works_without_the_model(db, monkeypatch):
    from agentoodle.knowledge import analysis
    from agentoodle.llm import judge

    monkeypatch.setattr(analysis, "engine", engine_that_says(tables=[0], answer_from="rows", parts=[]))

    async def says(*a, **k):
        return {"questions": ["a?", "b?", "a?", "c?"]}

    async def silent(*a, **k):
        return None

    monkeypatch.setattr(judge, "ask", says)
    assert asyncio.run(analysis.dashboard_questions(db, "orders dashboard"))[0] == ["a?", "b?", "c?"]
    monkeypatch.setattr(judge, "ask", silent)
    qs, focus = asyncio.run(analysis.dashboard_questions(db, "orders dashboard"))
    assert focus == "orders" and qs[0] == "What is the number of rows in orders?"


def test_a_document_answer_that_says_not_there_is_asked_once_more():
    replies = [{"sentence": "", "in_passages": False, "answer": "Dazu steht nichts da."}, {"sentence": "Kohlefilter alle 6 Monate tauschen.", "in_passages": True, "answer": "Alle 6 Monate [1]."}]

    class Model:
        async def chat(self, *a, **k):
            return {"content": json.dumps(replies.pop(0))}
    e = QueryEngine.__new__(QueryEngine)
    e.ollama = Model()
    text = [{"text": "Kohlefilter alle 6 Monate tauschen."}]
    assert asyncio.run(e.answer_documents("Wie oft den Kohlefilter tauschen?", text)) == "Alle 6 Monate [1]."
    replies[:] = [{"sentence": "", "in_passages": False, "answer": "no"}] * 2
    assert "Kohlefilter alle 6 Monate" in asyncio.run(e.answer_documents("Kohlefilter tauschen wann?", text))
