"""A table an agent made is held against what it read: what was typed from memory and stands nowhere, and what belongs to another entry (core/sources.py)."""
import asyncio
import json
import uuid
from pathlib import Path

from openpyxl import Workbook

from agentoodle.core import sources, tools

READ = [{"index": 1, "summary_text": "₹1,482 • 27 Dec", "detail_text": "Order id\nORD111\nGrape Juice - 1 ltr\n₹99\nplaced on Sun, 27 Dec'26"},
        {"index": 2, "summary_text": "₹145 • 21 Dec", "detail_text": "Order id\nORD222\nAshwagandha Capsules 60\n₹145\nplaced on Mon, 21 Dec'26"}]


def _book(path: Path, rows) -> Path:
    book = Workbook()
    for r in rows:
        book.active.append(r)
    book.save(path)
    return path


def _sources(tmp_path):
    (tmp_path / "_browser_data").mkdir()
    (tmp_path / "_browser_data" / "c.json").write_text(json.dumps({"items": READ}), encoding="utf-8")
    text = json.dumps({"ok": True, "content": [json.dumps({"ok": True, "data_path": "_browser_data/c.json", "note": "Only the first two are told here"})]})
    return [sources.words(r.replace("\\n", " ")) for r in sources._records(text, tmp_path)]


def test_what_was_typed_from_memory_is_found_with_its_row(tmp_path):
    rows = [["Date", "Order", "Items", "Total"], ["2026-12-27", "ORD111", "Grape Juice - 1 ltr", 1482], ["21 Dec 2026", "ORD111", "Ashwagandha Capsules 60\nNice Almonds 200 g", 145]]
    program = f"rows = {rows!r}"
    found = sources.held({"o.xlsx": _book(tmp_path / "o.xlsx", rows)}, program, _sources(tmp_path))["o.xlsx"]
    assert [x["value"] for x in found["in_no_source"]] == ["Nice Almonds 200 g"]
    assert [x["does_not_stand_with_the_rest_of_the_row"] for x in found["from_another_source_than_the_rest"]] == [{"Order": "ORD111"}]
    assert "row 3" in sources.told({"o.xlsx": found})


def test_nothing_is_said_about_a_right_table_a_loaded_one_and_ones_own_words(tmp_path):
    read = _sources(tmp_path)
    right = [["Date", "Order", "Total"], ["27.12.2026", "ORD111", "₹1,482.00"], ["Dec 21, 2026", "ORD222", 145], ["All", None, 1627]]
    assert sources.held({"r.xlsx": _book(tmp_path / "r.xlsx", right)}, f"rows = {right[:3]!r}; total = sum(r[2] for r in rows)", read) == {}
    wrong = [["Order", "Items"], ["ORD111", "Something else entirely"]]                    # not typed: the program had it from somewhere, and that is not for this to judge
    assert sources.held({"w.xlsx": _book(tmp_path / "w.xlsx", wrong)}, "import json; rows = json.load(open(p))", read) == {}
    mine = [["Day", "Do"], ["Monday", "Run three kilometres"], ["Tuesday", "Rest and stretch"]]
    (tmp_path / "plan.csv").write_text("\n".join(",".join(r) for r in mine), encoding="utf-8")
    assert sources.held({"plan.csv": tmp_path / "plan.csv"}, f"rows = {mine!r}", read) == {}


def test_a_sheet_with_ones_own_headings_is_no_fault_beside_one_that_is_held(tmp_path):
    """Five notes about the names of a summary had come with each table, and the answer to the person spoke of them (2026-12-31)."""
    from openpyxl import Workbook

    orders, summary = [["Order", "Items"], ["ORD111", "Nice Almonds 200 g"]], [["Metric", "Value"], ["Total December Orders", 1], ["Unique Products", 1]]
    book = Workbook()
    for r in orders:
        book.active.append(r)
    sheet = book.create_sheet("Summary")
    for r in summary:
        sheet.append(r)
    book.save(tmp_path / "s.xlsx")
    found = sources.held({"s.xlsx": tmp_path / "s.xlsx"}, f"a = {orders!r}; b = {summary!r}", _sources(tmp_path))["s.xlsx"]
    assert [x["value"] for x in found["in_no_source"]] == ["Nice Almonds 200 g"] and "from_another_source_than_the_rest" not in found


