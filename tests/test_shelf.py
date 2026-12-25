"""Results of hundreds of thousands of characters: kept whole, shown in part, read and searched by reference."""
import asyncio
import re
import os
import time
from uuid import uuid4

import pytest

from agentoodle.llm import context
from agentoodle.orchestration import execution_manager, fan_in, handoff, shelf


@pytest.fixture(autouse=True)
def place(tmp_path, monkeypatch):
    monkeypatch.setattr(shelf, "_root", lambda: tmp_path / "results")
    return tmp_path / "results"


LONG = "".join(f"Row {i}: pump {i} of maker M{i % 7}, {i * 3} bar\n" for i in range(30_000))            # more than a million characters


def test_a_long_result_is_kept_whole_and_every_part_can_be_reached(place):
    job = str(uuid4())
    seen = shelf.shown(LONG, 20_000, job)
    ref = seen.split('ref "')[1][:11]
    assert len(LONG) > 1_000_000 and len(seen) < 21_000 and seen.startswith("Row 0:") and seen.endswith(LONG[-100:])
    got = shelf.read(job, ref, find="pump 17345")
    assert any("Row 17345: pump 17345 of" in p["text"] for p in got["parts"])
    at, parts = 0, []
    while at is not None:
        got = shelf.read(job, ref, start=at, room=200_000)
        parts.append(got["text"])
        at = got.get("next_start")
    assert "".join(parts) == LONG
    assert shelf.keep(LONG, job) == ref and len(list((place / job).glob("*"))) == 1                       # the same text once
    assert next((place / job).glob("*.gz")).stat().st_size < len(LONG) / 4


def test_only_its_own_job_reads_it_and_no_other_file():
    job = str(uuid4())
    ref = shelf.keep(LONG, job)
    assert not shelf.read(str(uuid4()), ref)["ok"] and not shelf.read(job, "../../etc/passwd")["ok"] and not shelf.read("..", ref)["ok"]
    assert shelf.read(job, ref, find="helicopter")["found"] == 0 and shelf.any_kept(job) and not shelf.any_kept(str(uuid4()))


def test_outside_a_job_the_cut_is_said():
    assert "80 more characters exist" in shelf.shown("x" * 100, 20) and shelf.shown("short", 20) == "short"


def test_old_ones_are_cleared_away(place):
    old = place / str(uuid4())
    old.mkdir(parents=True)
    os.utime(old, (time.time() - 9 * 86400,) * 2)
    shelf.keep("something new", uuid4())
    assert not old.exists()


def test_what_makes_room_in_a_long_talk_can_be_read_again():
    job = str(uuid4())
    shelf.JOB.set(job)
    talk = [{"role": "user", "content": "q"}, *({"role": "tool", "content": f"result {i} " + "z" * 9000} for i in range(12))]
    short = context.fit(talk, 16_000, local=False)
    first = next(m["content"] for m in short if "result_read" in m["content"])
    ref = first.split('ref "')[1][:11]
    assert shelf.read(job, ref)["text"].startswith("result ") and context.fit(talk, 16_000, local=False) == short
    shelf.JOB.set("")


def test_a_handed_result_that_is_cut_says_where_the_rest_is(monkeypatch):
    monkeypatch.setattr(handoff, "room", lambda model: 5000)
    job = str(uuid4())
    got = handoff.give({"finder": {"output": LONG}}, None, job)["finder"]["output"]
    assert "cut here" in got and "Row 29000:" in shelf.read(job, got.split('ref "')[1][:11], find="Row 29000")["parts"][0]["text"]


def test_hundreds_of_results_come_with_their_originals(monkeypatch):
    async def together(rows, room, *a):
        return [(n, t[:20]) for n, t in rows]
    monkeypatch.setattr(fan_in, "together", together)
    monkeypatch.setattr(handoff, "room", lambda model: 5000)
    job = str(uuid4())
    out = asyncio.run(fan_in.for_step({f"a{i}": {"agent_name": f"Agent {i}", "output": "y " * 900 + ("closed for good " if i in (7, 212) else "open ") + "z " * 900} for i in range(1000)}, {}, job=job,
                                      about={"a212": {"about": "shop 212", "state": "succeeded"}}))
    last = list(out.values())[-1]["output"]
    ref = last.split('ref "')[1][:11]
    got = shelf.read(job, ref, find="closed for good")
    assert "1000 results" in last and got["found"] == 2 and [r["from"] for r in got["shown"]] == ["Agent 7", "Agent 212"]             # found, and whose it is
    assert got["shown"][1]["about"] == "shop 212" and "closed for good" in got["shown"][1]["text"]
    assert got["found_in"] == ["Agent 7", "Agent 212"] and len(got["shown"][0]["text"]) < 800
    prices = shelf.keep_records([{"from": f"Shop {i}", "text": f"Price {i + 100} EUR"} for i in range(300)], job)
    mine = shelf.read(job, prices, find="250")
    assert mine["found_in"] == ["Shop 250"] and "Price 350" in mine["shown"][0]["text"] and "1 other" in mine["also"]                 # not shop 150, whose price is 250
    one = shelf.read(job, ref, who="Agent 212")
    assert one["found"] == 1 and len(one["shown"][0]["text"]) > 3000 and shelf.read(job, ref, who="Agent 5000")["found"] == 0
    at, names = 0, []
    while at is not None:                                                                                                            # all of them, page by page
        page = shelf.read(job, ref, start=at)
        names += [r["from"] for r in page["shown"]]
        at = page.get("next_start")
    assert names == [f"Agent {i}" for i in range(1000)]


