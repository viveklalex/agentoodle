import asyncio
import re

from agentoodle.orchestration import fan_in, handoff


class Shortens:
    def __init__(self, forgets=()):
        self.calls, self.forgets = 0, forgets

    async def chat(self, messages, **_):
        self.calls += 1
        rows = re.findall(r"^### (\d+)\n(.*)\n(.*)", messages[1]["content"], re.M)
        return {"content": "\n".join(f"### {n}\n{re.search(r'price [0-9]+', text)[0]}" for n, name, text in rows if name not in self.forgets)}


def test_none_of_four_hundred_results_gets_lost_on_the_way_to_one_agent():
    outputs = {f"w{i}": {"agent_name": f"Worker {i}", "output": f"price {i * 11} " + "word " * 300, "tools_used": []} for i in range(400)}
    client = Shortens(forgets=("Worker 399",))
    got = handoff.give(asyncio.run(fan_in.for_step(outputs, {"description": "Compare the prices"}, client)), None)
    assert client.calls >= 2 and sum(len(o["output"]) for o in got.values()) <= handoff.room(None)
    assert all(f"price {i * 11}" in got[f"w{i}"]["output"] for i in range(400))                     # also the one the model left out


def test_what_fits_is_not_touched_and_thousands_keep_their_names():
    client = Shortens()
    few = {f"w{i}": {"output": "price 1", "tools_used": []} for i in range(20)}
    assert asyncio.run(fan_in.for_step(few, {}, client)) is few and client.calls == 0
    rows = asyncio.run(fan_in.together([(f"n{i}", f"price {i} " + "x" * 100) for i in range(3000)], 60000, "", None, client))
    assert len(rows) == 3000 and all(n == f"n{i}" for i, (n, _) in enumerate(rows)) and sum(len(n) + len(t) for n, t in rows) <= 66000


def test_a_short_version_on_the_line_of_its_number_counts():
    class Model:
        async def chat(self, messages, **k):
            return {"content": "### 1 Price 531\n### 2\nPrice 354\n### 3: Shop C, price 604"}
    got = asyncio.run(fan_in._shorter(Model(), None, "compare the prices", [(n, "long " * 90) for n in ("Shop A", "Shop B", "Shop C")], 300))
    assert [t for _, t in got] == ["Price 531", "Price 354", "price 604"]
