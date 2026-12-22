"""Connector interface of the knowledge engine, and the local-files connector.

Every connector implements the same five calls, so later connectors (databases, drives, lakes) plug in
without touching the planner:

* ``discover()``          -> items the source holds (files, tables)
* ``get_metadata(item)``  -> size, format, modified time, fingerprint
* ``profile(item)``       -> loads a table into the DuckDB store and profiles its columns, or chunks a document
* ``execute(sql)``        -> read-only SQL over the loaded tables (DuckDB, no file or network access)
* ``retrieve(query)``     -> ranked document chunks with pointers back to the source

The local connector reads CSV/TSV, Excel (.xlsx), JSON/JSONL, Parquet as tables and TXT/MD/HTML/DOCX
(PDF when pypdf is installed) as documents.
"""
from __future__ import annotations

import csv
import hashlib
import html
import json
import math
import re
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from agentoodle.config import get_settings

TABLE_EXT = {".csv": "csv", ".tsv": "tsv", ".xlsx": "xlsx", ".xlsm": "xlsx", ".json": "json", ".jsonl": "jsonl",
             ".ndjson": "jsonl", ".parquet": "parquet"}
DOC_EXT = {".txt": "txt", ".md": "md", ".markdown": "md", ".html": "html", ".htm": "html", ".docx": "docx",
           ".pdf": "pdf", ".log": "txt", ".rst": "txt", ".pptx": "pptx", ".xml": "xml", ".yaml": "yaml", ".yml": "yaml",
           ".toml": "txt", ".ini": "txt", ".cfg": "txt", ".eml": "eml", ".rtf": "rtf", ".odt": "odt", ".tex": "txt",
           ".sql": "txt", ".py": "txt", ".js": "txt", ".ts": "txt", ".java": "txt", ".go": "txt", ".rs": "txt", ".c": "txt",
           ".cpp": "txt", ".cs": "txt", ".sh": "txt", ".ps1": "txt", ".css": "txt", ".srt": "txt", ".vtt": "txt"}
# Everything else (images, audio, video, archives, binaries…) is catalogued with metadata only, so the
# Knowledge Layer lists every file; agents can still open the path with their tools (vision, Python MCP).
MAX_DOC_CHARS = 2_000_000
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".vscode", "kg_cache"}
_TOKEN = re.compile(r"[a-z0-9][a-z0-9_\-]{1,}")
_STOP = {"the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "has", "have", "not", "but", "you",
         "your", "our", "can", "will", "all", "any", "its", "into", "than", "then", "there", "their", "what", "when",
         "which", "who", "how", "why", "does", "did", "per", "each", "also", "they", "them", "these", "those", "been"}
FORBIDDEN_SQL = re.compile(
    r"\b(insert|update|delete|merge|create|drop|alter|attach|detach|copy|export|import|install|load|pragma|set|"
    r"call|checkpoint|vacuum|grant|revoke|truncate|replace\s+into|read_csv\w*|read_json\w*|read_parquet|read_text|"
    r"read_blob|read_xlsx|glob|httpfs|sniff_csv|parquet_scan|csv_scan|getenv|duckdb_secrets)\b", re.I)


