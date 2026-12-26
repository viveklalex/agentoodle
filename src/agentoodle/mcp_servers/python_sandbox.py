"""Python analysis MCP server (official MCP Python SDK, stdio transport).

Agents use it to analyse files and data with pandas/numpy. User code never runs
inside Agentoodle's own interpreter: it runs in a separate, dedicated virtual
environment (created on first start) as a subprocess with

* the working directory set to the allowed workspace folder,
* an environment scrubbed of secrets (database URLs, API keys, tokens),
* a wall-clock timeout and capped stdout/stderr.

This is process isolation, not a security boundary: code can still read files
the user account can read. Every call requires an approved permission grant in
Agentoodle before an agent can reach this server.

JavaScript (run_javascript) runs in Node.js, when it is installed, under Node's permission system: only the workspace
folder can be read or written and no other program can be started.

Run: python -m agentoodle.mcp_servers.python_sandbox --workspace ./workspace
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import venv
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

DEFAULT_PACKAGES = "pandas numpy openpyxl"
OUTPUT_LIMIT = 20_000_000          # only against a program that prints without end: the platform keeps the whole and shows what the model can read
SECRET_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "DATABASE_URL", "CREDENTIAL", "MYSQL", "POSTGRES")


def _venv_python(root: Path) -> Path:
    return root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def ensure_sandbox(root: Path, packages: str) -> Path:
    """Create the isolated interpreter once and install the analysis packages into it."""
    python = _venv_python(root)
    marker = root / ".agentoodle-packages"
    if not python.exists():
        venv.EnvBuilder(with_pip=True, clear=False, system_site_packages=False).create(root)
    wanted = " ".join(sorted(packages.split()))
    if packages.strip() and (not marker.exists() or marker.read_text(encoding="utf-8").strip() != wanted):
        subprocess.run([str(python), "-m", "pip", "install", "--disable-pip-version-check", "--quiet", *packages.split()],
                       check=True, stdout=sys.stderr, stderr=sys.stderr, timeout=900)
        marker.write_text(wanted, encoding="utf-8")
    return python


def output_dir_on_computer() -> str:
    """The folder on the person's computer that the workspace's outputs/ folder is (AGENTOODLE_OUTPUT_DIR)."""
    value = os.environ.get("AGENTOODLE_OUTPUT_DIR", "").strip()
    if value.startswith("~"):
        value = str(Path(value).expanduser())
    return value


def scrubbed_env(root: Path) -> dict[str, str]:
    keep = {}
    for name, value in os.environ.items():
        upper = name.upper()
        if any(marker in upper for marker in SECRET_MARKERS):
            continue
        keep[name] = value
    keep["VIRTUAL_ENV"] = str(root)
    keep["PYTHONIOENCODING"] = "utf-8"
    keep["PYTHONNOUSERSITE"] = "1"
    keep["MPLBACKEND"] = "Agg"
    return keep


def _clock(folder: Path) -> int:
    """The time as the disk of this folder keeps it: a shared folder has the clock of the computer it lies on."""
    with tempfile.NamedTemporaryFile(dir=folder, prefix=".clock-") as mark:
        mark.write(b".")
        mark.flush()
        return os.stat(mark.name).st_mtime_ns


def touched(root: Path, since: int, leave_out=lambda folder: False) -> list[str]:
    """The files under `root` that were made or changed since then, by their path below it. Folders are looked through side by side and each file is asked once: on a folder
    shared with Windows every question takes milliseconds, and to compare all files before and after a program took half a minute for a sum (2026-12-26)."""
    found: list[str] = []

    def look(folder: str) -> list[str]:
        inner = []
        try:
            with os.scandir(root / folder) as entries:
                for e in entries:
                    path = f"{folder}/{e.name}" if folder else e.name
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if not leave_out(path):
                                inner.append(path)
                        elif max((s := e.stat()).st_mtime_ns, s.st_ctime_ns) >= since:
                            found.append(path)
                    except OSError:                # gone meanwhile
                        continue
        except OSError:
            pass
        return inner

    with ThreadPoolExecutor(16) as pool:
        waiting = {pool.submit(look, "")}
        while waiting:
            done, waiting = wait(waiting, return_when=FIRST_COMPLETED)
            waiting |= {pool.submit(look, inner) for d in done for inner in d.result()}
    return sorted(found)


def _clip(text: str) -> str:
    return text if len(text) <= OUTPUT_LIMIT else text[:OUTPUT_LIMIT] + f"\n…[truncated {len(text) - OUTPUT_LIMIT} characters]"


def build_server(workspace: Path, sandbox_root: Path, packages: str):
    from mcp.server.fastmcp import FastMCP

    workspace = workspace.resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    python = ensure_sandbox(sandbox_root.resolve(), packages)
    env = scrubbed_env(sandbox_root.resolve())
    env["PYTHONDONTWRITEBYTECODE"] = "1"          # a test run in a copy of the person's folder left its cache files, and they were put back beside their own
    server = FastMCP("python")

    node = shutil.which("node")

    def command(script: str) -> list[str]:
        if script.endswith(".py"):
            return [str(python), "-I", script]
        inside = f"{workspace}{os.sep}*"
        return [str(node), "--permission", f"--allow-fs-read={inside}", f"--allow-fs-read={script}", f"--allow-fs-write={inside}", "--no-warnings", script]

    def run(code: str, timeout_seconds: int, suffix: str = ".py") -> dict:
        timeout_seconds = max(1, min(int(timeout_seconds or 60), 600))
        since = _clock(workspace)
        with tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False, encoding="utf-8") as handle:
            handle.write(code)
            script = str(Path(handle.name).resolve())
        started = time.perf_counter()
        try:
            proc = subprocess.run(command(script), cwd=str(workspace), env=env, capture_output=True, stdin=subprocess.DEVNULL,
                                  text=True, encoding="utf-8", errors="replace", timeout=timeout_seconds)
            exit_code, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            exit_code, stdout, stderr = -1, exc.stdout or "", f"Timed out after {timeout_seconds}s"
        finally:
            Path(script).unlink(missing_ok=True)
        took = time.perf_counter() - started
        # Several jobs work at once, each with copies in a folder of its own: what changed in one that this program does not name was another job's.
        changed = touched(workspace, since, lambda folder: bool(own := re.fullmatch(r"outputs/_work/([^/]+)", folder)) and own.group(1) not in code)
        result = {"ok": exit_code == 0, "exit_code": exit_code, "stdout": _clip(str(stdout)), "stderr": _clip(str(stderr)),
                  "files_changed": changed[:100], "seconds": round(took, 2),
                  "working_directory": str(workspace)}
        missing = re.search(r"No module named '([\w.]+)'", str(stderr))
        if missing:
            # Tell the agent how to get the module instead of letting it give up or guess.
            result["missing_module"] = missing.group(1).split(".")[0]
            result["how_to_fix"] = (f"'{result['missing_module']}' is not installed here. Call capability_search for it, then "
                                    "capability_install (the person approves the install), then run the code again; or use an "
                                    "installed package (installed_packages lists them).")
        host = output_dir_on_computer()
        saved = [c.replace("\\", "/") for c in changed if c.replace("\\", "/").startswith("outputs/")]
        if host and saved:
            # Tell the person where the files really are on their computer, not the path inside the container.
            result["saved_on_your_computer"] = [host.rstrip("/\\") + "/" + c[len("outputs/"):] for c in saved[:100]]
        inside = [c.replace("\\", "/") for c in changed if not c.replace("\\", "/").startswith("outputs/")]
        if inside:
            # "Saved" was reported for a table that lay in the agents' own folder, where the person cannot see it (2026-12-25).
            result["only_in_the_agents_workspace"] = {"files": inside, "note": "The person cannot see these. What is meant for them has to be in " + (host or "outputs/") + "."}
        return result

    @server.tool()
    def run_python(code: str, timeout_seconds: int = 60) -> str:
        """Run Python 3 code in the isolated analysis environment (pandas, numpy, openpyxl installed).
        The working directory is the Agentoodle workspace, so relative paths like 'data/sales.csv' work.
        It runs in Agentoodle's own environment and CANNOT see files on the person's computer (C:\\…, ~/…, /Users/…):
        read those with the files tool, or copy one to the outputs folder with it: code then sees it as outputs/<name>, in any format.
        Save files for the person under outputs/. print() every value you will report (e.g. print the whole grouped table, not just the top name) —
        only printed values come back. Return value is stdout, stderr and files created or changed."""
        return json.dumps(run(code, timeout_seconds), ensure_ascii=False)

    if node:
        @server.tool()
        def run_javascript(javascript: str, timeout_seconds: int = 60) -> str:
            """Run JavaScript (Node.js, ES modules, top-level await) in the workspace folder: for JavaScript the person gave or asked for,
            and for JSON or date work. No npm packages and no other programs; Python is better for tables and statistics.
            console.log() every value you will report. Save files for the person under outputs/."""
            return json.dumps(run(javascript, timeout_seconds, ".mjs"), ensure_ascii=False)

    @server.tool()
    def analyze_table(path: str, max_rows: int = 10) -> str:
        """Profile a CSV, JSON (also nested objects), Excel or Parquet file in the workspace: structure, shape, columns,
        types, missing values, numeric summary and the first rows. Workspace files only, not the person's computer."""
        code = f'''
import json, pandas as pd
from pathlib import Path
p = Path({path!r})
suffix = p.suffix.lower()
structure = None
if suffix in (".xlsx", ".xls"): df = pd.read_excel(p)
elif suffix in (".json", ".jsonl"):
    text = p.read_text(encoding="utf-8")
    data = [json.loads(l) for l in text.splitlines() if l.strip()] if suffix == ".jsonl" else json.loads(text)
    def shape(v, depth=0):
        if isinstance(v, dict): return {{k: shape(x, depth + 1) for k, x in list(v.items())[:40]}} if depth < 2 else f"object({{len(v)}} keys)"
        if isinstance(v, list): return f"list({{len(v)}})" + (" of " + json.dumps(shape(v[0], depth + 1)) if v and depth < 2 else "")
        return type(v).__name__
    structure = shape(data)
    df = pd.json_normalize(data if isinstance(data, list) else [data], max_level=1)
elif suffix == ".parquet": df = pd.read_parquet(p)
else: df = pd.read_csv(p)
out = {{"structure": structure,
  "file": str(p), "rows": int(df.shape[0]), "columns": int(df.shape[1]),
  "dtypes": {{c: str(t) for c, t in df.dtypes.items()}},
  "missing": {{c: int(v) for c, v in df.isna().sum().items() if v}},
  "numeric_summary": json.loads(df.describe().to_json()) if not df.select_dtypes("number").empty else {{}},
  "head": json.loads(df.head({int(max_rows)}).to_json(orient="records", date_format="iso")),
}}
print(json.dumps(out, default=str))
'''
        return json.dumps(run(code, 120), ensure_ascii=False)

    @server.tool()
    def installed_packages() -> str:
        """List the packages available inside the isolated analysis environment."""
        proc = subprocess.run([str(python), "-m", "pip", "list", "--format=json", "--disable-pip-version-check"],
                              capture_output=True, text=True, env=env, timeout=60, stdin=subprocess.DEVNULL)
        return proc.stdout or proc.stderr

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Agentoodle Python analysis MCP server")
    parser.add_argument("--workspace", default=os.environ.get("WORKSPACE_DIR", "./workspace"))
    parser.add_argument("--sandbox", default=os.environ.get("PYTHON_SANDBOX_DIR", "./.python-sandbox"))
    parser.add_argument("--packages", default=os.environ.get("PYTHON_SANDBOX_PACKAGES", DEFAULT_PACKAGES))
    args = parser.parse_args()
    build_server(Path(args.workspace), Path(args.sandbox), args.packages).run("stdio")


if __name__ == "__main__":
    main()
