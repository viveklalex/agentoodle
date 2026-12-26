"""JavaScript in the code sandbox: it calculates and saves in the workspace, and can reach nothing else."""
import asyncio
import json
import shutil
import sys
from pathlib import Path

import pytest

from agentoodle import folders
from agentoodle.mcp_servers import python_sandbox


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is not installed")
def test_javascript_works_in_the_workspace_and_only_there(tmp_path, monkeypatch):
    monkeypatch.setattr(python_sandbox, "ensure_sandbox", lambda root, packages: Path(sys.executable))
    monkeypatch.setenv("SOME_API_KEY", "hidden")
    (tmp_path / "private.txt").write_text("private", encoding="utf-8")
    server = python_sandbox.build_server(tmp_path / "ws", tmp_path / "sandbox", "")

    def js(code):
        found = asyncio.run(server.call_tool("run_javascript", {"javascript": code}))
        return json.loads((found[0] if isinstance(found, tuple) else found)[0].text)

    done = js("import fs from 'node:fs'; fs.writeFileSync('sum.txt', String([1,2,3].reduce((a,b)=>a+b))); console.log(fs.readFileSync('sum.txt','utf8'), process.env.SOME_API_KEY)")
    assert done["ok"] and done["stdout"].split() == ["6", "undefined"] and done["files_changed"] == ["sum.txt"], done
    outside = json.dumps(str(tmp_path / "private.txt"))
    for bad in (f"import fs from 'node:fs'; console.log(fs.readFileSync({outside},'utf8'))", f"import fs from 'node:fs'; fs.writeFileSync({outside},'x')",
                "import {execSync} from 'node:child_process'; console.log(execSync('whoami').toString())"):
        refused = js(bad)
        assert not refused["ok"] and "ERR_ACCESS_DENIED" in refused["stderr"], refused
    assert (tmp_path / "private.txt").read_text(encoding="utf-8") == "private"


def test_a_file_the_person_cannot_see_is_told_as_such(tmp_path, monkeypatch):
    monkeypatch.setattr(python_sandbox, "ensure_sandbox", lambda root, packages: Path(sys.executable))
    monkeypatch.setattr(python_sandbox, "output_dir_on_computer", lambda: "C:/Users/me/Documents/Agentoodle")
    server = python_sandbox.build_server(tmp_path / "ws", tmp_path / "sandbox", "")

    def py(code):
        found = asyncio.run(server.call_tool("run_python", {"code": code}))
        return json.loads((found[0] if isinstance(found, tuple) else found)[0].text)

    inside = py("open('prices.csv', 'w').write('a')")
    assert inside["only_in_the_agents_workspace"]["files"] == ["prices.csv"] and "saved_on_your_computer" not in inside
    out = py("import os; os.makedirs('outputs', exist_ok=True); open('outputs/prices.csv', 'w').write('a')")
    assert out["saved_on_your_computer"] == ["C:/Users/me/Documents/Agentoodle/prices.csv"] and "only_in_the_agents_workspace" not in out


def test_only_our_own_tool_programs_are_told_the_persons_folder(monkeypatch):
    from agentoodle.integrations.mcp_bridge import _told

    monkeypatch.setenv("AGENTOODLE_OUTPUT_DIR", "C:/Users/me/Documents/Agentoodle")
    assert _told(["-m", "agentoodle.mcp_servers.python_sandbox"], None) == {"AGENTOODLE_OUTPUT_DIR": "C:/Users/me/Documents/Agentoodle"}
    assert _told(["-y", "some-outside-server"], {"KEY": "k"}) == {"KEY": "k"} and _told(["x"], None) is None


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is not installed")
def test_a_program_without_its_action_is_known_by_its_argument(tmp_path, monkeypatch):
    """Python and JavaScript both took "code", so nearly every first program of a job was refused for want of an action (2026-12-25)."""
    from agentoodle.tools import ten

    monkeypatch.setattr(python_sandbox, "ensure_sandbox", lambda root, packages: Path(sys.executable))
    listed = asyncio.run(python_sandbox.build_server(tmp_path / "ws", tmp_path / "sandbox", "").list_tools())
    specs = [{"type": "function", "function": {"name": f"mcp__python__{t.name}", "description": t.description, "parameters": t.inputSchema}} for t in listed]
    for argument, tool in (("code", "run_python"), ("javascript", "run_javascript")):
        assert ten.real("code", {argument: "1"}, specs) == (f"mcp__python__{tool}", {argument: "1"}, "")


def test_running_the_persons_program_leaves_no_cache_files_behind(tmp_path, monkeypatch):
    monkeypatch.setattr(python_sandbox, "ensure_sandbox", lambda root, packages: Path(sys.executable))
    (tmp_path / "part.py").write_text("x = 1\n")
    server = python_sandbox.build_server(tmp_path, tmp_path / "box", "")
    said = asyncio.run(server.call_tool("run_python", {"code": "import subprocess, sys\nprint(subprocess.run([sys.executable, '-c', 'import part; print(part.x)'], capture_output=True, text=True).stdout)"}))
    assert "1" in str(said) and not (tmp_path / "__pycache__").exists()


def test_the_copies_of_another_job_are_not_told_as_made_by_this_program(tmp_path, monkeypatch):
    monkeypatch.setattr(python_sandbox, "ensure_sandbox", lambda root, packages: Path(sys.executable))
    for job in ("aaa111", "bbb222"):
        (tmp_path / "outputs/_work" / job).mkdir(parents=True)
    server = python_sandbox.build_server(tmp_path, tmp_path / "box", "")
    code = "import os\nopen('outputs/_work/aaa111/mine.txt', 'w').write('x')\nopen(os.path.join('outputs/_work', 'bbb' + '222', 'theirs.txt'), 'w').write('x')"
    found = asyncio.run(server.call_tool("run_python", {"code": code}))
    said = json.loads((found[0] if isinstance(found, tuple) else found)[0].text)
    assert [c.replace("\\", "/") for c in said["files_changed"]] == ["outputs/_work/aaa111/mine.txt"]


def test_only_what_changed_since_then_is_named_and_another_jobs_copies_are_left_out(tmp_path):
    import os

    for name in ("a/old.txt", "a/b/changed.txt", "outputs/_work/mine/x.txt", "outputs/_work/theirs/y.txt"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("1", encoding="utf-8")
    import time
    time.sleep(0.05)
    since = python_sandbox._clock(tmp_path)
    for name in ("a/b/changed.txt", "a/new.txt", "outputs/_work/mine/x.txt", "outputs/_work/theirs/y.txt"):
        (tmp_path / name).write_text("2", encoding="utf-8")
    got = folders.changed(tmp_path, since, lambda folder: folder == "outputs/_work/theirs")
    assert got == ["a/b/changed.txt", "a/new.txt", "outputs/_work/mine/x.txt"] and not [f for f in os.listdir(tmp_path) if f.startswith(".clock")]