def test_a_program_is_told_with_its_result_and_opens_what_the_browser_kept(tmp_path):
    asked = []

    async def call(tool, args, as_written=None):
        assert tool == tools.PYTHON, "what the browser kept lies beside the program already"
        (tmp_path / "outputs").mkdir(exist_ok=True)
        (tmp_path / "outputs" / "o.csv").write_text("a\nb", encoding="utf-8")
        return {"ok": True, "saved_on_your_computer": [tools_folder() + "/o.csv"]}

    async def held(files, program):
        asked.append((files, program))
        return {"o.csv": {"note": "look"}}

    from agentoodle.agents.fundamentals import their_folder as tools_folder

    said = asyncio.run(tools.run_code({"program": "x = 1", "files": ["_browser_data/c.json"]}, call, tmp_path, held))
    assert said["held_against_what_you_read"] == {"o.csv": {"note": "look"}} and list(asked[0][0].values())[0].read_text(encoding="utf-8") == "a\nb"
    assert said["tables_as_they_stand_now"][tools_folder() + "/o.csv"] == "1: a\n2: b"


def test_what_stands_in_a_table_is_told_sheet_by_sheet(tmp_path):
    book = Workbook()
    book.active.append(["Item", "Quantity"])
    book.active.append(["1 ltr x 1", None])
    book.create_sheet("Sum").append(["Total", 7012])
    book.save(tmp_path / "t.xlsx")
    (tmp_path / "broken.xlsx").write_text("no workbook", encoding="utf-8")
    assert sources.standing({"t": tmp_path / "t.xlsx", "b": tmp_path / "broken.xlsx", "x": tmp_path / "x.txt"}) == {
        "t": "[Sheet]\n1: Item | Quantity\n2: 1 ltr x 1 | \n[Sum]\n1: Total | 7012", "b": "could not be opened as a table"}
    (tmp_path / "long.csv").write_text("\n".join(f"row {i}" for i in range(9000)), encoding="utf-8")
    text = sources.standing({"l": tmp_path / "long.csv"}, str(uuid.uuid4()))["l"]
    assert "1: row 0" in text and "9000: row 8999" in text and len(text) < sources.STANDS + 1000



def test_the_headings_of_rows_are_no_values_even_when_the_page_has_some_of_their_words(tmp_path):
    """A right table was made anew from an old file, and came out wrong, only because of this note (2027-01-01)."""
    read = _sources(tmp_path)
    summary = [["Metric", "Value"], ["Total December Orders", 2], ["Order placed", "21 Dec 2026"], ["Orders with Missing Details", 7]]
    program = "a = 'Total December Orders'; b = 'Order placed'; c = 'Orders with Missing Details'; d = len(rows)"
    assert sources.held({"s.xlsx": _book(tmp_path / "s.xlsx", summary)}, program, read) == {}
    typed = [["Item", "Price"], ["Grape Juice", 99], ["Nice Almonds", 145]]                 # the values beside them were typed too: then the first column is no heading
    found = sources.held({"t.xlsx": _book(tmp_path / "t.xlsx", typed)}, f"rows = {typed!r}", read)["t.xlsx"]
    assert [x["value"] for x in found["in_no_source"]] == ["Nice Almonds"]


SEASONS = "Team Name\tYear\tWins\tLosses\tWin %\n" + "\n".join("\t".join(r) for r in [
    ("New York Islanders", "1991", "34", "35", "0.425"), ("New York Rangers", "1991", "50", "25", "0.625"), ("New York Islanders", "1992", "40", "37", "0.476"),
    ("New York Rangers", "1992", "34", "39", "0.405"), ("New York Rangers", "1993", "52", "24", "0.619"), ("New York Rangers", "1994", "22", "23", "0.458")])


