"""Reading the person's folders without a database: walking, hashing and describing files, git state.

Pure file-system work, shared by Agentoodle (when it can see the folders) and the desktop host helper (when Agentoodle
runs in a container and cannot): the helper runs these functions on the person's computer and returns plain data,
read-only. perception.py turns the results into memory.
"""
from __future__ import annotations

import ast
import hashlib
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

def open_files() -> list[str]:
    """Names of files in the titles of open windows (Windows). Titles that name no file are left out, not reported."""
    if os.name != "nt":
        return []
    import ctypes

    user32, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def each(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            text = ctypes.create_unicode_buffer(400)
            user32.GetWindowTextW(hwnd, text, 400)
            found.extend(files_in_title(text.value))
        return True

    user32.EnumWindows(each, 0)
    return list(dict.fromkeys(found))[:20]


def files_in_title(title: str) -> list[str]:
    known = set().union(*MODALITY.values())
    parts = [p.strip(" *●•") for p in re.split(r"\s[-–—|]\s", title)]
    return [p for p in parts if 3 < len(p) < 120 and "://" not in p and Path(p).suffix.lower() in known]


SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "env", "dist", "build", ".pytest_cache",
             ".ruff_cache", ".mypy_cache", ".idea", ".vscode", ".next", "target", "coverage", ".tox", ".cache",
             ".playwright-mcp", "site-packages", ".gradle", "bin", "obj"}
