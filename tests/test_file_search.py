"""Looking for a file on a whole computer: the nearest first, never minutes of silence, and it goes on where it was."""
from agentoodle.mcp_servers import local_files


def _tree(tmp_path, monkeypatch):
    home = tmp_path / "Users" / "me"
    for f in ("Windows/deep/a.txt", "Users/me/Documents/b.txt", "Users/me/node_modules/c.txt", "Users/me/.hidden/d.txt", "Apps/e.txt"):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text("x", encoding="utf-8")
    monkeypatch.setattr(local_files.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("SystemRoot", str(tmp_path / "Windows"))
    monkeypatch.setattr(local_files, "resolve", lambda path, **k: tmp_path)
    local_files._searches.clear()


def test_the_persons_own_folders_come_first_and_the_systems_last(tmp_path, monkeypatch):
    _tree(tmp_path, monkeypatch)
    found = local_files.tool_search_files(str(tmp_path), "*.txt")
    assert [m["name"].replace("\\", "/").split("/")[-1] for m in found["matches"]] == ["b.txt", "e.txt", "c.txt", "a.txt"]
    assert found["finished"] and "next_offset" not in found


def test_it_tells_what_it_has_and_goes_on_from_there(tmp_path, monkeypatch):
    _tree(tmp_path, monkeypatch)
    first = local_files.tool_search_files(str(tmp_path), "*.txt", max_results=3)
    assert len(first["matches"]) == 3 and not first["finished"] and first["next_offset"] == 3
    rest = local_files.tool_search_files(str(tmp_path), "*.txt", max_results=3, offset=3)
    assert len(rest["matches"]) == 1 and rest["finished"]
    monkeypatch.setattr(local_files, "LOOK", 0.0)                      # no time at all: it says so instead of keeping silent
    late = local_files.tool_search_files(str(tmp_path), "*.md")
    assert late["ok"] and not late["finished"] and "Not everything" in late["note"]


def test_a_search_that_found_nothing_yet_goes_on_and_does_not_begin_again(tmp_path, monkeypatch):
    """Told to go on with offset 0, which means a new search, an agent looked through the same first folders seven times (2026-12-26)."""
    for n in range(30):
        (tmp_path / f"d{n:02}").mkdir()
    (tmp_path / "d29" / "deep").mkdir()
    (tmp_path / "d29" / "deep" / "todo.db").write_text("x")
    real = local_files.time.monotonic
    steps = iter(range(10 ** 6))
    monkeypatch.setattr(local_files, "LOOK", 5)
    monkeypatch.setattr(local_files.time, "monotonic", lambda: next(steps))
    said, looked = local_files.tool_search_files(str(tmp_path), "todo.db"), []
    while not said["finished"] and not said["matches"]:
        looked.append(said["folders_searched"])
        assert said["next_offset"] == -1 and len(looked) < 50
        said = local_files.tool_search_files(str(tmp_path), "todo.db", offset=said["next_offset"])
    monkeypatch.setattr(local_files.time, "monotonic", real)
    assert looked == sorted(set(looked)) and [m["name"].replace("\\", "/") for m in said["matches"]] == ["d29/deep/todo.db"]


def test_one_damaged_document_does_not_end_the_search_of_a_folder(tmp_path):
    (tmp_path / "broken.pdf").write_bytes(b"%PDF-1.4\n1 0 obj\n<< /Length 9999 >>\nstream\nabc")
    (tmp_path / "notes.txt").write_text("the invoice is here", encoding="utf-8")
    found = local_files.tool_search_files(str(tmp_path), contains="invoice")
    assert found["ok"] and [m["name"] for m in found["matches"]] == ["notes.txt"] and found["finished"]
    assert found["could_not_be_read"] == [str(tmp_path / "broken.pdf")]
    assert local_files.tool_read_file(str(tmp_path / "broken.pdf"))["ok"] is False