def test_a_row_of_an_answer_that_joins_values_of_different_rows_is_found(tmp_path):
    """Three seasons were picked out of 42 rows by eye, and two came out with the year of the row below (2027-01-01)."""
    (tmp_path / "t.json").write_text(json.dumps({"text": SEASONS + "\nNew York Rangers\t2011\t51\t24\t0.622"}), encoding="utf-8")
    came = json.dumps({"ok": True, "content": [json.dumps({"ok": True, "text": SEASONS, "data_path": "t.json"})]})
    read = [r for t in sources._leaves(came, tmp_path) for r in sources._lines(t)]
    answer = "Found:\n\n| Team | Year | Wins | Losses |\n|---|:---:|---|---|\n| **New York Rangers** | {} | 50 | 25 |\n| New York Rangers | 2011 | 51 | 24 |\n\nThree in all."
    said = sources.mixed(answer.format(1992), read)
    assert said.count("\n") == 0 and "“1992” does not stand in one row with the rest" in said and "New York Rangers | 1991 | 50 | 25" in said
    assert sources.mixed(answer.format(1991), read) == ""
    # what was reckoned, rounded or is the agent's own says nothing, nor does a table about something else or one without anything read
    assert sources.mixed("| Team | Seasons | Best |\n|---|---|---|\n| New York Rangers | 5 | 52 |\n| New York Islanders | 2 | 40 |", read) == ""
    assert sources.mixed("| Team | Year | Win % |\n|---|---|---|\n| New York Rangers | 1991 | 62.5 |", read) == ""
    assert sources.mixed(answer.format(1992), []) == "" and sources.mixed("no table | here", read) == ""


def test_data_typed_into_a_program_that_is_not_what_was_read_is_found():
    """Seventeen rows of a page were typed from memory with invented figures, while the page lay in a file (2027-01-01)."""
    read = sources._lines(SEASONS)
    lines = SEASONS.replace("\t", "\\t").replace("\n", "\\n")
    assert sources.retyped(f'page = "{lines}"\nprint(len(page))', read) == {}
    wrong = sources.retyped(f'page = "{lines}"'.replace("1993\\t52", "1992\\t52"), read)
    assert len(wrong["rows"]) == 1 and "New York Rangers | 1993 | 52 | 24" in wrong["rows"][0] and "data_path" in wrong["note"]
    listed = 'rows = [("New York Rangers", 1991, 50, 25), ("New York Rangers", {}, 52, 24)]\nbest = {{"team": "New York Islanders", "year": 1991, "wins": 34}}'
    assert sources.retyped(listed.format(1993), read) == {} and len(sources.retyped(listed.format(1994), read)["rows"]) == 1
    # a program that loads its data, and one that has nothing to do with what was read
    assert sources.retyped("import json\nrows = json.load(open(p))\nsizes = (3, 4, 5)", read) == {} and sources.retyped("x = [1, 2, 3]", []) == {}


def test_a_saved_file_that_is_named_wrongly_is_answered_with_those_that_are_there(tmp_path, monkeypatch):
    """The name of a saved page was copied with a slip, and three pages were opened anew (2027-01-01)."""
    from types import SimpleNamespace

    from agentoodle.core import loop

    (tmp_path / "_browser_data").mkdir()
    (tmp_path / "_browser_data" / "text_akmz.json").write_text("{}", encoding="utf-8")
    me = loop.Loop.__new__(loop.Loop)
    me.workspace, me.job = tmp_path, SimpleNamespace(made=["_browser_data/text_akmz.json", "outputs/a.csv"])

    async def run_code(args, *_):
        return {"ok": False, "error": "No such file"}

    monkeypatch.setattr(loop.tools, "run_code", run_code)
    said = asyncio.run(me._code({"program": "open('_browser_data/text_akmx.json'); open('_browser_data/text_akmz.json')"}))["not_there"]
    assert said["files"] == ["_browser_data/text_akmx.json"] and said["saved_in_this_job"] == ["_browser_data/text_akmz.json"]
    assert "not_there" not in asyncio.run(me._code({"program": "open('_browser_data/text_akmz.json')"}))
