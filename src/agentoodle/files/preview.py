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


def _written_by_a_program(path: Path | str) -> bool:
    """Whether a sheet has formulas without a result: a file made by a program and never opened in Excel holds only the formula, and its cells looked empty."""
    with zipfile.ZipFile(str(path)) as zf:
        for item in zf.infolist():
            if re.fullmatch(r"xl/worksheets/[^/]+\.xml", item.filename):
                raw = zf.read(item)
                if re.search(rb"</f>\s*(?:<v\s*/>|<v>\s*</v>)?\s*</c>", raw):
                    return True
    return False


def read_spreadsheet(path: Path | str, *, max_rows: int | None = 500, max_cols: int | None = 40) -> dict[str, Any]:
    """The sheets of `.xlsx`/`.xlsm` with what stands in the cells. The limits are for the card on the page; None reads all of it."""
    from openpyxl import load_workbook

    wb = load_workbook(str(path), read_only=True, data_only=True)
    formulas = load_workbook(str(path), read_only=True, data_only=False) if _written_by_a_program(path) else None
    sheets: list[dict[str, Any]] = []
    try:
        for ws in wb.worksheets:
            raw_rows: list[list[str]] = []
            total = 0
            max_width = 0
            told = formulas[ws.title].iter_rows(values_only=True) if formulas is not None else None
            for row in ws.iter_rows(values_only=True):
                if told is not None:
                    row = [v if v is not None else w for v, w in zip(row, next(told, row))]
                vals = [_fmt_cell(v) for v in row]
                while vals and vals[-1] == "":
                    vals.pop()
                if not vals:
                    continue
                total += 1
                max_width = max(max_width, len(vals))
                if max_rows is None or len(raw_rows) <= max_rows:
                    raw_rows.append(vals[:max_cols])
            if not raw_rows:
                sheets.append({"name": ws.title, "columns": [], "rows": [], "total_rows": 0, "truncated": False})
                continue
            width = max_width if max_cols is None else min(max_width, max_cols)
            head = [raw_rows[0][i] if i < len(raw_rows[0]) and raw_rows[0][i] else f"Column {i + 1}" for i in range(width)]
            body = [[r[i] if i < len(r) else "" for i in range(width)] for r in raw_rows[1:]]
            data_total = max(0, total - 1)
            sheets.append({
                "name": ws.title,
                "columns": head,
                "rows": body,
                "total_rows": data_total,
                "total_columns": max_width,
                "truncated": data_total > len(body) or max_width > width,
            })
    finally:
        wb.close()
        if formulas is not None:
            formulas.close()
    return {"sheets": sheets}


def format_spreadsheet_markdown(data: dict[str, Any]) -> str:
    """`read_spreadsheet()` as text: one table for each sheet, with every row it was given."""
    blocks: list[str] = []
    for sh in data.get("sheets") or []:
        cols, rows = sh.get("columns") or [], sh.get("rows") or []
        total = int(sh.get("total_rows") or len(rows))
        blocks.append(f"### {sh.get('name') or 'Sheet'} ({f'{len(rows)} of {total} rows shown' if total > len(rows) else f'{total} rows'})")
        if not cols:
            blocks.append("*(Empty sheet)*")
            continue
        lines = ["| " + " | ".join(_md_escape(c) for c in cols) + " |", "| " + " | ".join("---" for _ in cols) + " |"]
        lines += ["| " + " | ".join(_md_escape(r[i] if i < len(r) else "") for i in range(len(cols))) + " |" for r in rows]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) if blocks else "*(Empty workbook)*"


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _pieces(elem: ET.Element) -> Any:
    """The text in order, with its tabs and line breaks. A drawing often stands twice, once more for old programs: only the first counts."""
    tag = _local_tag(elem.tag)
    if tag == "Fallback":
        return
    if tag in {"t", "v"}:
        yield elem.text or ""
    elif tag == "tab" and not len(elem) and not elem.attrib:
        yield "\t"
    elif tag in {"br", "cr"}:
        yield "\n"
    for child in elem:
        yield from _pieces(child)


def _xml_text(elem: ET.Element) -> str:
    return "".join(_pieces(elem)).strip()


