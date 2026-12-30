"""Computer Files MCP server: agents read, write, move, delete and open files on the user's computer.

Scope comes from a small JSON file that Agentoodle writes when you change it under MCP & tools → Built-in tools →
Computer files, re-read on every call so a change applies at once:

* ``"mode": "computer"`` (default): every drive (Windows) or ``/`` (macOS/Linux).
* ``"mode": "folders"``: only the listed folders, each read-only unless its "write" switch is on.
* ``"write": false`` makes the whole computer read-only.

Switching the server off in MCP & tools removes it entirely. Writing, moving, deleting and opening files are high-risk
tools, so with risk-based approval each one waits for the person. Paths may be absolute (Windows or POSIX, "~" allowed)
or relative to the user's home folder; anything outside the scope (also via ``..`` or a symlink) is refused clearly.

Run: ``python -m agentoodle.mcp_servers.local_files --config data/allowed_folders.json``
Needs only ``mcp`` (no database): the desktop host helper runs it on the host for Docker installs.
"""
from __future__ import annotations

import argparse
import asyncio
import fnmatch
import html
import json
import os
import mimetypes
import re
import stat
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agentoodle import speed

PART = 1_000_000              # characters of a file at once, when nobody asks for less
TEXT_SUFFIXES = {".txt", ".md", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml", ".xml", ".log", ".ini", ".cfg", ".toml",
                 ".py", ".js", ".ts", ".java", ".sql", ".sh", ".ps1", ".bat", ".css", ".tex", ".rtf", ".eml", ".env.example"}
SKIP = {"node_modules", "__pycache__", "venv", ".venv", "dist", "build", "$RECYCLE.BIN"}      # generated: never what was meant
CONFIG = Path(os.environ.get("AGENTOODLE_ALLOWED_FOLDERS", "data/allowed_folders.json"))


class Denied(Exception):
    """A path outside the allowed folders, or a write to a read-only folder."""


# ----------------------------------------------------------------------------- allowed folders
def load_config(config: Path | None = None) -> dict[str, Any]:
    try:
        return json.loads((config or CONFIG).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"mode": "computer", "write": True}


def computer_roots() -> list[str]:
    if os.name == "nt":
        import string

        return [f"{d}:\\" for d in string.ascii_uppercase if os.path.isdir(f"{d}:\\")]
    return ["/"]


def load_folders(config: Path | None = None) -> list[dict[str, Any]]:
    data = load_config(config)
    if data.get("mode", "computer") == "computer":
        return [{"path": root, "write": bool(data.get("write", True))} for root in computer_roots()]
    out = []
    for item in data.get("folders", []):
        if item.get("enabled", True) and item.get("path"):
            out.append({"path": str(item["path"]), "write": bool(item.get("write", False))})
    return out


def clean(raw: str) -> str:
    """Undo what models do to paths: quotes, doubled backslashes from JSON escaping, file:// prefixes."""
    text = str(raw or "").strip().strip("\"'`").strip()
    text = re.sub(r"^file:/+", "", text)
    if os.name == "nt" or re.match(r"^[A-Za-z]:[\\/]", text):
        text = re.sub(r"\\{2,}", r"\\", text)
    return os.path.expandvars(os.path.expanduser(text))


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def _inside(child: Path, root: Path) -> bool:
    c, r = os.path.normcase(str(child)), os.path.normcase(str(root))
    return c == r or c.startswith(r.rstrip("\\/") + os.sep)


def resolve(raw: str, *, write: bool = False, config: Path | None = None) -> Path:
    folders = load_folders(config)
    if not folders:
        raise Denied("No folders are shared with agents. Ask the user to add one under MCP & tools → Built-in tools → "
                     "Computer files.")
    text = clean(raw)
    out_dir_raw = (os.getenv("AGENTOODLE_OUTPUT_DIR") or "").strip()
    if out_dir_raw:
        out_dir = Path(out_dir_raw)
        norm_text = text.replace("\\", "/")
        norm_out = str(out_dir).replace("\\", "/").rstrip("/")
        # Map Docker container mount path -> real host output folder.
        if norm_text.lower().startswith("/app/workspace/outputs/"):
            text = str(out_dir / norm_text[len("/app/workspace/outputs/"):])
        # Handle mistaken double "outputs/" inside AGENTOODLE_OUTPUT_DIR when the file exists directly at its root.
        elif norm_text.lower().startswith(norm_out.lower() + "/outputs/"):
            rel_after = norm_text[len(norm_out) + len("/outputs/"):]
            if not Path(text).exists() and (out_dir / rel_after).exists():
                text = str(out_dir / rel_after)
    roots = [(_real(Path(f["path"])), f["write"]) for f in folders]
    home = Path.home()
    candidates = [Path(text)] if Path(text).is_absolute() else [home / text, *[root / text for root, _ in roots]]
    if not Path(text).is_absolute() and text in {"", "."}:
        candidates = [home] + [roots[0][0]]
    for candidate in candidates:
        real = _real(candidate)
        for root, writable in roots:
            if _inside(real, root):
                if write and not writable:
                    raise Denied(f"'{root}' is read-only for agents. Ask the user to switch on Write in MCP & tools → Computer files.")
                return real
    allowed = "; ".join(str(r) for r, _ in roots)
    raise Denied(f"'{text}' is outside the folders agents may use ({allowed}). Ask the user to add it, or a parent "
                 "folder, under MCP & tools → Built-in tools → Computer files.")


# ----------------------------------------------------------------------------- reading
def _entry(path: Path, root: Path | None = None) -> dict[str, Any]:
    try:
        st = path.stat()
        size, modified = st.st_size, datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(timespec="seconds")
    except OSError:
        size, modified = None, None
    return {"name": str(path.relative_to(root)) if root else path.name, "type": "folder" if path.is_dir() else "file",
            "size": None if path.is_dir() else size, "modified": modified}


def _docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<w:tab/>", "\t", xml)
    return html.unescape(re.sub(r"<[^>]+>", "", xml)).strip()


