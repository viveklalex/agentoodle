"""Results of hundreds of thousands of characters: kept whole, shown in part, read and searched by reference."""
import re
import os
import time
from uuid import uuid4

import pytest

from agentoodle.llm import context
from agentoodle.orchestration import shelf


@pytest.fixture(autouse=True)
def place(tmp_path, monkeypatch):
    monkeypatch.setattr(shelf, "_root", lambda: tmp_path / "results")
    monkeypatch.setattr(shelf, "ROOM", 0)                 # whatever the disk of this computer has left
    yield tmp_path / "results"
    shelf.written()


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
    shelf.written()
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
    shelf.written()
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


def test_a_long_result_can_be_read_before_the_disk_has_it_and_when_the_disk_refuses(place, monkeypatch):
    import threading
    from pathlib import Path

    job, go = str(uuid4()), threading.Event()
    real = Path.write_bytes
    monkeypatch.setattr(Path, "write_bytes", lambda self, data: go.wait(20) and real(self, data))
    ref = shelf.keep(LONG, job)                                      # comes back although nothing was written yet
    assert shelf.whole(job, ref) == LONG and shelf.any_kept(job) and shelf.whole(str(uuid4()), ref) is None
    go.set()
    shelf.written()
    assert (place / job / f"{ref}.gz").is_file() and not shelf._ON_THE_WAY and shelf.whole(job, ref) == LONG

    def full(self, data):
        raise OSError("disk full")
    monkeypatch.setattr(Path, "write_bytes", full)
    other = shelf.keep(LONG + "x", job)
    shelf.written()
    assert not (place / job / f"{other}.gz").exists() and shelf.whole(job, other) == LONG + "x"
    shelf._ON_THE_WAY.clear()


def test_on_a_full_disk_nothing_is_lost_and_it_is_written_as_soon_as_there_is_room(place, monkeypatch):
    """Under 500 MB the end of every long result was cut off, on a computer whose disk had 222 MB left (2026-12-31)."""
    job = str(uuid4())
    monkeypatch.setattr(shelf, "ROOM", 1 << 60)
    refs = [shelf.keep(LONG + str(n), job) for n in range(2)]
    shelf.written()
    assert not list((place / job).glob("*.gz")) and [shelf.whole(job, r) for r in refs] == [LONG + "0", LONG + "1"]
    monkeypatch.setattr(shelf, "ROOM", 0)
    shelf.keep("something else", job)
    for _ in range(5):
        shelf.written()
    assert len(list((place / job).glob("*.gz"))) == 3 and not shelf._ON_THE_WAY and shelf.whole(job, refs[0]) == LONG + "0"
