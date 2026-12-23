import asyncio
import json

from agentoodle.knowledge.planner import QueryEngine


RESULT = {"columns": ["product_name", "total_revenue", "total_quantity"],
          "rows": [["Noise-Cancel Headset", 88242.0, 452], ["Wireless Mouse", 9477.5, 404], ["Office Monitor 24", 61173.0, 361]],
          "row_count": 3}


def test_invented_number_is_rejected():
    # The model once answered "Total revenue: 103932.50" — a figure that is in no row and no column total.
    assert not QueryEngine.grounded("Total revenue: 103932.50. Top: Noise-Cancel Headset (452)", RESULT)


def test_numbers_from_rows_and_totals_are_accepted():
    assert QueryEngine.grounded("Noise-Cancel Headset leads with 88,242 (452 units); the three sum to 158,892.50.", RESULT)


def test_table_summary_keeps_query_order():
    text = QueryEngine._table_summary(RESULT)
    assert text.index("Noise-Cancel Headset") < text.index("Wireless Mouse") < text.index("Office Monitor 24")


def _split(results, questions):
    class Model:
        async def chat(self, *a, **k):
            return {"content": json.dumps({"results": results, "questions": questions})}

    engine = QueryEngine.__new__(QueryEngine)
    engine.ollama = Model()
    return asyncio.run(engine.split_question("What is our total revenue, and which 3 products sold the most?"))


def test_a_question_is_split_only_when_the_model_sees_several_results():
    two = ["What is our total revenue?", "Which 3 products sold the most?"]
    assert _split("several", two) == two
    assert _split("one", two) is None
    assert _split("several", two[:1]) is None          # one question left is no split
    assert _split("several", []) is None
