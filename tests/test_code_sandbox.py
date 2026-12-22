"""JavaScript in the code sandbox: it calculates and saves in the workspace, and can reach nothing else."""
import asyncio
import json
import shutil
import sys
from pathlib import Path

import pytest

from agentoodle.mcp_servers import python_sandbox


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is not installed")
def test_javascript_works_in_the_workspace_and_only_there(tmp_path, monkeypatch):
    monkeypatch.setattr(python_sandbox, "ensure_sandbox", lambda root, packages: Path(sys.executable))
    monkeypatch.setenv("SOME_API_KEY", "hidden")
    (tmp_path / "private.txt").write_text("private", encoding="utf-8")
    server = python_sandbox.build_server(tmp_path / "ws", tmp_path / "sandbox", "")

    def js(code):
        found = asyncio.run(server.call_tool("run_javascript", {"code": code}))
        return json.loads((found[0] if isinstance(found, tuple) else found)[0].text)

    done = js("import fs from 'node:fs'; fs.writeFileSync('sum.txt', String([1,2,3].reduce((a,b)=>a+b))); console.log(fs.readFileSync('sum.txt','utf8'), process.env.SOME_API_KEY)")
    assert done["ok"] and done["stdout"].split() == ["6", "undefined"] and done["files_changed"] == ["sum.txt"], done
    outside = json.dumps(str(tmp_path / "private.txt"))
    for bad in (f"import fs from 'node:fs'; console.log(fs.readFileSync({outside},'utf8'))", f"import fs from 'node:fs'; fs.writeFileSync({outside},'x')",
                "import {execSync} from 'node:child_process'; console.log(execSync('whoami').toString())"):
        refused = js(bad)
        assert not refused["ok"] and "ERR_ACCESS_DENIED" in refused["stderr"], refused
    assert (tmp_path / "private.txt").read_text(encoding="utf-8") == "private"
