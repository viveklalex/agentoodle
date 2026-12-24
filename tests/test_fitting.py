"""A document for a certain reader: what they ask for comes first, in the words of the material (orchestration/fitting.py)."""
import asyncio
import json

from agentoodle.orchestration import draft

TEXT = """# House of Pumps

Maker of pumps since 1990 in the valley. Runs a school for gardeners. Repairs solar pumps within one day of the call.

- **Kinds:** hand pumps, wind pumps (small, large), solar pumps, spare parts

- Built the wells of 12 villages with hand pumps that children can use
- Repaired 40 solar pumps in one summer, each within a day of the call
- Sings in the choir of the town every Sunday
- Trains the owners so that small repairs need no visit
- Has checked every pump of the valley in spring since 1995
- Keeps the parts of all pumps it ever sold

Certificate of the pump test (Proof)"""
MATERIAL = TEXT + " <https://files.test/f?id=1>"
SAID = {"wants": [{"asks_for": "solar pumps", "lines": [8]}, {"asks_for": "quick help", "lines": [8, 10, 99]}, {"asks_for": "a shop in town", "lines": []}], "names": ["solar pumps", "Diesel"], "drop": [9, 7, 13]}


class Reader:
    def __init__(self, said):
        self.said, self.asked = said, []

    async def chat(self, messages, **k):
        self.asked.append(messages[1]["content"])
        return {"content": json.dumps(self.said)}


def saved(client, **more):
    return asyncio.run(draft.before_saving("document_write", {"title": "Pumps", "format": "pdf", "markdown": TEXT, **more}, {"reader": MATERIAL}, [], client=client,
                                           part="An offer for house Miller", repair_only=True))


def test_what_the_reader_asks_for_comes_first_in_the_words_of_the_material():
    r = Reader(SAID)
    faults, _, call, told = saved(r, for_reader="House Miller needs solar pumps repaired")
    out = call["markdown"].splitlines()
    assert faults == [] and len(r.asked) == 1 and "needs solar pumps" in r.asked[0] and "An offer for house Miller" in r.asked[0]
    points = [x for x in out if x.startswith("- ")]
    assert points[0] == "- **Kinds:** solar pumps, hand pumps, wind pumps (small, large), spare parts"
    assert points[1].startswith("- Repaired 40 solar") and points[2].startswith("- Trains the owners") and not any("choir" in p for p in points) and len(points) == 6
    assert out[2] == "Maker of pumps since 1990 in the valley. Repairs solar pumps within one day of the call. Runs a school for gardeners."
    assert out[-1].startswith("[Certificate of the pump test") and out[-1].endswith("(https://files.test/f?id=1)")
    assert call["fitted"] == ["solar pumps", "quick help"] and any("a shop in town" in t for t in told)


def test_without_a_reader_nobody_is_asked_and_without_an_answer_the_draft_stays():
    r = Reader(SAID)
    assert saved(r)[2]["markdown"].startswith("# House of Pumps\n\nMaker of pumps since 1990 in the valley. Runs a school") and r.asked == []
    call = saved(Reader({"wants": [], "names": [], "drop": []}), for_reader="House Miller")[2]
    assert "- Sings in the choir" in call["markdown"] and "fitted" not in call
