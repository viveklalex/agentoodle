"""Universal, cross-OS readable file preview helpers (Excel, Word, PowerPoint, CSV/TSV, code/text).

Uses already-installed `openpyxl` for `.xlsx`/`.xlsm` and Python stdlib `zipfile` + `xml.etree.ElementTree`
for `.docx`/`.pptx` (zero extra dependencies; works identically on Windows, macOS, and Linux/Ubuntu).
"""
from __future__ import annotations

import datetime as _dt
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

SPREADSHEET_SUFFIXES = frozenset({".xlsx", ".xlsm"})
DOCX_SUFFIXES = frozenset({".docx"})
PPTX_SUFFIXES = frozenset({".pptx"})

TEXT_KIND_MAP: dict[str, str] = {
    ".md": "markdown", ".markdown": "markdown",
    ".csv": "csv", ".tsv": "csv",
    ".txt": "text", ".log": "text", ".json": "text", ".jsonl": "text",
    ".xml": "text", ".yaml": "text", ".yml": "text", ".toml": "text",
    ".ini": "text", ".cfg": "text", ".conf": "text", ".sql": "text",
    ".py": "text", ".js": "text", ".mjs": "text", ".cjs": "text",
    ".ts": "text", ".tsx": "text", ".jsx": "text", ".css": "text",
    ".scss": "text", ".html": "text", ".htm": "text", ".svg": "text",
    ".sh": "text", ".bash": "text", ".zsh": "text", ".ps1": "text",
    ".bat": "text", ".cmd": "text", ".go": "text", ".rs": "text",
    ".java": "text", ".kt": "text", ".c": "text", ".cpp": "text",
    ".h": "text", ".hpp": "text", ".cs": "text", ".php": "text",
    ".rb": "text", ".r": "text", ".ipynb": "text",
}


def _fmt_cell(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, _dt.datetime):
        return val.isoformat(sep=" ", timespec="minutes") if (val.hour or val.minute) else val.date().isoformat()
    if isinstance(val, _dt.date):
        return val.isoformat()
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).replace("\r\n", " ").replace("\n", " ").strip()


def _md_escape(text: str) -> str:
    return str(text or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def read_spreadsheet(path: Path | str, *, max_rows: int = 500, max_cols: int = 40) -> dict[str, Any]:
    """Read `.xlsx`/`.xlsm` sheets cleanly via `openpyxl` (`read_only=True, data_only=True`)."""
    from openpyxl import load_workbook

    wb = load_workbook(str(path), read_only=True, data_only=True)
    sheets: list[dict[str, Any]] = []
    try:
        for ws in wb.worksheets:
            raw_rows: list[list[str]] = []
            total = 0
            max_width = 0
            for row in ws.iter_rows(values_only=True):
                vals = [_fmt_cell(v) for v in row[:max_cols]]
                while vals and vals[-1] == "":
                    vals.pop()
                if not vals:
                    continue
                total += 1
                if len(vals) > max_width:
                    max_width = len(vals)
                if len(raw_rows) <= max_rows:
                    raw_rows.append(vals)
            if not raw_rows:
                sheets.append({"name": ws.title, "columns": [], "rows": [], "total_rows": 0, "truncated": False})
                continue
            width = max(1, min(max_width, max_cols))
            head = [raw_rows[0][i] if i < len(raw_rows[0]) and raw_rows[0][i] else f"Column {i + 1}" for i in range(width)]
            body = [[r[i] if i < len(r) else "" for i in range(width)] for r in raw_rows[1:]]
            data_total = max(0, total - 1)
            sheets.append({
                "name": ws.title,
                "columns": head,
                "rows": body,
                "total_rows": data_total,
                "truncated": data_total > len(body),
            })
    finally:
        wb.close()
    return {"sheets": sheets}


def format_spreadsheet_markdown(data: dict[str, Any], *, max_rows_per_sheet: int = 200) -> str:
    """Format `read_spreadsheet()` output into clean multi-sheet GFM Markdown tables."""
    blocks: list[str] = []
    for sh in data.get("sheets") or []:
        name = str(sh.get("name") or "Sheet")
        cols = sh.get("columns") or []
        rows = sh.get("rows") or []
        total = int(sh.get("total_rows") or len(rows))
        shown = rows[:max_rows_per_sheet]
        note = f" ({len(shown)} of {total} rows shown)" if total > len(shown) or sh.get("truncated") else f" ({total} rows)"
        blocks.append(f"### {name}{note}")
        if not cols:
            blocks.append("*(Empty sheet)*")
            continue
        header = "| " + " | ".join(_md_escape(c) for c in cols) + " |"
        sep = "| " + " | ".join("---" for _ in cols) + " |"
        body = ["| " + " | ".join(_md_escape(r[i] if i < len(r) else "") for i in range(len(cols))) + " |" for r in shown]
        blocks.append("\n".join([header, sep, *body]))
    return "\n\n".join(blocks) if blocks else "*(Empty workbook)*"


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _xml_text(elem: ET.Element) -> str:
    return "".join(t.text or "" for t in elem.iter() if _local_tag(t.tag) == "t").strip()


def read_docx_markdown(path: Path | str) -> str:
    """Extract `.docx` headings, paragraphs, and tables as clean Markdown using stdlib only."""
    blocks: list[str] = []
    with zipfile.ZipFile(str(path)) as zf:
        raw = zf.read("word/document.xml")
    root = ET.fromstring(raw)
    body = next((el for el in root if _local_tag(el.tag) == "body"), root)
    for child in body:
        tag = _local_tag(child.tag)
        if tag == "p":
            txt = _xml_text(child)
            if not txt:
                continue
            style_el = next((el for el in child.iter() if _local_tag(el.tag) == "pStyle"), None)
            style_val = ""
            if style_el is not None:
                style_val = next((v for k, v in style_el.attrib.items() if _local_tag(k) == "val"), "")
            m = re.search(r"heading\s*([1-6])", style_val, re.I)
            blocks.append(f"{'#' * int(m.group(1))} {txt}" if m else txt)
        elif tag == "tbl":
            tbl_rows: list[list[str]] = []
            for tr in child:
                if _local_tag(tr.tag) != "tr":
                    continue
                cells = [_md_escape(_xml_text(tc)) for tc in tr if _local_tag(tc.tag) == "tc"]
                if any(cells):
                    tbl_rows.append(cells)
            if tbl_rows:
                w = max(len(r) for r in tbl_rows)
                head = [tbl_rows[0][i] if i < len(tbl_rows[0]) else f"Col {i + 1}" for i in range(w)]
                lines = [
                    "| " + " | ".join(head) + " |",
                    "| " + " | ".join("---" for _ in range(w)) + " |",
                    *["| " + " | ".join(r[i] if i < len(r) else "" for i in range(w)) + " |" for r in tbl_rows[1:]],
                ]
                blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def read_pptx_markdown(path: Path | str) -> str:
    """Extract `.pptx` slides as clean Markdown sections using stdlib only."""
    blocks: list[str] = []
    with zipfile.ZipFile(str(path)) as zf:
        slides = sorted(
            (n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
            key=lambda n: int(re.search(r"(\d+)", n).group(1)),  # type: ignore[union-attr]
        )
        for idx, sname in enumerate(slides, 1):
            root = ET.fromstring(zf.read(sname))
            lines = [_xml_text(p) for p in root.iter() if _local_tag(p.tag) == "p"]
            lines = [ln for ln in lines if ln]
            if lines:
                blocks.append(f"### Slide {idx}\n" + "\n".join(f"- {ln}" for ln in lines))
    return "\n\n".join(blocks) if blocks else "*(Empty presentation)*"
