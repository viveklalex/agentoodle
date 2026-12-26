"""Hundreds of agents that start in the same moment leave the process answering, and what they share is found out once."""
from __future__ import annotations

import asyncio
import time

import pytest

from agentoodle import turns
from agentoodle.llm import embeddings


def _busy(seconds):
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        pass


async def _longest_wait(work):
    late, going = 0.0, asyncio.gather(*work)
    while not going.done():
        began = time.perf_counter()
        await asyncio.sleep(0.005)
        late = max(late, time.perf_counter() - began)
    return late, await going


def test_others_have_their_turn_between_agents():
    async def agent(n):
        _busy(0.02)
        await asyncio.sleep(0.001)
        _busy(0.02)
        return n

    alone, _ = asyncio.run(_longest_wait([agent(n) for n in range(30)]))
    late, got = asyncio.run(_longest_wait([turns.fair(agent(n)) for n in range(30)]))
    assert got == list(range(30)) and late < alone / 2 and alone > 0.5


def test_a_stop_an_error_and_a_result_get_through():
    async def go():
        async def sleeper():
            try:
                await asyncio.sleep(9)
            except asyncio.CancelledError:
                seen.append("stopped")
                raise

        async def wrong():
            await asyncio.sleep(0)
            raise ValueError("no")

        seen, running = [], asyncio.create_task(turns.fair(sleeper()))
        await asyncio.sleep(0.01)
        _busy(0.01)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        with pytest.raises(ValueError):
            await turns.fair(wrong())
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(turns.fair(asyncio.sleep(9)), 0.02)
        return seen

    assert asyncio.run(go()) == ["stopped"]


def test_what_a_job_shares_is_found_out_once_also_when_one_asker_is_stopped():
    asked = []

    def look(x):
        asked.append(x)
        if len(asked) == 1:
            raise OSError("not now")
        return x * 2

    async def go():
        with pytest.raises(OSError):
            await turns.once("k", look, 2)
        askers = [asyncio.create_task(turns.once("k", look, 2)) for _ in range(20)]       # a failure is not kept
        await asyncio.sleep(0)
        askers[0].cancel()
        got = await asyncio.gather(*askers, return_exceptions=True)
        return [x for x in got if not isinstance(x, BaseException)]

    assert set(asyncio.run(go())) == {4} and len(asked) == 2


def test_a_stored_vector_is_read_once_and_compares_the_same():
    asked, rows = [], {"a": [1.0, 0.0, 2.0], "b": [0.0, 3.0, 0.0], "none": None, "other model": [1.0, 2.0]}

    def load(keys):
        asked.append(sorted(keys))
        return [(k, rows[k]) for k in keys]

    embeddings._kept.pop(("t", 3), None)
    q = [2.0, 1.0, 1.0]
    first, again = (embeddings.likeness("t", q, list(rows), load) for _ in range(2))
    assert first == again and set(first) == {"a", "b"} and asked == [sorted(rows), ["none"]]
    assert all(abs(first[k] - embeddings.cosine(q, rows[k])) < 1e-6 for k in first)
    more = {f"n{i}": [float(i), 1.0, 0.0] for i in range(5)}                       # vectors that come later, some of them known already: each stands for its own row
    both = embeddings.likeness("t", q, ["b", *more, "a"], lambda keys: [(k, more[k]) for k in keys if k in more] + [("a", [9.0, 9.0, 9.0])])
    assert all(abs(both[k] - embeddings.cosine(q, {**rows, **more}[k])) < 1e-6 for k in ("a", "b", *more))
    assert embeddings.cosine([1.0], [1.0, 2.0]) == 0.0 and embeddings.cosine([0.0], [1.0]) == 0.0


def test_only_what_the_questions_need_stays_in_memory(monkeypatch):
    monkeypatch.setattr(embeddings, "KEPT", 3)
    embeddings._kept.pop(("small", 2), None)
    rows = {n: [1.0, float(n)] for n in range(6)}
    load = lambda keys: [(k, rows[k]) for k in keys]  # noqa: E731
    embeddings.likeness("small", [1.0, 0.0], [0, 1, 2], load)
    got = embeddings.likeness("small", [0.0, 1.0], [5, 4, 2], load)
    assert set(embeddings._kept[("small", 2)].at) == {2, 4, 5} and all(abs(got[k] - embeddings.cosine([0.0, 1.0], rows[k])) < 1e-6 for k in got) and len(got) == 3
