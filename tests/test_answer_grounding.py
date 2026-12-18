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


def test_two_part_question_is_split():
    assert QueryEngine.split_question("What is our total revenue, and which 3 products sold the most?") == [
        "What is our total revenue?", "which 3 products sold the most?"]


def test_dependent_or_single_questions_are_not_split():
    assert QueryEngine.split_question("Show revenue by region and how it changed over time") is None
    assert QueryEngine.split_question("What is the total revenue in the South region?") is None
    assert QueryEngine.split_question("Top 3 products by revenue") is None