def _pdf_text(path: Path) -> str | None:
    from agentoodle.files.pdf import read

    try:
        return read(str(path))[0].strip()
    except ImportError:         # pypdf is optional
        return None


MOST_UNPACKED = 60_000_000     # characters taken out of one packed file, so that a small file cannot unpack without end


def _packed_text(path: Path) -> tuple[str | None, str]:
    """Most document formats are a packed folder of XML or HTML (slides, sheets, books, open documents): whatever text is in there, part by part,
    without knowing the format. A plain archive gives the list of what is in it."""
    with zipfile.ZipFile(path) as z:
        inside = [i for i in z.infolist() if not i.is_dir()]
        parts, left = [], MOST_UNPACKED
        number = lambda i: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", i.filename)]  # noqa: E731 — slide 2 before slide 10
        for item in sorted(inside, key=number):
            if not item.filename.lower().endswith((".xml", ".xhtml", ".html", ".htm")) or item.flag_bits & 1:
                continue
            with z.open(item) as f:
                raw = f.read(left + 1)
            left -= len(raw)
            if left < 0:
                break
            # One paragraph, row or cell per line, whatever the format calls it.
            text = re.sub(r"</(?:[\w-]+:)?(?:p|h|h\d|si|row|div|li|tr|table-row)>", "\n", raw.decode("utf-8", "replace"))
            text = html.unescape(re.sub(r"[ \t]+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "", text))))
            text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
            if re.search(r"[^\W\d_]{2}", text):
                parts.append(f"[{item.filename}]\n{text}")
        listing = "\n".join(f"{i.filename} ({i.file_size:,} bytes)" for i in inside[:2000])
    if parts and any(i.filename.lower() in {"[content_types].xml", "mimetype"} for i in inside):
        return "\n\n".join(parts), f"{path.suffix.lower().lstrip('.') or 'packed'} document, text of its parts"
    return f"An archive with {len(inside):,} files:\n{listing}", "archive, list of its files"


def read_text(path: Path) -> tuple[str | None, str]:
    """(text, how) — text is None for files that have no readable text."""
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xlsm"}:
        try:
            from agentoodle.files.preview import format_spreadsheet_markdown, read_spreadsheet

            return format_spreadsheet_markdown(read_spreadsheet(path)), "spreadsheet"
        except Exception:
            pass
    if suffix == ".pptx":
        try:
            from agentoodle.files.preview import read_pptx_markdown

            return read_pptx_markdown(path), "pptx"
        except Exception:
            pass
    if suffix == ".docx":
        try:
            from agentoodle.files.preview import read_docx_markdown

            md = read_docx_markdown(path)
            if md:
                return md, "docx"
        except Exception:
            pass
        return _docx_text(path), "docx"
    if suffix == ".pdf":
        text = _pdf_text(path)
        return (text, "pdf") if text is not None else (None, "pdf (text extraction not installed here)")
    if suffix not in TEXT_SUFFIXES and zipfile.is_zipfile(path):
        return _packed_text(path)
    raw = path.read_bytes()   # the whole file: callers page through it with offset, nothing is dropped
    if suffix in TEXT_SUFFIXES or b"\x00" not in raw[:4096]:
        return raw.decode("utf-8", errors="replace"), "text"
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):                # text as Windows programs often save it
        return raw.decode("utf-16", errors="replace"), "text"
    return None, f"binary ({mimetypes.guess_type(path.name)[0] or 'unknown format'}, starts with {raw[:16]!r})"


# ----------------------------------------------------------------------------- tools
def tool_list_allowed_folders(config: Path | None = None) -> dict[str, Any]:
    folders = load_folders(config)
    data = load_config(config)
    return {"ok": True, "mode": data.get("mode", "computer"), "home": str(Path.home()),
            "folders": [{**f, "exists": Path(f["path"]).is_dir()} for f in folders],
            "note": "Only these folders (and what is inside them) can be read." if folders else
                    "No folders are shared yet. The user adds them under MCP & tools → Built-in tools."}


def not_there(path: Path, what: str, config: Path | None = None) -> dict[str, Any]:
    """A wrong path answered with where the thing is, so the next step is the right one and nobody reports it as missing."""
    out: dict[str, Any] = {"ok": False, "error": f"No such {what}: {path}"}
    near = next((p for p in path.parents if p.is_dir()), None)
    try:
        if near is None or near == Path(near.anchor) or resolve(str(near), config=config) != near.resolve():
            return out
    except (Denied, OSError):
        return out                                          # outside what may be read: say nothing about it
    names, found = [], []
    try:
        names = sorted(e.name + ("/" if e.is_dir() else "") for e in os.scandir(near))[:60]
        until, wanted = time.monotonic() + 0.5, path.name.lower()
        for root, dirs, files in os.walk(near):
            if time.monotonic() > until or len(found) >= 5:
                break
            found += [str(Path(root) / n) for n in [*dirs, *files] if n.lower() == wanted]
            dirs[:] = [] if len(Path(root).relative_to(near).parts) >= 3 else [d for d in dirs if d not in SKIP and not d.startswith(".")]
    except OSError:
        pass
    if found:
        out["error"] += ". It is here: " + "; ".join(found[:5])
        out["found_at"] = found[:5]
    elif names:
        out["error"] += f". {near} exists and holds: " + ", ".join(names)
    return out


def tool_list_directory(path: str = "", depth: int = 1, include_hidden: bool = False, config: Path | None = None) -> dict[str, Any]:
    folder = resolve(path or ".", config=config)
    if not folder.exists():
        return not_there(folder, "folder", config)
    if not folder.is_dir():
        return {"ok": True, "path": str(folder), "is_file": True, "entries": [_entry(folder, folder.parent)], "note": "This is a file, not a folder; read it with action read."}
    depth = max(1, min(int(depth or 1), 4))
    entries: list[dict[str, Any]] = []
    for current, dirs, files in os.walk(folder):
        here = Path(current)
        level = len(here.relative_to(folder).parts)
        if not include_hidden:
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            files = [f for f in files if not f.startswith(".")]
        for name in sorted(dirs) + sorted(files):
            entries.append(_entry(here / name, folder))
            if len(entries) >= 1000:
                break
        if level + 1 >= depth:
            dirs[:] = []
        if len(entries) >= 1000:
            break
    # True totals of what is directly inside the folder (cheap, never truncated) so counts never come from a partial list.
    folders = files_here = 0
    with os.scandir(folder) as it:
        for item in it:
            if not include_hidden and item.name.startswith("."):
                continue
            try:
                if item.is_dir():
                    folders += 1
                else:
                    files_here += 1
            except OSError:
                continue
    truncated = len(entries) >= 1000
    return {"ok": True, "path": str(folder), "folders_directly_inside": folders, "files_directly_inside": files_here,
            "entries_listed": len(entries), "entries": entries, "truncated": truncated,
            **({"note": "The entry list stops at 1000 (subfolders included when depth > 1); use folders_directly_inside "
                        "and files_directly_inside for counts, or list a subfolder / search with a pattern."} if truncated else {})}


HUGE = 30_000_000                                              # above this a text file is never loaded whole


def _huge(file: Path, limit: int, start: int, contains: str) -> dict[str, Any]:
    """A part of a text file of any size, read from the disk where it is. Offsets are bytes here."""
    size = file.stat().st_size
    with file.open("rb") as f:
        if contains:
            found, needle, at, used = [], contains.lower().encode("utf-8"), start, 0
            f.seek(start)
            for line in f:
                if needle in line.lower():
                    text = line.decode("utf-8", errors="replace").rstrip()[:600]
                    found.append({"offset": at, "text": text})
                    used += len(text)
                    if len(found) >= 40 or used > limit:
                        return {"passages": found, "next_offset": at + len(line), "total_bytes": size}
                at += len(line)
            return {"passages": found, "total_bytes": size}
        f.seek(min(start, size))
        raw = f.read(limit)
        if start + len(raw) < size and b"\n" in raw[len(raw) // 2:]:      # end at a line, never in the middle of a word
            raw = raw[:raw.rindex(b"\n") + 1]
    end = start + len(raw)
    return {"text": raw.decode("utf-8", errors="replace"), "offset": start, "total_bytes": size, "truncated": end < size, **({"next_offset": end} if end < size else {})}


def passages(text: str, contains: str, limit: int, start: int = 0) -> tuple[list[dict[str, Any]], int | None]:
    """The places where a text speaks of something, each with the lines around it."""
    low, needle, out, at, used = text.lower(), contains.lower(), [], start, 0
    while (at := low.find(needle, at)) >= 0:
        a, b = text.rfind("\n", 0, max(0, at - 200)) + 1, text.find("\n", at + len(needle) + 200)
        b = min(len(text) if b < 0 else b, at + 900)
        a = max(a, at - 600)
        out.append({"offset": a, "text": text[a:b].strip()})
        used += b - a
        at = max(b, at + len(needle))
        if len(out) >= 40 or used > limit:
            return out, at if low.find(needle, at) >= 0 else None
    return out, None


def tool_read_file(path: str, max_chars: int = 0, config: Path | None = None, offset: int = 0, contains: str = "") -> dict[str, Any]:
    file = resolve(path, config=config)
    if file.is_dir():                                       # what is in a folder is what reading it can mean
        return tool_list_directory(path, config=config)
    return read_part(file, max_chars, offset, contains) if file.exists() else not_there(file, "file", config)


OPEN_WITH_CODE = ("There is no plain text to take out of this format here, but it can be opened. A picture: use the view action. Anything else: write a program for "
                  "it, and name the file under `files` of the tool code: the program then opens it by its own path. "
                  "Or use a program on the computer through the terminal. Say what you found out about the format when nothing opens it.")


def read_part(file: Path, max_chars: int | None = None, offset: int = 0, contains: str = "") -> dict[str, Any]:
    """One part of a file of any size, or only the passages about something."""
    if not file.exists():
        return {"ok": False, "error": f"No such file: {file}"}
    if file.is_dir():
        return {"ok": False, "error": f"{file} is a folder; use the action list."}
    limit, start, contains = max(500, int(max_chars or PART)), max(0, int(offset or 0)), str(contains or "").strip()
    info = _entry(file)
    try:
        if (info["size"] or 0) > HUGE and file.suffix.lower() not in {".docx", ".pdf"}:
            with file.open("rb") as f:
                if b"\x00" not in f.read(4096):
                    part = _huge(file, limit, start, contains)
                    more = f"continue with offset={part['next_offset']}, or " if part.get("next_offset") else ""
                    return {"ok": True, "path": str(file), "kind": "text", "size": info["size"], "modified": info["modified"], **part,
                            "note": f"A very large file, read in parts: {more}give contains=... to get only the lines about something. A table is better asked with SQL."}
        text, how = read_text(file)
    except Exception as exc:  # noqa: BLE001 - every format has errors of its own for a damaged file
        return {"ok": False, "error": f"Could not read {file} (it may be damaged or incomplete): {exc}"}
    if text is None:
        return {"ok": True, "path": str(file), "kind": how, "size": info["size"], "text": None,
                "note": OPEN_WITH_CODE}
    if contains:
        found, more = passages(text, contains, limit, start)
        return {"ok": True, "path": str(file), "kind": how, "size": info["size"], "total_chars": len(text), "passages": found, **({"next_offset": more} if more else {}),
                **({} if found else {"note": f"“{contains}” is not in this file. Read it from the start, or look for another word."})}
    page = text[start:start + limit]
    end = start + len(page)
    out = {"ok": True, "path": str(file), "kind": how, "size": info["size"], "modified": info["modified"],
           "text": page, "offset": start, "total_chars": len(text), "truncated": end < len(text)}
    if end < len(text):
        out["next_offset"] = end
        out["note"] = (f"Showing characters {start:,}-{end:,} of {len(text):,}. Read the rest with action=read, "
                       f"offset={end} (repeat until there is no next_offset), or only the passages about something with contains=...")
    return out


LOOK = 15.0                   # seconds until a search says what it has so far; it goes on where it was when asked again
_searches: dict[tuple, dict[str, Any]] = {}


def _elsewhere(item: os.DirEntry) -> bool:
    """A folder that only leads to another place: followed, a search could go round in a circle."""
    return item.is_symlink() or getattr(item.stat(follow_symlinks=False), "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)


def _walk(folder: Path):
    """Every file under the folder, the nearest first: a person's own folders before the system's and before generated ones, which come last but do come."""
    from collections import deque

    system = {os.path.normcase(v) for k in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "APPDATA", "LOCALAPPDATA") if (v := os.environ.get(k))}
    home = str(Path.home())
    inside = os.path.normcase(home).startswith(os.path.normcase(str(folder)).rstrip("\\/") + os.sep)
    soon, late, seen = deque([home, str(folder)] if inside else [str(folder)]), deque(), set()
    while soon or late:
        here = (soon or late).popleft()
        if (key := os.path.normcase(here)) in seen:
            continue
        seen.add(key)
        yield None, here
        try:
            for item in os.scandir(here):
                try:
                    if not item.is_dir():
                        yield item.path, here
                    elif not item.name.startswith(".") and not _elsewhere(item):
                        (late if item.name in SKIP or os.path.normcase(item.path) in system else soon).append(item.path)
                except OSError:
                    continue
        except OSError:
            continue


WATCHED = Path.home() / ".agentoodle-desktop-host" / "watched"          # what was there in the files and folders somebody watches


def _worth_watching(top: Path):
    """Does a path count, when this folder is watched? The same that a search of it would see first: nothing hidden, nothing generated."""
    depth = len(top.parts)
    return lambda path: not any(part.startswith(".") or part in SKIP for part in Path(path).parts[depth:-1])


NAMES = None                  # the names of all files in the home folder, once the server runs (names.py)


def tool_search_files(path: str = "", pattern: str = "*", contains: str = "", max_results: int = 100,
                      config: Path | None = None, offset: int = 0) -> dict[str, Any]:
    """A drive has millions of files: the search tells what it has after some seconds and goes on from there when it is asked again with next_offset.
    (Before, it went through all of C: in alphabetical order, for minutes, and held up every other call; 2026-12-25.)"""
    folder = resolve(path or ".", config=config)
    if not folder.is_dir():
        return not_there(folder, "folder", config)
    needle, wanted, begin = contains.lower().strip(), (pattern or "*").lower(), int(offset or 0) == 0
    offset = max(0, int(offset or 0))                    # -1: go on, nothing was found so far. With 0 for that, a search without a match yet began anew every time and never ended (2026-12-26)
    key = (str(folder), wanted, needle)
    if begin or key not in _searches:
        _searches.pop(key, None)
        while len(_searches) >= 20:
            _searches.pop(next(iter(_searches)))
        _searches[key] = {"files": NAMES.find(str(folder), wanted) if NAMES and NAMES.has(str(folder)) else _walk(folder), "hits": [], "unread": [], "folders": 0, "done": False}
    look = _searches[key]
    upto, until = offset + max(1, int(max_results or 100)), time.monotonic() + LOOK
    while not look["done"] and len(look["hits"]) <= upto and time.monotonic() < until:
        file, here = next(look["files"], ("", ""))
        if file is None:
            look["folders"] += here if isinstance(here, int) else 1
        elif not file:
            look["done"] = True
        elif fnmatch.fnmatch(os.path.basename(file).lower(), wanted):
            if needle:
                try:
                    text, _ = read_text(Path(file))
                except Exception:  # noqa: BLE001 - one damaged PDF had ended the search of a whole folder (2026-12-26)
                    look["unread"].append(str(file))
                    continue
                if not text or needle not in text.lower():
                    continue
            look["hits"].append(_entry(Path(file), folder))
    page = look["hits"][offset:upto]
    out = {"ok": True, "path": str(folder), "matches": page, "folders_searched": look["folders"], "finished": look["done"] and len(look["hits"]) <= upto,
           **({"could_not_be_read": look["unread"]} if look["unread"] else {})}
    if not out["finished"]:
        out["next_offset"] = offset + len(page) or -1
        out["note"] = ("There are more matches" if len(look["hits"]) > upto else "Not everything has been searched yet") + (
            f": the same search with offset={out['next_offset']} goes on from here. A folder nearer to the file is faster.")
    return out


def tool_write_text_file(path: str, content: str, overwrite: bool = False, config: Path | None = None) -> dict[str, Any]:
    file = resolve(path, write=True, config=config)
    if file.exists() and not overwrite:
        return {"ok": False, "error": f"{file} already exists; pass overwrite=true to replace it."}
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content, encoding="utf-8")
    return {"ok": True, "path": str(file), "bytes": len(content.encode("utf-8"))}


def tool_create_directory(path: str, config: Path | None = None) -> dict[str, Any]:
    folder = resolve(path, write=True, config=config)
    folder.mkdir(parents=True, exist_ok=True)
    return {"ok": True, "path": str(folder)}


def tool_move_path(source: str, destination: str, config: Path | None = None) -> dict[str, Any]:
    import shutil

    src, dst = resolve(source, write=True, config=config), resolve(destination, write=True, config=config)
    if not src.exists():
        return {"ok": False, "error": f"No such file or folder: {src}"}
    if dst.exists() and dst.is_dir():
        dst = dst / src.name
    if dst.exists():
        return {"ok": False, "error": f"{dst} already exists."}
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return {"ok": True, "from": str(src), "to": str(dst)}


def tool_delete_path(path: str, recursive: bool = False, config: Path | None = None) -> dict[str, Any]:
    import shutil

    target = resolve(path, write=True, config=config)
    if not target.exists():
        return {"ok": False, "error": f"No such file or folder: {target}"}
    if any(target == Path(r) for r in computer_roots()) or target == Path.home():
        return {"ok": False, "error": f"Refusing to delete {target}: a drive root or the home folder."}
    if target.is_dir():
        if not recursive and any(target.iterdir()):
            return {"ok": False, "error": f"{target} is a folder that is not empty; pass recursive=true to delete it."}
        shutil.rmtree(target)
    else:
        target.unlink()
    return {"ok": True, "deleted": str(target)}


def tool_open_path(path: str, config: Path | None = None) -> dict[str, Any]:
    """Open a file or folder in its default app on the user's desktop."""
    import subprocess
    import sys

    target = resolve(path, config=config)
    if not target.exists():
        return {"ok": False, "error": f"No such file or folder: {target}"}
    if os.name == "nt":
        os.startfile(str(target))  # noqa: S606 — the user's own desktop, behind approval
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(target)])
    return {"ok": True, "opened": str(target)}


