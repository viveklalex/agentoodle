"""What the platform notices is the person's world, not its own machinery."""
import os
import subprocess
from datetime import timedelta

import pytest
from sqlalchemy import select

from agentoodle.cognition import attention, fsscan, kernel, memory as mem, perception, vitals
from agentoodle.cognition.models import Episode, FileState, utcnow
from agentoodle.db import SessionLocal
from agentoodle.overseer.models import OverseerEvent


@pytest.fixture
def db():
    with SessionLocal() as s:
        yield s


def _event(db, seq, **more):
    e = OverseerEvent(**{"source": "agent", "kind": "tool.completed", "stream": "observation", "actor": "a", "severity": 1, "message": "m", "subject_type": "task", "subject_id": "t",
                         "data": {}, "privacy": "normal", "dedupe_key": f"k{seq}", "ts": utcnow(), **more})
    db.add(e)
    db.flush()
    return e


def test_files_that_git_was_told_to_leave_alone_are_not_news(tmp_path, db):
    for name in ("app/code.py", "data/results/1.json", "app/run.log", "notes/data.md"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x", encoding="utf-8")
    first = perception.scan(db, str(tmp_path))
    assert first["indexed"] == 4 or first["indexed"] == 3                              # no repository yet: everything counts (a log may be of no known kind)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("data/\n*.log\n", encoding="utf-8")
    seen = fsscan.plan(str(tmp_path), {})
    assert {os.path.basename(c["path"]) for c in seen["changes"]} == {"code.py", "data.md", ".gitignore"}
    second = perception.scan(db, str(tmp_path))
    db.commit()
    assert second["deleted"] == 0 and not db.scalars(select(Episode).where(Episode.kind == "file.deleted")).all()         # left out is not deleted
    assert not [f for f in db.scalars(select(FileState.path)) if f.endswith(("1.json", "run.log"))]


def test_the_steps_of_a_job_are_no_memories_of_their_own(db):
    _event(db, 1)
    _event(db, 2, kind="tool.failed", severity=3)
    _event(db, 3, source="computer", kind="disk.low", severity=3, subject_type="disk", subject_id="C")
    assert kernel.sync_overseer(db) == 1
    assert [e.kind for e in db.scalars(select(Episode))] == ["disk.low"]


def test_a_step_that_stops_happening_is_still_noticed(db):
    start = utcnow() - timedelta(days=30)
    for h in range(60):
        db.add(Episode(source="overseer", kind="heartbeat", summary="b", ts=start + timedelta(hours=h), entities=[], data={}))
        if h < 20:
            _event(db, h, ts=start + timedelta(hours=h, minutes=1))
    db.flush()
    assert [q["kind"] for q in vitals.quiet(db)] == ["tool.completed"]


def test_novelty_is_counted_once_for_the_whole_batch(db):
    a = mem.entity(db, "file", "a", "a")
    b = mem.entity(db, "file", "b", "b")
    many = [mem.record(db, "workspace", "file.changed", str(i), entities=[a]) for i in range(4)]
    one = mem.record(db, "workspace", "file.changed", "z", entities=[b])
    bare = mem.record(db, "sensor", "beep", "z")
    seen = attention.seen_lately(db, {"file.changed", "beep"})
    assert (attention.novelty(many[0], seen), attention.novelty(one, seen), attention.novelty(bare, seen)) == (0.25, 1.0, 1.0)


def test_what_the_platform_writes_for_itself_is_no_news(tmp_path, monkeypatch):
    from agentoodle.cognition.memory import norm_key

    ours = tmp_path / "platform" / "data"
    (ours / "results").mkdir(parents=True)
    (tmp_path / "work").mkdir()
    (ours / "results" / "own-xq1.gz").write_bytes(b"1" * 907)
    (tmp_path / "work" / "theirs-xq1.gz").write_bytes(b"2" * 907)
    monkeypatch.setattr(perception, "_own_places", lambda: (norm_key("directory", str(ours)) + "/",))
    db = SessionLocal()
    try:
        perception.scan(db, str(tmp_path))
        said = [e.summary for e in db.scalars(select(Episode).where(Episode.summary.like("%-xq1.gz%")))]
        assert len(said) == 1 and "theirs-xq1.gz" in said[0] and "907 bytes" in said[0]            # and not "0 KB", which was read as empty
        assert perception.scan(db, str(tmp_path))["indexed"] == 0                                  # it is ticked off all the same
        (ours / "results" / "own-xq1.gz").unlink()
        perception.scan(db, str(tmp_path))
        assert not [e for e in db.scalars(select(Episode).where(Episode.kind == "file.deleted")) if "own-xq1" in e.summary]
    finally:
        db.rollback()
        db.close()


def test_docker_says_where_a_folder_lies_on_the_computer():
    windows = r"1565 1439 0:69 /Users/me/My\040Work/platform/data /app/data ro,noatime - 9p C:\134 rw,aname=drvfs;path=C:\;uid=0"
    linux = "88 77 8:1 /home/me/platform/data /app/data rw,relatime master:1 - ext4 /dev/sda1 rw"
    assert perception._mounted("/app/data", windows) == "C:/Users/me/My Work/platform/data"
    assert perception._mounted("/app/data", linux) == "/home/me/platform/data"
    assert perception._mounted("/app/other", linux) is None