def test_a_finished_list_reaches_the_person_whole():
    rows = [{"what": f"Pump {i}", "url": f"https://p.test/{i}", "files": [f"C:/out/Pump_{i}.pdf"]} for i in range(5)]
    answer = "Done:\n- Pump 0 https://p.test/0\n- Pump 3, see Pump_3.pdf"
    whole = shelf.whole_list(answer, rows)
    assert whole.startswith(answer) and all(whole.count(f"https://p.test/{i}") == 1 for i in (0, 1, 2, 4)) and "C:/out/Pump_4.pdf" in whole
    assert shelf.whole_list("The weather is fine.", rows) == "The weather is fine." and shelf.whole_list(whole, rows) == whole
    run = {"tools_used": [{"name": "document_write", "result": {"ok": True, "path": "outputs/a.pdf", "path_on_computer": "C:/out/a.pdf"}}, {"name": "web", "result": {"ok": True}}]}
    assert execution_manager._saved_files(run) == ["C:/out/a.pdf"]


def test_a_thousand_messages_are_read_with_one_look_and_a_long_one_whole():
    from agentoodle.communication import mail

    job = str(uuid4())
    shelf.JOB.set(job)
    inbox = [{"from": f"Agent {i}", "text": f"Price {i} is {i * 3}. " + "w" * (3000 if i % 2 else 0), "question": False, "answer": False} for i in range(1000)]
    seen = mail.told(inbox[:mail.AT_ONCE])
    assert len(seen) < 45_000 and all(f"[Agent {i}]" in seen for i in range(500)) and "Price 100 is 300. " in seen
    ref = seen.split('ref "')[1][:11]
    assert "Price 377 is 1131." in shelf.read(job, ref, who="Agent 377")["shown"][0]["text"]
    assert "ref" not in mail.told(inbox[:1])
    shelf.JOB.set("")


def test_code_counts_over_all_of_them():
    job = str(uuid4())
    ref = shelf.keep_records([{"from": f"Shop {i}", "text": f"District {i % 4}. Price of the pump: {1000 + i:,} EUR. " + ("closed" if i > 997 else "")} for i in range(1000)] + [{"from": "Shop X", "text": "no answer"}], job)
    got = shelf.read(job, ref, take="Price of the pump:")
    assert got["lowest"][0] == {"value": 1000, "from": "Shop 0"} and got["highest"][0]["value"] == 1999 and got["sum"] == sum(range(1000, 2000))
    assert got["with_a_number"] == 1000 and got["for_example"] == ["Shop X"] and shelf.read(job, ref, take="price of the pump", find="closed")["looked_at"] == 2
    lines = shelf.keep("\n".join(f"Order {i}: {i * 2} units, sent" for i in range(1, 101)), job)
    assert shelf.read(job, lines, take="units")["sum"] == 10100 and shelf.read(job, lines, take="kilograms")["with_a_number"] == 0


def test_a_search_goes_on_where_it_is_told_to():
    job = str(uuid4())
    ref = shelf.keep("\n".join(f"Job {i} datePosted 2026-12-{i % 28 + 1:02d} " + "x" * 900 for i in range(120)), job)
    seen, at, pages = set(), 0, 0
    while at is not None and pages < 50:
        got = shelf.read(job, ref, find="datePosted", start=at)
        assert at == 0 or got["parts"][0]["start"] >= at
        seen |= {int(n) for p in got["parts"] for n in re.findall(r"Job (\d+) datePosted", p["text"])}
        at, pages = got.get("next_start"), pages + 1
    assert seen == set(range(120)) and pages > 1
    assert shelf.read(job, ref, find="datePosted", start=10**7)["parts"] == []


def test_the_beginning_of_a_very_long_talk_can_be_read_again(place):
    """It used to shrink to one line for every step: what was decided and found early was gone."""
    import re
    import uuid

    from agentoodle.llm.context import fit

    job = str(uuid.uuid4())
    shelf.JOB.set(job)
    try:
        talk = [{"role": "system", "content": "s"}, {"role": "user", "content": "the task"}]
        for n in range(60):
            talk.append({"role": "assistant", "content": f"In step {n} I chose number {n * 7} because " + "of this " * 120})
        cut = "\n".join(str(m["content"]) for m in fit(talk, 4096, 512, local=True))
        assert "number 7 because" in cut or "condensed" in cut
        ref = re.search(r'ref "(r[0-9a-f]{10})"', cut).group(1)
        assert "I chose number 7 because" in str(shelf.read(job, ref, find="step 1 number 7"))
    finally:
        shelf.JOB.set("")