def tool_copy_path(source: str, destination: str, config: Path | None = None) -> dict[str, Any]:
    import shutil

    src, dst = resolve(source, config=config), resolve(destination, write=True, config=config)
    if not src.exists():
        return {"ok": False, "error": f"No such file or folder: {src}"}
    if dst.exists() and dst.is_dir():
        dst = dst / src.name
    if dst.exists():
        return {"ok": False, "error": f"{dst} already exists."}
    if src.is_dir():
        shutil.copytree(src, dst)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return {"ok": True, "from": str(src), "to": str(dst)}


def tool_append_text(path: str, content: str, config: Path | None = None) -> dict[str, Any]:
    target = resolve(path, write=True, config=config)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(content)
    return {"ok": True, "path": str(target), "appended_chars": len(content)}


# One tool, many actions: agents get a single "files" tool, and approval is decided per action (reading never asks;
# changing or opening files asks under the risk policy). See hitl.controller.ACTION_RISK.
READ_ACTIONS = ("info", "list", "read", "search", "view")
IMAGE_TYPES = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp", ".gif": "gif", ".bmp": "bmp"}


def tool_view_image(path: str, config: Path | None = None) -> dict[str, Any]:
    """Load an image for the vision model (scaled to at most 1600 px so it stays small)."""
    file = resolve(path, config=config)
    if not file.is_file():
        return {"ok": False, "error": f"No such file: {file}"}
    if file.suffix.lower() not in IMAGE_TYPES:
        return {"ok": False, "error": f"{file.name} is not an image ({', '.join(IMAGE_TYPES)}); use read for documents."}
    data, fmt = file.read_bytes(), IMAGE_TYPES[file.suffix.lower()]
    size = None
    try:
        import io

        from PIL import Image

        with Image.open(io.BytesIO(data)) as img:
            size = img.size
            if max(img.size) > 1600 or fmt not in {"png", "jpeg"}:
                img.thumbnail((1600, 1600))
                out = io.BytesIO()
                img.convert("RGB").save(out, "PNG")
                data, fmt = out.getvalue(), "png"
    except Exception:  # noqa: BLE001 — without Pillow the original bytes are sent
        if len(data) > 8_000_000:
            return {"ok": False, "error": "Image is larger than 8 MB; install Pillow to scale it down."}
    return {"ok": True, "path": str(file), "format": fmt, "size": list(size) if size else None, "_image": data}