def _lines(root: ET.Element) -> list[str]:
    """Every paragraph with text; where a part has none (a chart), its values."""
    said = [_xml_text(p) for p in root.iter() if _local_tag(p.tag) == "p"]
    said += [" ".join(v.text for v in ser.iter() if _local_tag(v.tag) == "v" and v.text) for ser in root.iter() if _local_tag(ser.tag) in {"tx", "cat", "val", "xVal", "yVal"} and not any(_local_tag(p.tag) == "p" for p in ser.iter())]
    return [line for line in said if line]


_WRAPPED = {"sdt", "sdtContent", "ins", "smartTag", "customXml"}                   # a form field, a table of contents, an accepted change: what is inside is text like any other


def _inside(elem: ET.Element, what: str) -> Any:
    """The rows of this table, or the cells of this row; not those of a table inside it."""
    for child in elem:
        if _local_tag(child.tag) == what:
            yield child
        elif _local_tag(child.tag) in _WRAPPED:
            yield from _inside(child, what)


def _docx_blocks(body: ET.Element) -> list[str]:
    blocks: list[str] = []
    for child in body:
        tag = _local_tag(child.tag)
        if tag in _WRAPPED:
            blocks += _docx_blocks(child)
        elif tag == "p":
            txt = _xml_text(child)
            if not txt:
                continue
            style_el = next((el for el in child.iter() if _local_tag(el.tag) == "pStyle"), None)
            style_val = next((v for k, v in style_el.attrib.items() if _local_tag(k) == "val"), "") if style_el is not None else ""
            m = re.search(r"heading\s*([1-6])", style_val, re.I)
            blocks.append(f"{'#' * int(m.group(1))} {txt}" if m else txt)
        elif tag == "tbl":
            rows = [[_md_escape("\n".join(_docx_blocks(tc))) for tc in _inside(tr, "tc")] for tr in _inside(child, "tr")]
            rows = [r for r in rows if any(r)]
            if rows:
                w = max(len(r) for r in rows)
                rows = [r + [""] * (w - len(r)) for r in rows]
                blocks.append("\n".join(["| " + " | ".join(rows[0]) + " |", "| " + " | ".join("---" for _ in range(w)) + " |", *("| " + " | ".join(r) + " |" for r in rows[1:])]))
    return blocks


def read_docx_markdown(path: Path | str) -> str:
    """A `.docx` as Markdown: headings, paragraphs and tables, then what stands beside the text (headers, footers, notes, comments)."""
    with zipfile.ZipFile(str(path)) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
        blocks = _docx_blocks(next((el for el in root if _local_tag(el.tag) == "body"), root))
        beside: dict[str, list[str]] = {}
        for name in sorted(zf.namelist()):
            if m := re.fullmatch(r"word/(header|footer|footnotes|endnotes|comments)\d*\.xml", name):
                beside.setdefault(m.group(1), []).extend(line for line in _lines(ET.fromstring(zf.read(name))) if line not in beside.get(m.group(1), []))
    blocks += [f"### {what.capitalize()}\n" + "\n".join(f"- {line}" for line in lines) for what, lines in beside.items() if lines]
    return "\n\n".join(blocks)


def read_pptx_markdown(path: Path | str) -> str:
    """A `.pptx` slide by slide, with the speaker's notes and the figures of its charts and drawings."""
    blocks: list[str] = []
    with zipfile.ZipFile(str(path)) as zf:
        names = set(zf.namelist())
        slides = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=lambda n: int(re.search(r"(\d+)", n).group(1)))  # type: ignore[union-attr]
        for idx, name in enumerate(slides, 1):
            lines = [f"- {line}" for line in _lines(ET.fromstring(zf.read(name)))]
            rels = name.replace("slides/", "slides/_rels/") + ".rels"
            for target in re.findall(r'Target="\.\./((?:notesSlides|charts|diagrams)/[^"]+\.xml)"', zf.read(rels).decode("utf-8", "replace")) if rels in names else []:
                what = "Notes" if target.startswith("notes") else "Chart" if target.startswith("charts/chart") else "Drawing" if target.startswith("diagrams/data") else ""
                if what and f"ppt/{target}" in names and (more := _lines(ET.fromstring(zf.read(f"ppt/{target}")))):
                    lines += [f"{what}:", *(f"- {line}" for line in more)]
            if lines:
                blocks.append(f"### Slide {idx}\n" + "\n".join(lines))
    return "\n\n".join(blocks) if blocks else "*(Empty presentation)*"
