"""One run per item, the part of each agent, and documents to send."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from agentoodle.orchestration.patterns import map_items


class Client:
    def __init__(self, content):
        self.content = content

    async def chat(self, *a, **k):
        if isinstance(self.content, Exception):
            raise self.content
        return {"content": json.dumps(self.content)}


def test_items_are_copied_from_the_result_and_have_to_agree_with_their_count():
    spec, node = {"over": "chosen_things", "from": "a", "max_items": None}, {"name": "n"}
    text = "I chose two.\n\n\n1. **Red ball**\n   Link: https://x.test/1\n2. **Blue ball**\n   Link: https://x.test/2\n\nNot chosen: green ball"

    class Counts(Client):
        asked = 0

        async def chat(self, messages, **k):
            Counts.asked += 1
            rows = [{"name": "Red ball", "first": 2, "last": 3}, {"name": "Blue ball", "first": 4, "last": 5}]
            assert "4: 2. **Blue ball**" in messages[1]["content"]
            return {"content": json.dumps({"thing": "a ball", "how_many": 2, "items": rows[:Counts.asked]})}
    items = asyncio.run(map_items(node, spec, {"a": text}, "goal", Counts(None)))
    assert Counts.asked == 2 and items == ["1. **Red ball**\n   Link: https://x.test/1", "2. **Blue ball**\n   Link: https://x.test/2"]


def test_an_empty_list_is_an_answer_and_an_unreadable_one_is_not():
    spec, node = {"over": "things", "from": None, "max_items": None}, {"name": "n"}
    assert asyncio.run(map_items(node, spec, {"a": "nothing found"}, "goal", Client({"thing": "x", "how_many": 0, "items": []}))) == []
    assert asyncio.run(map_items(node, spec, {"a": "x"}, "goal", Client(RuntimeError("down")))) is None


@pytest.fixture
def saved(monkeypatch, tmp_path):
    from agentoodle.tools import documents
    from agentoodle.tools.gateway import tool_gateway

    monkeypatch.setattr(tool_gateway, "workspace", tmp_path)

    async def write(kind, text, target, max_pages=0):
        if "FAIL" in text:
            raise RuntimeError("no renderer")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(f"{kind}:{text}".encode())
        return {"pages": 2} if kind == "pdf" else {}

    monkeypatch.setattr(documents, "write", write)
    return SimpleNamespace(call=lambda **a: asyncio.run(tool_gateway._document_write(a)), folder=tmp_path)


def test_a_document_to_send_is_a_pdf(saved):
    out = saved.call(title="My letter", markdown="# Me\ntext", format="pdf", max_pages=1)
    assert out["ok"] and out["path"] == "outputs/My_letter.pdf" and out["document"]["format"] == "pdf" and "Shorten" in out["note"]
    assert (saved.folder / "outputs/My_letter.pdf").read_bytes().startswith(b"pdf:# Me")
    with pytest.raises(FileExistsError):
        saved.call(title="My letter", markdown="other", format="pdf")
    with pytest.raises(RuntimeError):
        saved.call(title="My letter", markdown="FAIL", format="pdf", overwrite=True)
    assert [f.name for f in (saved.folder / "outputs").iterdir()] == ["My_letter.pdf"]         # the old one is still whole, no leftovers
    assert saved.call(title="Plan", markdown="x", path="outputs/plan.docx")["document"]["format"] == "docx"
    assert saved.call(title="Note", markdown="x")["path"] == "outputs/Note.md"


def test_every_agent_gets_the_persons_words_as_background_of_its_part():
    from agentoodle.orchestration.engine import _own_part, _whole_request

    long = "Make it for me. " + "x" * 3000 + " Never write in red."
    told = _whole_request(long)
    assert long in told and told.startswith("BACKGROUND") and "not your task" in told
    assert _own_part(told + "\n\nYour specific responsibility: Read the notes") == "Read the notes"
    assert _whole_request("Do it", alone=True) == "The person's request:\nDo it"
    huge = _whole_request("Start wish. " + "y" * 50000 + " End wish.")
    assert "Start wish. " + "y" * 50000 + " End wish." in huge             # a long request is never cut


def test_a_run_for_one_item_is_judged_by_that_item():
    from agentoodle.orchestration.engine import _own_part

    part = _own_part("BACKGROUND\n\n\nYour specific responsibility: Write a letter for each firm.\n\nYour item (2 of 3; do this one only): Mill Ltd, https://m.test\n\nTHE ENTRIES THEMSELVES: other things")
    assert part.startswith("Write a letter for each firm.") and "2 of 3; do this one only): Mill Ltd" in part and "other runs" in part and "ENTRIES" not in part
    assert _own_part("Your specific responsibility: Read it\n\nmore") == "Read it"