CHANGE_ACTIONS = ("write", "append", "mkdir", "copy", "move", "delete", "open")
ACTIONS = READ_ACTIONS + CHANGE_ACTIONS


def each(args: dict[str, Any] | None) -> list[dict[str, Any]]:
    """A call for many files as the single calls it stands for. The tool and everything that watches it (folder rules, what stays with the owner, undo,
    deliveries) read a list through this one function, so a list is no way round any of them."""
    args = dict(args or {})
    pairs = args.pop("pairs", None)
    if isinstance(pairs, str):
        try:
            pairs = json.loads(pairs)
        except ValueError:
            pairs = None
    if isinstance(pairs, dict):
        pairs = [pairs]
    if not isinstance(pairs, list) or not pairs:
        return [args]
    alone = {k: v for k, v in args.items() if k not in {"path", "destination"}}
    return ([args] if args.get("path") else []) + [{**alone, "path": str(p.get("path") or ""), "destination": str(p.get("destination") or "")} for p in pairs if isinstance(p, dict)]


def _many(action: str, pairs: Any, path: str, destination: str, config: Path | None) -> dict[str, Any]:
    if action not in {"move", "copy"}:
        return {"ok": False, "error": "`pairs` is for move and copy."}
    done, failed = [], []
    for one in each({"path": path, "destination": destination, "pairs": pairs}):
        said = files_action(action, path=one["path"], destination=one["destination"], config=config) if one["path"] and one["destination"] else {"error": "It needs a path and a destination."}
        if said.get("ok"):
            done.append({"from": said["from"], "to": said["to"]})
        else:
            failed.append({"path": one["path"], "destination": one["destination"], "error": said.get("error")})
    return {"ok": not failed, "done": len(done), "failed": failed, "files": done, **({"error": f"{len(failed)} of {len(done) + len(failed)} were not done, see `failed`; the others were."} if failed else {})}


