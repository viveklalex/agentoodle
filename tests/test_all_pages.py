"""Who asks for the second page of a list wants the list: the rest is fetched without a thought for each page (core/loop._to_the_end, 2026-12-26)."""
import json

from agentoodle.core import loop
from test_at_once import _run
from test_one_loop import Model, ask, world  # noqa: F401 - the same small world

FILES = "mcp__computer_files__files"


def _pages(world, names, key="next"):  # noqa: F811
    """A list of five pages; each says where the next one begins."""
    def page(args):
        n = int(str(args.get("content") or "p0")[1:])
        return {"ok": True, "content": [json.dumps({"items": [f"{names}{n}a", f"{names}{n}b"], "more": {key: f"p{n + 1}" if n < 4 else None}})]}
    world[1][FILES] = page


def _call(**args):
    return [("files", {"action": "list", "path": "C:/plans", **args})]


def test_the_second_page_brings_all_the_others(world):  # noqa: F811
    _pages(world, "x")
    model = Model(_call(), _call(content="p1"), "Ten.")
    got, _ = _run(ask("how many are there"), model)
    told = model.told[-1][-1]["content"]
    assert got["final_output"] == "Ten." and len(world[0]) == 5 and len(model.told) == 3
    assert '"pages_fetched": 4' in told and 'before": 10' in told and '"complete": true' in told and "x4b" in told


def test_one_page_alone_stays_one_page(world):  # noqa: F811
    _pages(world, "x")
    _run(ask("what is on top"), Model(_call(), "a and b."))
    assert len(world[0]) == 1


def test_another_question_is_not_the_next_page(world):  # noqa: F811
    _pages(world, "x")
    _run(ask("compare"), Model(_call(), [("files", {"action": "list", "path": "C:/other", "content": "p1"})], "Different."))
    assert len(world[0]) == 2


def test_a_page_that_leads_back_to_itself_ends(world):  # noqa: F811
    world[1][FILES] = lambda args: {"ok": True, "content": [json.dumps({"items": [1], "next": "p1"})]}
    _run(ask("all of it"), Model(_call(), _call(content="p1"), "One."))
    assert len(world[0]) == 2


def test_a_very_long_list_is_told_so_far_and_goes_on_from_there(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(loop, "A_WHILE", 0.0)
    _pages(world, "x")
    model = Model(_call(), _call(content="p1"), _call(content="p2"), "More than six.")
    _run(ask("how many are there"), model)
    assert [c[1].get("content") for c in world[0]] == [None, "p1", "p2"]
