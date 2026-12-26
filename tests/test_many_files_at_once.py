"""One call for many files, judged as one action, and no way round any protection; several calls of one step are judged side by side (2026-12-25)."""
import json

import pytest

from agentoodle import fsguard, taint
from agentoodle.mcp_servers import local_files

FILES = "mcp__computer_files__files"


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(local_files, "resolve", lambda raw, write=False, config=None: local_files.Path(raw))
    for n in ("a.txt", "b.txt", "c.csv"):
        (tmp_path / n).write_text(n)
    return tmp_path


def test_a_list_is_moved_in_one_call_and_nothing_is_written_over(folder):
    (folder / "Tables").mkdir()
    (folder / "Tables" / "c.csv").write_text("older")
    want = [{"path": str(folder / a), "destination": str(folder / b)} for a, b in (("a.txt", "Notes/a.txt"), ("b.txt", "Notes/b.txt"), ("c.csv", "Tables/c.csv"))]
    said = local_files.files_action("move", pairs=want)
    assert said["ok"] is False and said["done"] == 2 and len(said["failed"]) == 1
    assert (folder / "Notes" / "a.txt").read_text() == "a.txt" and (folder / "Tables" / "c.csv").read_text() == "older" and (folder / "c.csv").exists()
    assert local_files.files_action("delete", pairs=want)["ok"] is False


@pytest.mark.parametrize("as_text", [False, True])
def test_every_guard_sees_every_file_of_the_list(as_text):
    want = [{"path": "C:/Users/me/a.txt", "destination": "C:/Users/me/Notes/a.txt"}, {"path": "C:/Users/me/b.txt", "destination": "C:/Windows/System32/b.txt"}]
    args = {"action": "move", "pairs": json.dumps(want) if as_text else want}
    effs = fsguard.effects(FILES, args)
    assert [e.op for e in effs] == ["move", "create"] * 2
    assert any("System32" in p for p in fsguard.call_paths(FILES, args))
    assert fsguard.owners_own(FILES, effs)                      # one place that is not free to write: the whole list stays with the owner
    assert not fsguard.owners_own(FILES, effs[:2])
    assert any("system32" in d for d in taint.destinations(args))


def test_outputs_is_the_same_folder_for_every_tool(monkeypatch):
    from agentoodle.tools import gateway

    monkeypatch.setattr(gateway, "_output_dir_on_computer", lambda: "C:/Users/me/Documents/Made")
    args = {"action": "copy", "path": "C:/Users/me/sales.csv", "destination": "outputs/sales.csv", "pairs": [{"path": "./outputs/a.txt", "destination": "outputs"}]}
    there = fsguard.placed(FILES, args)
    assert there["destination"] == "C:/Users/me/Documents/Made/sales.csv" and there["path"] == args["path"]
    assert there["pairs"][0]["path"] == "C:/Users/me/Documents/Made/a.txt" and there["pairs"][0]["destination"].rstrip("/") == "C:/Users/me/Documents/Made"
    assert fsguard.effects(FILES, {**args, "pairs": None})[0].target.replace("\\", "/") == "C:/Users/me/Documents/Made/sales.csv"
    assert fsguard.placed("workspace_write", {"path": "outputs/a.md"}) == {"path": "outputs/a.md"}
