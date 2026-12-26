"""Which files are in a folder, and which of them changed: asked quickly, and never answered from an old look (agentoodle/folders.py, 2026-12-26)."""
import os
import time

from agentoodle import folders


def _old(folder):
    past = time.time() - 60
    os.utime(folder, (past, past))


def test_it_finds_what_a_walk_finds_and_notices_what_comes_and_goes(tmp_path):
    inner = tmp_path / "a" / "b"
    inner.mkdir(parents=True)
    (tmp_path / "one.txt").write_text("1")
    (inner / "two.txt").write_text("2")
    for f in (inner, tmp_path / "a", tmp_path):
        _old(f)
    assert folders.files(tmp_path) == sorted(p for p in tmp_path.rglob("*") if p.is_file())
    assert str(inner) in folders._known                                       # it is not read again as long as it does not change
    (inner / "three.txt").write_text("3")
    assert [p.name for p in folders.files(tmp_path)] == ["three.txt", "two.txt", "one.txt"]
    (inner / "two.txt").unlink()
    assert [p.name for p in folders.files(tmp_path)] == ["three.txt", "one.txt"]


def test_a_folder_that_changed_just_now_is_read_again(tmp_path):
    (tmp_path / "one.txt").write_text("1")
    folders.files(tmp_path)
    assert str(tmp_path) not in folders._known


def test_what_changed_since_then_and_what_is_left_out(tmp_path):
    for name in ("old.txt", "x/mine.txt", "y/theirs.txt"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("1")
    os.utime(tmp_path / "old.txt", (1, 1))
    since = time.time_ns()
    time.sleep(0.05)
    (tmp_path / "x/mine.txt").write_text("22")
    (tmp_path / "y/theirs.txt").write_text("22")
    assert folders.changed(tmp_path, since, lambda folder: folder == "y") == ["x/mine.txt"]
    assert folders.changed(tmp_path / "nowhere", since) == []