def table_name(stem: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", stem.lower()).strip("_") or "data"
    if base[0].isdigit():
        base = f"t_{base}"
    name, i = base[:60], 2
    while name in taken:
        name, i = f"{base[:56]}_{i}", i + 1
    taken.add(name)
    return name


def tokens(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


def fingerprint(path: Path) -> str:
    stat = path.stat()
    return hashlib.sha1(f"{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}".encode()).hexdigest()


@dataclass
class Item:
    path: Path
    kind: str      # table | document
    format: str
    sheet: str = ""


class Connector(Protocol):
    def discover(self) -> list[Item]: ...
    def get_metadata(self, item: Item) -> dict[str, Any]: ...
    def profile(self, item: Item, name: str) -> dict[str, Any]: ...
    def execute(self, sql: str, limit: int = 500) -> dict[str, Any]: ...
    def retrieve(self, query: str, chunks: list[dict[str, Any]], k: int = 6) -> list[dict[str, Any]]: ...


# ----------------------------------------------------------------------------- DuckDB store
class DuckStore:
    """One DuckDB file holding every loaded table. Writes happen during scans; queries open it read-only with
    external access disabled, so generated SQL can only see loaded tables (no files, no network)."""

    _lock = threading.Lock()

    def __init__(self, path: Path | None = None) -> None:
        settings = get_settings()
        self.path = path or (Path(settings.knowledge_dir) / "knowledge.duckdb")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.cache = self.path.parent / "kg_cache"
        self.cache.mkdir(exist_ok=True)

    def write(self):
        import duckdb

        return duckdb.connect(str(self.path))

    def read(self):
        import duckdb

        if not self.path.exists():                             # nothing loaded yet is an empty store, not an error
            with self._lock:
                duckdb.connect(str(self.path)).close()
        con = duckdb.connect(str(self.path), read_only=True, config={"enable_external_access": False})
        return con

    def load_table(self, name: str, item: Item) -> None:
        source = self._source_expr(item)
        with self._lock, self.write() as con:
            con.execute(f'CREATE OR REPLACE TABLE "{name}" AS SELECT * FROM {source}')

    def names(self) -> set[str]:
        with self.read() as con:
            return {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}

    def drop(self, name: str) -> None:
        with self._lock, self.write() as con:
            con.execute(f'DROP TABLE IF EXISTS "{name}"')

    def _source_expr(self, item: Item) -> str:
        path = str(item.path).replace("'", "''")
        if item.format == "csv":
            return f"read_csv_auto('{path}', sample_size=-1, ignore_errors=true)"
        if item.format == "tsv":
            return f"read_csv_auto('{path}', delim='\\t', sample_size=-1, ignore_errors=true)"
        if item.format == "parquet":
            return f"read_parquet('{path}')"
        if item.format in {"json", "jsonl"}:
            return f"read_json_auto('{self._json_as_records(item)}', format='newline_delimited')"
        if item.format == "xlsx":
            return f"read_csv_auto('{self._sheet_as_csv(item)}', sample_size=-1, ignore_errors=true)"
        raise ValueError(f"Unsupported table format {item.format}")

    def _cache_file(self, item: Item, suffix: str) -> Path:
        key = hashlib.sha1(f"{fingerprint(item.path)}|{item.sheet}".encode()).hexdigest()[:16]
        return self.cache / f"{key}{suffix}"

    def _json_as_records(self, item: Item) -> str:
        """Nested JSON ({"data": [...]}, one object, or JSONL) -> one flat record per line."""
        out = self._cache_file(item, ".jsonl")
        if not out.exists():
            raw = item.path.read_text(encoding="utf-8", errors="replace")
            if item.format == "jsonl":
                records = [json.loads(line) for line in raw.splitlines() if line.strip()]
            else:
                data = json.loads(raw)
                records = _find_records(data)
            with out.open("w", encoding="utf-8") as fh:
                for record in records:
                    fh.write(json.dumps(_flatten(record) if isinstance(record, dict) else {"value": record}, default=str) + "\n")
        return str(out).replace("'", "''")

    def _sheet_as_csv(self, item: Item) -> str:
        from openpyxl import load_workbook

        out = self._cache_file(item, ".csv")
        if not out.exists():
            wb = load_workbook(item.path, read_only=True, data_only=True)
            ws = wb[item.sheet] if item.sheet else wb.worksheets[0]
            with out.open("w", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                for row in ws.iter_rows(values_only=True):
                    if row is None or all(v is None for v in row):
                        continue
                    writer.writerow(["" if v is None else v for v in row])
            wb.close()
        return str(out).replace("'", "''")


def _find_records(data: Any) -> list[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list) and v and isinstance(v[0], dict)]
        if lists:
            return max(lists, key=len)
        return [data]
    return [{"value": data}]


def _flatten(record: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for key, value in record.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(_flatten(value, f"{name}_"))
        elif isinstance(value, list):
            flat[name] = json.dumps(value, default=str)[:2000]
        else:
            flat[name] = value
    return flat


# ----------------------------------------------------------------------------- documents
def read_document(path: Path, fmt: str) -> str:
    if fmt in {"txt", "md"}:
        return path.read_text(encoding="utf-8", errors="replace")
    if fmt == "html":
        raw = path.read_text(encoding="utf-8", errors="replace")
        raw = re.sub(r"(?is)<(script|style).*?</\1>", " ", raw)
        return html.unescape(re.sub(r"(?s)<[^>]+>", " ", raw))
    if fmt == "docx":
        with zipfile.ZipFile(path) as zf:
            xml = zf.read("word/document.xml").decode("utf-8", errors="replace")
        xml = re.sub(r"</w:p>", "\n", xml)
        return html.unescape(re.sub(r"(?s)<[^>]+>", "", xml))
    if fmt == "pdf":
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise ValueError("PDF indexing needs the pypdf package (pip install pypdf)") from exc
        return "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
    # Same extractors the chat upload pipeline uses (files/ingest.py), so both read files identically.
    from agentoodle.files import ingest

    data = path.read_bytes()
    if fmt == "pptx":
        return re.sub(r"[ \t]+", " ", ingest._pptx(data))
    if fmt == "odt":
        with zipfile.ZipFile(path) as zf:
            xml = zf.read("content.xml").decode("utf-8", errors="replace")
        return html.unescape(re.sub(r"(?s)<[^>]+>", "", re.sub(r"</text:p>", "\n", xml)))
    if fmt == "xml":
        return html.unescape(re.sub(r"(?s)<[^>]+>", " ", ingest._text(data)))
    if fmt == "eml":
        import email
        from email import policy

        msg = email.message_from_bytes(data, policy=policy.default)
        body = msg.get_body(preferencelist=("plain", "html"))
        text = body.get_content() if body else ""
        if body is not None and body.get_content_type() == "text/html":
            text = html.unescape(re.sub(r"(?s)<[^>]+>", " ", text))
        head = "\n".join(f"{k}: {msg[k]}" for k in ("From", "To", "Date", "Subject") if msg[k])
        return f"{head}\n\n{text}"
    if fmt == "rtf":
        raw = ingest._text(data)
        raw = re.sub(r"\\'[0-9a-f]{2}", " ", raw)
        raw = re.sub(r"\\[a-z]+-?\d* ?|[{}]", "", raw)
        return raw
    return ingest._text(data)[:MAX_DOC_CHARS]  # yaml, txt, code and other text formats


def chunk_document(text: str, path: str, size: int = 900, overlap: int = 150) -> list[dict[str, Any]]:
    """Paragraph-aware chunks of ~size characters, each pointing at its line range in the source file."""
    lines = text.splitlines()
    chunks, buf, start, length = [], [], 1, 0
    for number, line in enumerate(lines, start=1):
        if not buf:
            start = number
        buf.append(line)
        length += len(line) + 1
        if length >= size and (not line.strip() or length >= size * 1.6):
            body = "\n".join(buf).strip()
            if body:
                chunks.append({"text": body, "pointer": {"path": path, "line_start": start, "line_end": number}})
            tail = "\n".join(buf)[-overlap:]
            buf, length = ([tail] if tail.strip() else []), len(tail)
            start = number
    body = "\n".join(buf).strip()
    if body:
        chunks.append({"text": body, "pointer": {"path": path, "line_start": start, "line_end": len(lines)}})
    for i, chunk in enumerate(chunks):
        terms: dict[str, int] = {}
        for t in tokens(chunk["text"]):
            terms[t] = terms.get(t, 0) + 1
        chunk["ordinal"], chunk["terms"] = i, terms
    return chunks


def bm25(query: str, chunks: list[dict[str, Any]], k: int = 6, k1: float = 1.4, b: float = 0.75) -> list[dict[str, Any]]:
    q = list(dict.fromkeys(tokens(query)))
    if not q or not chunks:
        return []
    n = len(chunks)
    avg = sum(sum(c["terms"].values()) for c in chunks) / n or 1.0
    df = {t: sum(1 for c in chunks if t in c["terms"]) for t in q}
    scored = []
    for c in chunks:
        dl = sum(c["terms"].values()) or 1
        s = 0.0
        for t in q:
            f = c["terms"].get(t, 0)
            if f:
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * dl / avg))
        if s > 0:
            scored.append((s, c))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [{**c, "score": round(s, 3)} for s, c in scored[:k]]


# ----------------------------------------------------------------------------- local files connector
class LocalFilesConnector:
    kind = "local_folder"

    def __init__(self, root: str | Path, store: DuckStore | None = None) -> None:
        self.root = Path(root).expanduser().resolve()
        self.store = store or DuckStore()
        self.max_bytes = get_settings().knowledge_max_file_mb * 1024 * 1024

    def discover(self) -> list[Item]:
        if not self.root.is_dir():
            raise ValueError(f"Folder not found: {self.root}")
        items: list[Item] = []
        stores = get_settings().workspace_dir.resolve() / "apps"       # what boards keep for themselves is not the person's data
        for path in sorted(self.root.rglob("*")):
            if stores in path.parents:
                continue
            if any(part in SKIP_DIRS or part.startswith(".") for part in path.relative_to(self.root).parts[:-1]):
                continue
            if not path.is_file() or path.name.startswith(("~$", ".")) or path.stat().st_size > self.max_bytes:
                continue
            ext = path.suffix.lower()
            if ext in TABLE_EXT:
                fmt = TABLE_EXT[ext]
                if fmt == "xlsx":
                    try:
                        from openpyxl import load_workbook

                        wb = load_workbook(path, read_only=True)
                        sheets = wb.sheetnames
                        wb.close()
                    except Exception:  # noqa: BLE001 — unreadable workbook is reported at profile time
                        sheets = [""]
                    items.extend(Item(path, "table", fmt, sheet) for sheet in sheets)
                else:
                    items.append(Item(path, "table", fmt))
            elif ext in DOC_EXT:
                items.append(Item(path, "document", DOC_EXT[ext]))
            else:
                items.append(Item(path, "file", (ext.lstrip(".") or "bin")[:16]))
            if len(items) >= 2000:
                break
        return _once(items)

    def get_metadata(self, item: Item) -> dict[str, Any]:
        stat = item.path.stat()
        return {"path": str(item.path), "relative": str(item.path.relative_to(self.root)), "format": item.format,
                "sheet": item.sheet, "size_bytes": stat.st_size, "modified": stat.st_mtime, "fingerprint": fingerprint(item.path)}

    def profile(self, item: Item, name: str) -> dict[str, Any]:
        if item.kind == "file":
            return {"kind": "file", "chunks": [], "row_count": 0, "columns": [], "summary": file_summary(item.path)}
        if item.kind == "document":
            text = read_document(item.path, item.format)
            chunks = chunk_document(text, str(item.path))
            first = next((line.strip("# ").strip() for line in text.splitlines() if line.strip()), item.path.stem)
            return {"kind": "document", "chunks": chunks, "row_count": len(chunks), "columns": [],
                    "summary": f"Document '{first[:120]}' — {len(text):,} characters, {len(chunks)} retrieval chunks."}
        self.store.load_table(name, item)
        return {"kind": "table", **profile_table(self.store, name)}

    def execute(self, sql: str, limit: int = 500) -> dict[str, Any]:
        return run_sql(self.store, sql, limit)

    def retrieve(self, query: str, chunks: list[dict[str, Any]], k: int = 6) -> list[dict[str, Any]]:
        return bm25(query, chunks, k)


def _once(items: list[Item]) -> list[Item]:
    """The same file saved or uploaded again is the same data: only its first copy counts. Only files of equal size are compared."""
    sized: dict[tuple[str, int], list[Path]] = {}
    for i in items:
        if i.kind != "file" and i.path not in (same := sized.setdefault((i.format, i.path.stat().st_size), [])):
            same.append(i.path)
    again: set[Path] = set()
    for paths in sized.values():
        seen: set[str] = set()
        for p in sorted(paths, key=lambda p: p.stat().st_mtime) if len(paths) > 1 else []:
            digest = hashlib.sha1(p.read_bytes()).hexdigest()
            (again if digest in seen else set()).add(p)
            seen.add(digest)
    return [i for i in items if i.path not in again]


IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "tif", "tiff"}
MEDIA_EXT = {"mp3", "wav", "m4a", "flac", "ogg", "mp4", "mov", "avi", "mkv", "webm"}
ARCHIVE_EXT = {"zip", "tar", "gz", "tgz", "7z", "rar"}


