"""Every module must at least compile: a module the tests never import (e.g. the Overseer's entry point) once
crashed its container on start with a SyntaxError."""
import pathlib
import py_compile


def test_every_module_compiles():
    root = pathlib.Path(__file__).resolve().parents[1] / "src" / "agentoodle"
    bad = []
    for p in root.rglob("*.py"):
        try:
            py_compile.compile(str(p), doraise=True, cfile=None)
        except py_compile.PyCompileError as exc:
            bad.append(f"{p.relative_to(root)}: {exc.msg.splitlines()[-1]}")
    assert not bad, bad
