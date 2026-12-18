"""Profile uploaded files of any kind so the planner and agents know what they are.

structured      csv, tsv, xlsx/xls, parquet, sqlite      → columns, row count, sample rows
semi_structured json, jsonl, xml, yaml, html, eml          → top-level keys / tags, sample
unstructured    txt, md, log, pdf, docx, pptx, code, rtf   → extracted text preview, pages
binary          images, audio, video, archives, other      → metadata only (agents can still use the path)
"""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

STRUCTURED = {"csv", "tsv", "xlsx", "xlsm", "xls", "parquet", "sqlite", "db"}
SEMI = {"json", "jsonl", "ndjson", "xml", "yaml", "yml", "html", "htm", "eml", "toml"}
UNSTRUCTURED = {"txt", "md", "markdown", "log", "pdf", "docx", "pptx", "rtf", "py", "js", "ts", "java", "c", "cpp", "go",
                "rs", "sql", "sh", "ps1", "css", "ini", "cfg"}
PREVIEW = 3000


def category_of(ext: str) -> str:
    if ext in STRUCTURED:
        return "structured"
    if ext in SEMI:
        return "semi_structured"
    if ext in UNSTRUCTURED:
        return "unstructured"
    return "binary"


def safe_name(name: str) -> str:
    stem = Path(name).name
    stem = re.sub(r"[^A-Za-z0-9._ -]+", "_", stem).strip(" .") or "upload"
    return stem[:160]


def _text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _delimited(data: bytes, delimiter: str) -> dict[str, Any]:
    text = _text(data)
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    header = rows[0] if rows else []
    body = rows[1:]
    types = []
    for index, column in enumerate(header):
        values = [r[index] for r in body[:200] if index < len(r) and r[index].strip()]
        numeric = values and all(re.fullmatch(r"-?[\d,]*\.?\d+(e-?\d+)?", v.strip().replace(",", ""), re.I) for v in values)
        types.append({"name": column, "type": "number" if numeric else "text", "non_empty": len(values)})
    return {"columns": types, "rows": len(body), "sample": body[:5]}


def _xlsx(data: bytes) -> dict[str, Any]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    sheets = []
    for ws in wb.worksheets[:10]:
        rows = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i > 5:
                break
            rows.append([("" if v is None else str(v)) for v in row][:30])
        sheets.append({"sheet": ws.title, "rows": ws.max_row, "columns": rows[0] if rows else [], "sample": rows[1:]})
    return {"sheets": sheets}


def _docx(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    return re.sub(r"<[^>]+>", "", xml)


def _pptx(data: bytes) -> str:
    out = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in sorted(n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml", n)):
            out.append(re.sub(r"<[^>]+>", " ", z.read(name).decode("utf-8", "replace")))
    return "\n".join(out)


def _pdf(data: bytes) -> dict[str, Any]:
    try:
        from pypdf import PdfReader
    except ImportError:
        return {"pages": None, "text_preview": "", "note": "Install pypdf to extract PDF text; agents can still use the file."}
    reader = PdfReader(io.BytesIO(data))
    text = "\n".join((page.extract_text() or "") for page in reader.pages[:8])
    return {"pages": len(reader.pages), "text_preview": text[:PREVIEW]}


def profile(filename: str, data: bytes) -> dict[str, Any]:
    ext = Path(filename).suffix.lower().lstrip(".")
    info: dict[str, Any] = {"extension": ext, "category": category_of(ext)}
    try:
        if ext in {"csv", "tsv"}:
            info.update(_delimited(data, "\t" if ext == "tsv" else ","))
        elif ext in {"xlsx", "xlsm"}:
            info.update(_xlsx(data))
        elif ext in {"json"}:
            value = json.loads(_text(data))
            info["json_type"] = type(value).__name__
            if isinstance(value, dict):
                info["keys"] = list(value)[:40]
            elif isinstance(value, list):
                info["items"] = len(value)
                if value and isinstance(value[0], dict):
                    info["item_keys"] = list(value[0])[:40]
            info["text_preview"] = json.dumps(value, ensure_ascii=False, indent=1)[:PREVIEW]
        elif ext in {"jsonl", "ndjson"}:
            lines = [line for line in _text(data).splitlines() if line.strip()]
            info["items"] = len(lines)
            info["item_keys"] = list(json.loads(lines[0]))[:40] if lines else []
            info["text_preview"] = "\n".join(lines[:10])[:PREVIEW]
        elif ext in {"xml", "html", "htm"}:
            text = _text(data)
            info["tags"] = sorted(set(re.findall(r"<([A-Za-z][\w:-]*)", text)))[:40]
            info["text_preview"] = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()[:PREVIEW]
        elif ext == "pdf":
            info.update(_pdf(data))
        elif ext == "docx":
            info["text_preview"] = _docx(data)[:PREVIEW]
        elif ext == "pptx":
            info["text_preview"] = re.sub(r"\s+", " ", _pptx(data))[:PREVIEW]
        elif info["category"] in {"unstructured", "semi_structured"}:
            text = _text(data)
            info["lines"] = text.count("\n") + 1
            info["text_preview"] = text[:PREVIEW]
        elif ext in {"png", "jpg", "jpeg", "gif", "webp", "bmp"}:
            info["kind"] = "image"
            info["note"] = "Image file: use a vision-capable model or the Python MCP (PIL) to analyse it."
        else:
            info["note"] = "Binary file: stored for agents; no text preview."
    except Exception as exc:  # a broken file must still upload
        info["error"] = f"Could not profile: {str(exc)[:200]}"
    return info


def describe_for_prompt(name: str, rel_path: str, category: str, prof: dict[str, Any]) -> str:
    """Compact description injected into the request so the planner picks the right tools."""
    parts = [f"- {name} → workspace path `{rel_path}` ({category.replace('_', '-')}, .{prof.get('extension')})"]
    if prof.get("columns"):
        cols = ", ".join(f"{c['name']}:{c['type']}" for c in prof["columns"][:25])
        parts.append(f"  {prof.get('rows')} rows; columns {cols}")
    if prof.get("sheets"):
        for sheet in prof["sheets"][:5]:
            parts.append(f"  sheet {sheet['sheet']}: ~{sheet['rows']} rows; columns {', '.join(map(str, sheet['columns'][:20]))}")
    if prof.get("keys"):
        parts.append(f"  JSON object keys: {', '.join(map(str, prof['keys'][:20]))}")
    if prof.get("item_keys"):
        parts.append(f"  {prof.get('items')} items with keys {', '.join(map(str, prof['item_keys'][:20]))}")
    if prof.get("pages"):
        parts.append(f"  {prof['pages']} pages")
    if prof.get("text_preview") and not prof.get("columns"):
        parts.append("  preview: " + re.sub(r"\s+", " ", prof["text_preview"])[:400])
    if prof.get("note"):
        parts.append(f"  note: {prof['note']}")
    return "\n".join(parts)