MODALITY = {
    "code": {".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".kt", ".cs", ".c", ".h", ".cpp", ".hpp",
             ".rb", ".php", ".swift", ".dart", ".sh", ".ps1", ".sql", ".html", ".css", ".vue", ".svelte"},
    "doc": {".md", ".txt", ".rst", ".adoc", ".org"},
    "pdf": {".pdf"},
    "office": {".docx", ".pptx", ".odt", ".rtf"},
    "sheet": {".csv", ".tsv", ".xlsx", ".xls", ".ods"},
    "data": {".json", ".yaml", ".yml", ".toml", ".xml", ".ini", ".cfg", ".env.example", ".parquet"},
    "image": {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".heic"},
    "audio": {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac"},
    "video": {".mp4", ".mkv", ".mov", ".avi", ".webm"},
}
PROJECT_MARKERS = ("pyproject.toml", "package.json", "Cargo.toml", "go.mod", "pom.xml", "build.gradle", ".git",
                   "requirements.txt", "composer.json", "Gemfile", "*.sln")
MAX_READ = 2_000_000          # bytes read for indexing one file
SECRET_NAMES = re.compile(r"(^|[\\/])(\.env|id_rsa|id_ed25519|.*\.pem|.*\.key|credentials\.json|secrets?\.\w+)$", re.I)


def modality(path: str) -> str:
    ext = Path(path).suffix.lower()
    return next((m for m, exts in MODALITY.items() if ext in exts), "other")


# ------------------------------------------------------------------------------------------------------ indexers
def _read_text(path: str, limit: int = MAX_READ) -> str:
    with open(path, "rb") as fh:
        raw = fh.read(limit)
    if b"\x00" in raw[:8192] and raw[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        return ""                            # binary (not UTF-16 text): there is nothing to read in it
    for enc in ("utf-8", "utf-16", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return ""


_ROUTE = re.compile(r"""(?:@\s*\w+\.(get|post|put|patch|delete|route|api_route|websocket)\(\s*["']([^"']*)["']|"""
                    r"""\b(?:app|router|server|api)\.(get|post|put|patch|delete|all)\(\s*["'`]([^"'`]+)["'`])""", re.I)


def find_routes(text: str) -> list[dict[str, Any]]:
    """HTTP endpoints declared in code (decorator or router-call style, across common web frameworks)."""
    out = []
    for m in _ROUTE.finditer(text):
        method = (m.group(1) or m.group(3) or "").upper()
        path = m.group(2) if m.group(1) else m.group(4)
        if path is None or (path and not path.startswith("/")):
            continue
        out.append({"method": "ANY" if method in {"ROUTE", "API_ROUTE", "ALL"} else method, "path": path or "/",
                    "line": text.count("\n", 0, m.start()) + 1})
    return out[:200]


def index_python(text: str) -> dict[str, Any]:
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return {"symbols": [], "imports": [], "rel_imports": [], "routes": [], "problems": [f"syntax error line {exc.lineno}: {exc.msg}"]}
    symbols, imports, rel = [], [], []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbols.append({"name": node.name, "kind": "class" if isinstance(node, ast.ClassDef) else "function",
                            "line": node.lineno, "doc": (ast.get_docstring(node) or "")[:160]})
        elif isinstance(node, ast.Import):
            imports += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                rel.append({"level": node.level, "module": node.module or "", "names": [a.name for a in node.names][:20]})
            elif node.module:
                imports.append(node.module)
    return {"symbols": symbols[:300], "imports": sorted(set(imports))[:200], "rel_imports": rel[:100],
            "routes": find_routes(text), "problems": [], "doc": (ast.get_docstring(tree) or "")[:300]}


_DECL = re.compile(r"^\s*(?:export\s+)?(?:pub\s+)?(?:async\s+)?(?:public\s+|private\s+|protected\s+|static\s+)*"
                   r"(function|class|interface|struct|enum|trait|func|fn|def|type)\s+([A-Za-z_]\w*)", re.M)
_IMPORT = re.compile(r"""^\s*(?:import\s+(?:.+?\s+from\s+)?["']([^"']+)["']|(?:const|let|var)\s+\w+\s*=\s*require\(["']([^"']+)["']\)|use\s+([\w:]+)|#include\s*[<"]([^>"]+)[>"]|import\s+"([^"]+)")""", re.M)


def index_code(text: str) -> dict[str, Any]:
    symbols = [{"name": m.group(2), "kind": m.group(1), "line": text.count("\n", 0, m.start()) + 1} for m in _DECL.finditer(text)]
    imports = sorted({next(g for g in m.groups() if g) for m in _IMPORT.finditer(text)})
    return {"symbols": symbols[:300], "imports": imports[:200], "rel_imports": [], "routes": find_routes(text), "problems": []}


def index_file(path: str, mod: str) -> dict[str, Any]:
    """{summary, symbols, imports, todos, problems, needs} for one file (never raises)."""
    out: dict[str, Any] = {"summary": "", "symbols": [], "imports": [], "rel_imports": [], "routes": [], "todos": 0,
                           "problems": [], "needs": [], "lines": 0}
    try:
        if mod in {"code", "doc", "data"} or (mod == "sheet" and path.lower().endswith((".csv", ".tsv"))):
            text = _read_text(path)
            out["todos"] = len(re.findall(r"\b(TODO|FIXME|XXX|HACK)\b", text))
            out["lines"] = text.count("\n") + 1
            if Path(path).name.lower() in MANIFESTS:
                out["packages"] = parse_manifest(Path(path).name.lower(), text)
            if mod == "code":
                out.update(index_python(text) if path.endswith(".py") else index_code(text))
                first_doc = out.get("doc") or next((s.get("doc") for s in out["symbols"] if s.get("doc")), "")
                out["summary"] = f"{len(text.splitlines())} lines; {len(out['symbols'])} definitions" + (f"; {first_doc}" if first_doc else "")
            elif mod == "doc":
                heads = re.findall(r"^#{1,3}\s+(.+)$", text, re.M)[:12]
                out["summary"] = ("Sections: " + "; ".join(heads)) if heads else text.strip()[:300]
            elif mod == "sheet":
                out["summary"] = "Columns: " + (text.splitlines()[0][:400] if text else "")
            else:
                out["summary"] = text.strip()[:300]
        elif mod == "pdf":
            import fitz  # PyMuPDF

            with fitz.open(path) as doc:
                text = "\n".join(doc[i].get_text() for i in range(min(3, doc.page_count)))
                out["summary"] = f"{doc.page_count} pages. " + re.sub(r"\s+", " ", text)[:400]
        elif mod == "office" and path.lower().endswith(".docx"):
            import docx

            paras = [p.text for p in docx.Document(path).paragraphs if p.text.strip()]
            out["summary"] = " ".join(paras)[:400]
        elif mod == "sheet" and path.lower().endswith((".xlsx", ".xlsm")):
            import openpyxl

            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            parts = []
            for ws in wb.worksheets[:5]:
                header = next(ws.iter_rows(max_row=1, values_only=True), ())
                parts.append(f"{ws.title}: " + ", ".join(str(h) for h in header if h is not None)[:200])
            out["summary"] = "Sheets — " + " | ".join(parts)
        elif mod == "image":
            from PIL import Image

            with Image.open(path) as im:
                out["summary"] = f"image {im.width}x{im.height} {im.mode}"
            out["needs"].append("vision")
        elif mod in {"audio", "video"}:
            out["summary"] = f"{mod} file, {_size(path)}"
            out["needs"].append("transcript")
        else:
            out["summary"] = f"{Path(path).suffix or 'file'} {_size(path)}"
    except ImportError as exc:  # this program lacks the reader: nothing is wrong with the file
        out["needs"].append(f"reader:{exc.name}")
        out["summary"] = _without_reader(path, mod)
    except Exception as exc:  # noqa: BLE001 — one unreadable file never stops a scan, and a locked or damaged file is no fault in the work
        out["needs"].append("readable")
        out["summary"] = f"{Path(path).suffix or 'file'} that could not be opened: {str(exc)[:160]}"
    return out


def _size(path: str) -> str:
    """907 bytes are not "0 KB": that was read as an empty file (2026-12-27)."""
    n = os.path.getsize(path)
    return f"{n // 1024} KB" if n >= 1024 else f"{n} bytes"


def _without_reader(path: str, mod: str) -> str:
    """What can still be said about a file whose usual reader is not installed here."""
    if mod in {"pdf", "office"}:
        try:
            from agentoodle.mcp_servers.local_files import read_text

            return re.sub(r"\s+", " ", read_text(Path(path))[0])[:400]
        except Exception:  # noqa: BLE001
            pass
    return f"{Path(path).suffix or 'file'} {_size(path)}"


MANIFESTS = {"requirements.txt", "requirements-dev.txt", "pyproject.toml", "package.json", "cargo.toml", "go.mod",
             "composer.json", "gemfile", "pom.xml"}


def parse_manifest(name: str, text: str) -> list[dict[str, str]]:
    """Declared dependencies of a project, by ecosystem (never raises)."""
    pk: list[dict[str, str]] = []
    try:
        if name.startswith("requirements"):
            for line in text.splitlines():
                line = line.split("#", 1)[0].strip()
                m = re.match(r"^([A-Za-z0-9_.\-\[\]]+)\s*([<>=!~].*)?$", line)
                if m and not line.startswith("-"):
                    pk.append({"eco": "pypi", "name": m.group(1).split("[")[0].lower(), "version": (m.group(2) or "").strip()})
        elif name == "pyproject.toml":
            import tomllib

            data = tomllib.loads(text)
            deps = list((data.get("project") or {}).get("dependencies") or [])
            for group in ((data.get("project") or {}).get("optional-dependencies") or {}).values():
                deps += list(group)
            poetry = ((data.get("tool") or {}).get("poetry") or {}).get("dependencies") or {}
            deps += [f"{k}{'' if isinstance(v, dict) else v}" for k, v in poetry.items() if k.lower() != "python"]
            for d in deps:
                m = re.match(r"^\s*([A-Za-z0-9_.\-]+)(\[[^\]]*\])?\s*(.*)$", str(d))
                if m:
                    pk.append({"eco": "pypi", "name": m.group(1).lower(), "version": m.group(3).split(";")[0].strip()})
        elif name in {"package.json", "composer.json"}:
            import json as _json

            data = _json.loads(text)
            for key in ("dependencies", "devDependencies", "peerDependencies", "require", "require-dev"):
                for k, v in (data.get(key) or {}).items():
                    pk.append({"eco": "npm" if name == "package.json" else "composer", "name": k, "version": str(v)})
        elif name == "cargo.toml":
            import tomllib

            data = tomllib.loads(text)
            for key in ("dependencies", "dev-dependencies"):
                for k, v in (data.get(key) or {}).items():
                    pk.append({"eco": "cargo", "name": k, "version": v if isinstance(v, str) else str((v or {}).get("version", ""))})
        elif name == "go.mod":
            for m in re.finditer(r"^\s*([\w./-]+\.[\w./-]+)\s+(v[\w.+-]+)", text, re.M):
                pk.append({"eco": "go", "name": m.group(1), "version": m.group(2)})
        elif name == "gemfile":
            for m in re.finditer(r"""^\s*gem\s+["']([^"']+)["']""", text, re.M):
                pk.append({"eco": "gem", "name": m.group(1), "version": ""})
        elif name == "pom.xml":
            for m in re.finditer(r"<artifactId>([^<]+)</artifactId>\s*(?:<version>([^<]+)</version>)?", text):
                pk.append({"eco": "maven", "name": m.group(1), "version": m.group(2) or ""})
    except Exception:  # noqa: BLE001 — a malformed manifest yields what could be read
        pass
    seen, out = set(), []
    for p in pk:
        if p["name"] and (p["eco"], p["name"]) not in seen:
            seen.add((p["eco"], p["name"]))
            out.append(p)
    return out[:300]


def _hash(path: str, size: int) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        if size <= 50_000_000:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        else:                                   # very large: first and last MB plus size
            h.update(fh.read(1 << 20))
            fh.seek(-(1 << 20), os.SEEK_END)
            h.update(fh.read(1 << 20))
            h.update(str(size).encode())
    return h.hexdigest()


def _project_of(path: Path, root: Path) -> Path:
    """Nearest folder (up to the root) with a project marker; else the root."""
    for parent in [path.parent, *path.parent.parents]:
        if parent == root.parent:
            break
        try:
            names = set(os.listdir(parent))
        except OSError:
            continue
        if any(m in names for m in PROJECT_MARKERS if "*" not in m) or any(n.endswith(".sln") for n in names):
            return parent
        if parent == root:
            break
    return root


def _resolve_module(base: Path, module: str, importer: Path, relative: bool = False) -> Path | None:
    """The project file a module name refers to, if it is part of the project (else it is an external dependency)."""
    if not module or module.startswith(("http:", "https:")):
        return None
    if importer.suffix == ".py" or relative:
        rel = Path(*module.split("."))
        roots = [base] if relative else [base, base / "src", base / "lib", importer.parent]
        for r in roots:
            for cand in (r / rel.with_suffix(".py"), r / rel / "__init__.py"):
                if cand.is_file():
                    return cand
        return None
    if module.startswith("."):
        cand = (importer.parent / module)
        for ext in ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", "/index.ts", "/index.js"):
            p = Path(str(cand) + ext)
            if p.is_file():
                return p.resolve()
    return None



def readme_intro(project_dir: str) -> str:
    for name in ("README.md", "readme.md", "README.rst", "README.txt", "README"):
        p = Path(project_dir) / name
        if p.is_file():
            try:
                text = p.read_text(encoding="utf-8", errors="replace")[:6000]
            except OSError:
                return ""
            # a heading line directly above the first sentence is common ("# Name\nWhat it is"): drop headings,
            # badges and html per line, then take the first real paragraph
            paras = []
            for block in text.split("\n\n"):
                lines = [ln for ln in block.splitlines() if ln.strip() and not ln.strip().startswith(("#", "!", "[", "<", "```", "==", "--"))]
                if lines:
                    paras.append(" ".join(ln.strip() for ln in lines))
            title = next((ln.lstrip("# ").strip() for ln in text.splitlines() if ln.startswith("# ")), "")
            return (title + ": " if title else "") + (paras[0] if paras else "")[:600]
    return ""




# ---------------------------------------------------------------------------------------------------- scan plans
def describe(root: str, path: str, size: int, digest: str) -> dict[str, Any]:
    """Everything memory needs about one changed file, as plain strings (no paths to resolve on the other side)."""
    rootp, p = Path(root), Path(path)
    mod = modality(path)
    info = index_file(path, mod)
    proj = _project_of(p, rootp)
    rel_parts = p.parent.relative_to(proj).parts if p.is_relative_to(proj) else ()
    chain, cur = [], proj
    for part in rel_parts:
        cur = cur / part
        chain.append([str(cur), part])
    deps: list[dict[str, str]] = []
    for imp in info["imports"][:100]:
        local = _resolve_module(proj, imp, p)
        deps.append({"kind": "file", "key": str(local), "name": local.name} if local else
                    {"kind": "module", "key": imp.split(".")[0] if p.suffix == ".py" else imp, "name": imp})
    for ri in info.get("rel_imports") or []:
        base = p.parent
        for _ in range(ri["level"] - 1):
            base = base.parent
        for t in ([ri["module"]] if ri["module"] else ri["names"]):
            local = _resolve_module(base, t, p, relative=True)
            if local:
                deps.append({"kind": "file", "key": str(local), "name": local.name})
    rec = {"path": path, "name": p.name, "suffix": p.suffix, "mod": mod, "size": size, "digest": digest, "info": info,
           "project": str(proj), "project_name": proj.name, "rel": str(p.relative_to(proj)) if p.is_relative_to(proj) else path,
           "chain": chain, "parent": str(p.parent), "deps": deps}
    if p.parent == proj and p.name.lower().startswith("readme"):
        rec["readme_intro"] = readme_intro(str(proj))
    return rec


def left_out(repo: str) -> set[str]:
    """What the owner of a repository told git to leave alone: things made by programs, not work of the person. Of 3,793 "new files" noticed in one day 3,551 lay in the
    platform's own store (2026-12-26). Empty when there is no repository or no git."""
    try:
        said = subprocess.run(["git", "-C", repo, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError):
        return set()
    return {os.path.normcase(os.path.join(repo, p.rstrip("/"))) for p in said.stdout.split("\0") if p and p != "./"} if said.returncode == 0 else set()


def plan(root: str, known: dict[str, list[Any]], max_index: int = 300, budget_seconds: float = 20.0) -> dict[str, Any]:
    """One incremental pass over a folder. `known` maps path -> [size, mtime, hash, deleted] from the last pass.
    Returns changed files (described), files whose time changed but content did not, and deleted files."""
    started = time.monotonic()
    rootp = Path(root)
    seen: set[str] = set()
    out: dict[str, Any] = {"changes": [], "touched": [], "deleted": [], "left": [], "seen": 0, "skipped": 0, "more": 0}
    ignored = left_out(str(rootp))
    for dirpath, dirnames, filenames in os.walk(rootp):
        if ".git" in (*dirnames, *filenames) and dirpath != str(rootp):
            ignored |= left_out(dirpath)
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not (d.startswith(".") and d not in {".github"}) and os.path.normcase(os.path.join(dirpath, d)) not in ignored]
        for fn in filenames:
            path = str(Path(dirpath) / fn)
            if os.path.normcase(path) in ignored:
                continue
            seen.add(path)
            out["seen"] += 1
            if SECRET_NAMES.search(path):
                out["skipped"] += 1
                continue
            try:
                st = os.stat(path)
            except OSError:
                continue
            k = known.get(path)
            if k is not None and not k[3] and k[0] == st.st_size and abs(float(k[1]) - st.st_mtime) < 1e-3:
                continue
            if len(out["changes"]) >= max_index or time.monotonic() - started > budget_seconds:
                out["more"] = 1
                continue
            try:
                digest = _hash(path, st.st_size)
            except OSError:
                continue
            if k is not None and k[2] == digest and not k[3]:
                out["touched"].append({"path": path, "size": st.st_size, "mtime": st.st_mtime})
                continue
            rec = describe(root, path, st.st_size, digest)
            rec["mtime"] = st.st_mtime
            rec["created"] = k is None or bool(k[3])
            out["changes"].append(rec)
    if not out["more"]:
        for path, k in known.items():
            if path not in seen and not k[3]:
                p = Path(path)
                if p.exists():                       # still there, only not looked at any more
                    out["left"].append(path)
                    continue
                out["deleted"].append({"path": path, "name": p.name, "parent": str(p.parent),
                                       "project": str(_project_of(p, rootp))})
    return out


def git_info(root: str, limit: int = 20) -> list[dict[str, Any]]:
    """Recent commits and uncommitted work of every git repository at or directly under the root."""
    r = Path(root)
    try:
        repos = [r] if (r / ".git").exists() else [p for p in r.iterdir() if (p / ".git").exists()][:20]
    except OSError:
        return []
    out = []
    for repo in repos:
        try:
            log = subprocess.run(["git", "-C", str(repo), "log", f"-n{limit}", "--pretty=%H%x1f%an%x1f%at%x1f%s"],
                                 capture_output=True, text=True, timeout=20).stdout
            status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True, timeout=20).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        out.append({"repo": str(repo), "name": repo.name, "log": log, "dirty": len([x for x in status.splitlines() if x.strip()])})
    return out


def is_app_data(path: str) -> bool:
    """Application data, caches and temporary folders (any OS spelling), as opposed to the person's own work."""
    parts = [x.lower() for x in re.split(r"[\\/]+", str(path)) if x]
    return bool(set(parts) & {"appdata", "temp", "tmp", "$recycle.bin", "library", "caches"}) or \
        any(x.startswith(".") for x in parts[1:])


def usable_dirs(paths: list[str]) -> list[str]:
    """Of these paths, the existing folders inside the home folder (never the home folder itself)."""
    home = Path.home().resolve()
    out = []
    for raw in paths:
        p = Path(raw)
        if is_app_data(raw):
            continue                    # application data and temporary folders are not the person's projects
        try:
            ok = p.is_dir() and p.resolve() != home and home in p.resolve().parents and len(p.parts) > 2
        except OSError:
            ok = False
        if ok:
            out.append(str(p))
    return out