def category_of(kind: str, fmt: str) -> str:
    """structured (tables), semi_structured (JSON/XML/YAML/email…), unstructured (documents), binary (other files)."""
    if fmt in {"json", "jsonl", "xml", "yaml", "eml", "html"}:
        return "semi_structured"
    if fmt == "rest":
        return "semi_structured"
    if kind in {"table", "db_table"}:
        return "structured"
    if kind == "document":
        return "unstructured"
    return "binary"


def file_summary(path: Path) -> str:
    """Metadata for files that have no text: type, size and, for images, the pixel size."""
    ext = path.suffix.lower().lstrip(".")
    size = path.stat().st_size
    human = f"{size / 1048576:.1f} MB" if size > 1048576 else f"{max(1, size // 1024)} KB"
    if ext in IMAGE_EXT:
        dims = ""
        try:
            head = path.read_bytes()[:32]
            if head[:8] == b"\x89PNG\r\n\x1a\n":
                dims = f", {int.from_bytes(head[16:20], 'big')}×{int.from_bytes(head[20:24], 'big')} px"
            elif head[:6] in (b"GIF87a", b"GIF89a"):
                dims = f", {int.from_bytes(head[6:8], 'little')}×{int.from_bytes(head[8:10], 'little')} px"
        except OSError:
            pass
        return f"Image ({ext.upper()}, {human}{dims}). Agents can analyse it with a vision model or the Python MCP."
    if ext in MEDIA_EXT:
        return f"Audio/video file ({ext.upper()}, {human}). Metadata only; transcribe it with a speech tool to search its content."
    if ext in ARCHIVE_EXT:
        try:
            if ext == "zip":
                with zipfile.ZipFile(path) as zf:
                    names = zf.namelist()
                return f"ZIP archive ({human}, {len(names)} entries: {', '.join(names[:6])}{'…' if len(names) > 6 else ''})."
        except (OSError, zipfile.BadZipFile):
            pass
        return f"Archive ({ext.upper()}, {human}). Extract it into the folder to index its contents."
    return f"{(ext or 'binary').upper()} file ({human}). Catalogued with metadata only."