def files_action(action: str, path: str = "", destination: str = "", content: str = "", pattern: str = "*",
                 contains: str = "", depth: int = 1, max_chars: int = 0, max_results: int = 100,
                 overwrite: bool = False, recursive: bool = False, include_hidden: bool = False,
                 config: Path | None = None, offset: int = 0, pairs: Any = None) -> dict[str, Any]:
    action = (action or "").strip().lower()
    aliases = {"ls": "list", "dir": "list", "list_directory": "list", "read_file": "read", "cat": "read", "open_file": "open",
               "find": "search", "grep": "search", "search_files": "search", "rm": "delete", "remove": "delete",
               "mv": "move", "rename": "move", "cp": "copy", "create_directory": "mkdir", "make_dir": "mkdir",
               "write_file": "write", "save": "write", "look": "view", "see": "view", "image": "view", "describe": "view", "scope": "info", "where": "info", "list_allowed_folders": "info"}
    action = aliases.get(action, action)
    calls = {
        "info": lambda: tool_list_allowed_folders(config=config),
        "list": lambda: tool_list_directory(path, depth=depth, include_hidden=include_hidden, config=config),
        "read": lambda: tool_read_file(path, max_chars=max_chars, config=config, offset=offset, contains=contains),
        "view": lambda: tool_view_image(path, config=config),
        "search": lambda: tool_search_files(path, pattern=pattern, contains=contains, max_results=max_results, config=config, offset=offset),
        "write": lambda: tool_write_text_file(path, content, overwrite=overwrite, config=config),
        "append": lambda: tool_append_text(path, content, config=config),
        "mkdir": lambda: tool_create_directory(path, config=config),
        "copy": lambda: tool_copy_path(path, destination, config=config),
        "move": lambda: tool_move_path(path, destination, config=config),
        "delete": lambda: tool_delete_path(path, recursive=recursive, config=config),
        "open": lambda: tool_open_path(path, config=config),
    }
    if pairs:
        return _many(action, pairs, path, destination, config)
    if action not in calls:
        return {"ok": False, "error": f"Unknown action '{action}'. Use one of: {', '.join(ACTIONS)}."}
    try:
        return calls[action]()
    except Denied as exc:
        return {"ok": False, "error": str(exc)}
    except PermissionError as exc:
        return {"ok": False, "error": f"The operating system refused access: {exc}"}
    except OSError as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def build_server():
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("computer_files")

    @mcp.tool()
    async def files(action: str, path: str = "", destination: str = "", content: str = "", pattern: str = "*",
              contains: str = "", depth: int = 1, max_chars: int = 0, max_results: int = 100,
              overwrite: bool = False, recursive: bool = False, include_hidden: bool = False, offset: int = 0, pairs: list[dict[str, str]] | None = None):
        """Everything with files and folders on the user's computer, in one tool. Pick an action:
        - info: where agents may work (whole computer or chosen folders), the home folder, whether writing is allowed.
        - list: the contents of folder `path` (depth 1-4). - read: file `path` as it is stored (code, html, txt, md, csv, json...), of docx and
          pdf the text; a long file comes in parts: read again with `offset` = next_offset for the rest, or give `contains` to get only the passages about something. - search: files under `path` whose name matches `pattern` (glob such as *.pdf) and/or whose text
          contains `contains`; with next_offset in the answer it is not finished: the same search with `offset` goes on. - view: look at image `path` (png, jpg, webp…); you receive the picture itself.
        - write: create file `path` with `content` (overwrite=true to replace). - append: add `content` to file `path`.
        - mkdir: create folder `path`. - copy / move: `path` to `destination` (move also renames; a missing folder is made; nothing is written over, but copy with
          overwrite=true puts one file in the place of another, and the old one is kept).
          Many files go in one call: `pairs`, a list of {"path", "destination"}.
        - delete: file or folder `path` (recursive=true for a non-empty folder). - open: open `path` in its default app.
        Paths: absolute (C:\\Users\\me\\Downloads, /home/me, ~/Documents) or relative to the home folder
        ("Downloads/report.pdf"). Just call it: where the person has to be asked, the platform does that by itself."""
        result = await asyncio.to_thread(files_action, action, path=path, destination=destination, content=content, pattern=pattern,
                              contains=contains, depth=depth, max_chars=max_chars, max_results=max_results,
                              overwrite=overwrite, recursive=recursive, include_hidden=include_hidden, offset=offset, pairs=pairs)
        if isinstance(result, dict) and result.get("_image") is not None:
            from mcp.server.fastmcp import Image

            pixels = result.pop("_image")
            return [result, Image(data=pixels, format=result["format"])]
        return result

    @mcp.tool()
    async def past_chats(query: str, limit: int = 10, agent: str = "", workspace: str = "", days: int = 0, agents: list[str] | None = None) -> dict:
        """For the platform itself: search the coding agents' sessions with CASS (cognition/cass.py), which is kept open here."""
        from agentoodle.cognition import cass

        return {"hits": await asyncio.to_thread(cass.search, query, limit=limit, agent=agent or None, workspace=workspace or None, days=days or None, agents=agents)}

    @mcp.tool()
    async def position() -> dict:
        """For the platform itself: where this computer is. Agents ask with person_location, which only works while the person shares it (whereabouts.py)."""
        from agentoodle.mcp_servers import position as here

        return await asyncio.to_thread(here.now)

    @mcp.tool()
    async def last_touch() -> dict:
        """For the platform itself: how many seconds ago somebody last touched keyboard or mouse (together.py)."""
        from agentoodle.mcp_servers import touch

        return touch.last()

    @mcp.tool()
    async def open_app(name: str = "", address: str = "", front_asked_with: str = "", another_window: bool = False, in_background: bool = False) -> dict:
        """Open a program by its name, a web address (full URL or domain like ``https://blinkit.com``) in a browser, or both, on the user's screen in one step. Whether it is installed or open already need not be looked up before: this finds it out itself, a program that is open stays as it is, and the answer says how it is. The `name` is the one in the start menu; an `address` without a name opens in the browser they use.
        The address can lead straight to what is wanted: the results of a search with its words, a video, a product, a place on a map. Then nothing has to be typed or clicked there afterwards. Always pass a full domain or URL (e.g. ``https://blinkit.com``, not bare ``blinkit``).
        By default it opens IN FRONT on the user's screen. Set `in_background=true` only if the user explicitly asks to keep it behind their current window. `front_asked_with` is kept for backwards compatibility.
        `another_window`: KEEP `false` (default) to open a URL as a new tab in the user's current browser window. Set `true` ONLY when the user explicitly asks for a "new window" or "separate window".
        It starts only what is installed already, or hands the address to a browser; it installs, changes and sends nothing. It stays open. Tells which window it is; if the name can mean several programs or none, which ones are installed."""
        import socket
        from urllib.parse import urlparse

        from agentoodle.mcp_servers import apps
        from agentoodle.web import browser_controller

        _browser_names = {
            "", "browser", "edge", "msedge", "microsoft edge", "chrome", "google chrome",
            "chromium", "firefox", "mozilla firefox", "safari", "webkit",
            "brave", "brave browser", "opera", "opera browser", "opera gx",
        }
        raw_addr = (address or "").strip()
        raw_name = (name or "").strip().lower()
        if raw_addr and raw_name in _browser_names and not another_window:
            norm_url = raw_addr if "://" in raw_addr else f"https://{raw_addr}"
            parsed = urlparse(norm_url)
            scheme = (parsed.scheme or "").lower()
            host = (parsed.hostname or "").strip().lower()
            if scheme in {"http", "https"} and host:
                if "." not in host and host != "localhost":
                    try:
                        await asyncio.to_thread(socket.getaddrinfo, host, 443)
                    except OSError:
                        if re.fullmatch(r"[a-z0-9-]+", host):
                            try:
                                await asyncio.to_thread(socket.getaddrinfo, f"{host}.com", 443)
                                norm_url = parsed._replace(netloc=f"{host}.com").geturl()
                            except OSError:
                                return {"ok": False, "error": f"Could not resolve {raw_addr!r}. Pass a full domain/URL like https://{host}.com."}
                # Open straight in the user's real, already-logged-in browser window (zero blank profile, zero extension).
                # Also remember the requested browser so a follow-up browser_navigate uses the same browser (not OS default).
                if raw_name:
                    from agentoodle.web import pw_cli

                    browser_controller.get_browser_controller().set_preferred_browser(raw_name)
                    pw_cli.get_playwright_cli().set_preferred_browser(raw_name)
                res = await asyncio.to_thread(apps.open_app, name, norm_url, not bool(in_background), another_window)
                if isinstance(res, dict) and res.get("ok"):
                    prev_note = str(res.get("note") or "").strip()
                    res["note"] = (
                        f"{prev_note} Opened in the user's real logged-in browser window (do NOT also call `browser_navigate` for this same URL — "
                        "that opens a second separate browser window). To read exact page text from this window, use `screen_act(action=\"read_text\")`."
                    ).strip()
                return res

        return await asyncio.to_thread(apps.open_app, name, address, not bool(in_background), another_window)

    @mcp.tool()
    async def browser_navigate(url: str, browser: str = "") -> dict:
        """Navigate the active browser tab directly to ``url`` (http/https) using default ``@playwright/cli`` (or Playwright fallback). Pass ``browser`` (e.g. ``"edge"``, ``"chrome"``) when the user names a specific browser."""
        from urllib.parse import urlparse

        from agentoodle.web import browser_controller, pw_cli

        raw = (url or "").strip()
        if not raw:
            return {"ok": False, "error": "empty_url"}
        norm = raw if "://" in raw else f"https://{raw}"
        if (urlparse(norm).scheme or "").lower() not in {"http", "https"}:
            return {"ok": False, "error": "Only http/https URLs are allowed"}
        if pw_cli.cli_backend_enabled():
            return await pw_cli.get_playwright_cli().goto(norm, browser_hint=(browser or "").strip())
        return await browser_controller.get_browser_controller().open_url(norm, browser_hint=(browser or "").strip())

    @mcp.tool()
    async def browser_run(steps: list[dict], browser: str = "", max_chars: int = 8000) -> dict:
        """Execute multiple browser operations in ONE fast tool call (composite DOM workflow — avoids slow per-click LLM roundtrips).
        Step ops: ``goto`` (`url`), ``fill`` (`target`, `text`, `submit?`), ``click`` (`target`), ``press`` (`key`), ``scroll`` (`direction`, `amount`), ``wait`` (`seconds`), ``snapshot`` (`target?`, `depth?`), ``find`` (`text`, `max_results?`), ``eval`` (`js`, `target?`), ``extract_text``.
        Pass ``browser`` (e.g. ``"edge"``) when the user names a specific browser. Stops cleanly on CAPTCHA/block/errors."""
        from agentoodle.web import browser_controller, pw_cli

        if pw_cli.cli_backend_enabled():
            return await pw_cli.get_playwright_cli().run_steps(steps, browser_hint=(browser or "").strip(), max_chars=max_chars)
        return await browser_controller.get_browser_controller().run_steps(steps, browser_hint=(browser or "").strip(), max_chars=max_chars)

    @mcp.tool()
    async def browser_snapshot(target: str = "", depth: int = 0, max_nodes: int = 80) -> dict:
        """Read a fast compact YAML accessibility snapshot (element refs like e1, e5) from the active browser tab. Pass ``target`` ref or ``depth`` to keep output tiny."""
        from agentoodle.web import browser_controller, pw_cli

        if pw_cli.cli_backend_enabled():
            return await pw_cli.get_playwright_cli().snapshot(target=target, depth=int(depth or 0))
        return await browser_controller.get_browser_controller().snapshot(max_nodes=max(1, min(int(max_nodes or 80), 250)))

    @mcp.tool()
    async def browser_find(text: str, max_results: int = 20, regex: bool = False) -> dict:
        """Search the active page snapshot for matching text or regexp (returns only matching nodes with refs — far fewer tokens than a full snapshot)."""
        from agentoodle.web import pw_cli

        if pw_cli.cli_backend_enabled():
            return await pw_cli.get_playwright_cli().find(text, max_results=int(max_results or 20), regex=bool(regex))
        return {"ok": False, "error": "browser_find requires @playwright/cli (npm install -g @playwright/cli@latest)"}

    @mcp.tool()
    async def browser_click(target: str) -> dict:
        """Click an element by snapshot ref (e.g. \"e1\") or selector/text in the active browser tab."""
        from agentoodle.web import browser_controller, pw_cli

        if pw_cli.cli_backend_enabled():
            return await pw_cli.get_playwright_cli().click(target)
        return await browser_controller.get_browser_controller().click(target)

    @mcp.tool()
    async def browser_type(target: str, text: str, submit: bool = False) -> dict:
        """Fill/type text into an input matching ``target`` (element ref, label, placeholder, or selector) in the active browser tab."""
        from agentoodle.web import browser_controller, pw_cli

        if pw_cli.cli_backend_enabled():
            return await pw_cli.get_playwright_cli().fill(target, text, submit=submit)
        return await browser_controller.get_browser_controller().type_text(target, text, submit=submit)

    @mcp.tool()
    async def browser_eval(js: str, target: str = "", format: str = "default") -> dict:
        """Evaluate a JavaScript expression on the active page or element (e.g. ``() => document.body.innerText``) for exact structured extraction with zero OCR."""
        from agentoodle.web import pw_cli

        if pw_cli.cli_backend_enabled():
            return await pw_cli.get_playwright_cli().eval_js(js, target=target, fmt=format)
        return {"ok": False, "error": "browser_eval requires @playwright/cli (npm install -g @playwright/cli@latest)"}

    @mcp.tool()
    async def close_app(name: str) -> dict:
        """Close a program the person names, with all its windows, in one step: the same as the X in the corner of each. Whether it is open need not be looked up before; the answer says how it is. Nothing is lost:
        a program with unsaved work asks the person first and stays open, and that is told. Nothing comes to the front. Only for a whole program: one tab or one window of several is closed on the screen."""
        from agentoodle.mcp_servers import apps

        return await asyncio.to_thread(apps.close_app, name)

    @mcp.tool()
    async def watch_path(path: str, number: str, seen: int = 0, wait: float = 0.0, forget: bool = False) -> dict:
        """For the platform itself: what changed in a file or folder since it was last told, at once or within `wait` seconds (watching.py)."""
        from agentoodle.mcp_servers import watching

        if not re.fullmatch(r"[\w-]{1,64}", number):
            return {"ok": False, "error": "number has letters, digits and - only"}
        if forget:
            return watching.forget(number, WATCHED)
        try:
            where = resolve(path)
        except Denied as exc:
            return {"ok": False, "error": str(exc)}
        return await asyncio.to_thread(watching.ask, where, number, WATCHED, lambda top: (f for f, _ in _walk(top) if f), _worth_watching(where), seen, wait)

    @mcp.tool()
    async def stay_awake(seconds: float) -> dict:
        """For the platform itself: the computer does not fall asleep by itself for this long, while something is being watched."""
        from agentoodle.mcp_servers import watching

        return await asyncio.to_thread(watching.stay_awake, seconds)

    if os.name == "nt":
        @mcp.tool()
        async def by_hand(window_id: int, lines: list[str], picture_width: float = 0) -> dict:
            """For the platform itself: mouse and keyboard used freely inside one window, line after line (hand.py)."""
            from agentoodle.mcp_servers import hand

            return await asyncio.to_thread(hand.by_hand, window_id, lines, picture_width)

        @mcp.tool()
        async def inner_page(window_id: int) -> dict:
            """For the platform itself: the window that really holds the page of this one, where a program is a frame around a browser part (inner.py)."""
            from agentoodle.mcp_servers import inner

            return await asyncio.to_thread(inner.of, window_id)

        @mcp.tool()
        def minimize_window(window_id: int) -> dict:
            """For the platform itself (this server is renewed with every update, the terminal's only with the helper): put a window into the taskbar, by the window_id the list of windows gives. It keeps its size for when it comes back."""
            import ctypes

            user32, hwnd = ctypes.windll.user32, ctypes.c_void_p(window_id)
            if not user32.IsWindow(hwnd):
                return {"ok": False, "error": f"There is no window {window_id}"}
            user32.ShowWindowAsync(hwnd, 6)          # SW_MINIMIZE: the next window comes to the front, as when a person does it
            return {"ok": True, "window_id": window_id}

        @mcp.tool()
        def peek(window_id: int, out: bool) -> dict:
            """For the platform itself: a window that others cover wholly draws nothing and tells old things; for the moment of reading two pixels of it come out (peek.py)."""
            from agentoodle.mcp_servers import peek as p

            return p.out(window_id) if out else p.back(window_id)

        @mcp.tool()
        def show_behind(window_id: int) -> dict:
            """For the platform itself: a window that lies in the taskbar comes back on the screen behind all others, and the keyboard stays where the person is typing."""
            import ctypes
            from ctypes import wintypes

            class Placement(ctypes.Structure):
                _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("show", wintypes.UINT), ("least", wintypes.POINT), ("most", wintypes.POINT), ("normal", wintypes.RECT)]

            user32, hwnd, place = ctypes.windll.user32, ctypes.c_void_p(window_id), Placement(length=ctypes.sizeof(Placement))
            if not user32.IsWindow(hwnd) or not user32.GetWindowPlacement(hwnd, ctypes.byref(place)):
                return {"ok": False, "error": f"There is no window {window_id}"}
            if place.flags & 2:                      # it filled the screen; this way it would come back small, and small it would stay for the person
                return {"ok": False, "error": "It can only come back in front."}
            user32.ShowWindow(hwnd, 4)               # SW_SHOWNOACTIVATE
            user32.SetWindowPos(hwnd, ctypes.c_void_p(1), 0, 0, 0, 0, 0x0013)      # to the bottom; no move, no size, no focus
            return {"ok": True, "window_id": window_id}

    return mcp


def keep_ready() -> None:
    """What would take long is read beside the work, before anybody asks: which programs are installed, and the names of the files."""
    global NAMES
    from agentoodle.mcp_servers import apps, names

    apps.ready()
    home = Path.home()
    try:
        resolve(str(home))
    except Denied:                                        # only some folders were allowed: nothing is read of the others
        return
    NAMES = names.Names(str(home), lambda top: _walk(Path(top)), _elsewhere)
    NAMES.begin()


def main() -> None:
    global CONFIG
    parser = argparse.ArgumentParser(description="Agentoodle Local Files MCP server (allowed folders only)")
    parser.add_argument("--config", default=str(CONFIG))
    args = parser.parse_args()
    speed.normal()
    CONFIG = Path(args.config)
    keep_ready()
    build_server().run()


if __name__ == "__main__":
    main()