# ----------------------------------------------------------------------------- profiling & SQL
def profile_table(store: DuckStore, name: str) -> dict[str, Any]:
    with store.read() as con:
        described = con.execute(f'DESCRIBE "{name}"').fetchall()
        rows = con.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
        columns = []
        for col_name, col_type, *_ in described[:200]:
            q = f'"{col_name}"'
            stats = con.execute(f'SELECT COUNT(DISTINCT {q}), COUNT(*) - COUNT({q}) FROM "{name}"').fetchone()
            info: dict[str, Any] = {"name": col_name, "type": col_type, "distinct": int(stats[0] or 0), "nulls": int(stats[1] or 0)}
            numeric = any(t in col_type.upper() for t in ("INT", "DOUBLE", "DECIMAL", "FLOAT", "REAL", "NUMERIC", "HUGEINT"))
            temporal = any(t in col_type.upper() for t in ("DATE", "TIME"))
            if numeric or temporal:
                lo, hi = con.execute(f'SELECT MIN({q}), MAX({q}) FROM "{name}"').fetchone()
                info["min"], info["max"] = _plain(lo), _plain(hi)
            if numeric:
                info["avg"] = _plain(con.execute(f'SELECT AVG({q}) FROM "{name}"').fetchone()[0])
            samples = con.execute(f'SELECT {q}, COUNT(*) c FROM "{name}" WHERE {q} IS NOT NULL GROUP BY 1 ORDER BY c DESC LIMIT 6').fetchall()
            info["samples"] = [_plain(v)[:80] if isinstance(_plain(v), str) else _plain(v) for v, _ in samples]
            columns.append(info)
    return {"row_count": int(rows), "columns": columns,
            "summary": f"Table with {rows:,} rows and {len(columns)} columns: " + ", ".join(c["name"] for c in columns[:12])}


def _plain(value: Any) -> Any:
    if value is None or isinstance(value, (int, float, str, bool)):
        return value
    return str(value)


def validate_sql(sql: str, known_tables: set[str]) -> str:
    """Single read-only SELECT over known tables only. Returns the cleaned statement or raises ValueError."""
    cleaned = sql.strip().strip(";").strip()
    cleaned = re.sub(r"^```(?:sql)?|```$", "", cleaned, flags=re.I).strip().strip(";").strip()
    if not re.match(r"(?is)^(select|with)\b", cleaned):
        raise ValueError("Only SELECT (or WITH … SELECT) queries are allowed")
    if ";" in cleaned:
        raise ValueError("Only one statement is allowed")
    stripped = re.sub(r"'(?:[^']|'')*'", "''", cleaned)  # ignore string literals
    bad = FORBIDDEN_SQL.search(stripped)
    if bad:
        raise ValueError(f"'{bad.group(0)}' is not allowed in analysis queries")
    referenced = {m.lower() for m in re.findall(r'(?i)\b(?:from|join)\s+"?([a-z_][a-z0-9_]*)"?', stripped)}
    ctes = {m.lower() for m in re.findall(r'(?i)\b([a-z_][a-z0-9_]*)\s+as\s*\(', stripped)}
    unknown = referenced - {t.lower() for t in known_tables} - ctes
    if unknown:
        raise ValueError(f"Unknown table(s): {', '.join(sorted(unknown))}. Use only: {', '.join(sorted(known_tables))}")
    return cleaned


def run_sql(store: DuckStore, sql: str, limit: int = 500, timeout_s: float = 20.0) -> dict[str, Any]:
    import time

    started = time.perf_counter()
    with store.read() as con:
        timer = threading.Timer(timeout_s, con.interrupt)
        timer.start()
        try:
            cursor = con.execute(f"SELECT * FROM ({sql}) AS q LIMIT {int(limit) + 1}")
            columns = [d[0] for d in cursor.description]
            rows = cursor.fetchall()
        finally:
            timer.cancel()
    truncated = len(rows) > limit
    rows = [[_plain(v) for v in row] for row in rows[:limit]]
    return {"columns": columns, "rows": rows, "row_count": len(rows), "truncated": truncated,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1)}
