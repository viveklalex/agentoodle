"""Tests for universal readable side-card file previews (Excel, Word, PowerPoint, CSV/TSV, code/text)."""
from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agentoodle.files import preview
from agentoodle.mcp_servers import local_files


def test_read_spreadsheet_and_format_markdown(tmp_path):
    from openpyxl import Workbook

    fp = tmp_path / "AI_News_2026-12-28.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "AI News"
    ws.append(["Headline", "Source", "Active"])
    ws.append(["Model A launched | fast", "TechSite", "Yes"])
    ws.append(["Model B updated", "Blog", "No"])
    ws2 = wb.create_sheet("Summary")
    ws2.append(["Metric", "Value"])
    ws2.append(["Total", 2])
    wb.save(fp)

    data = preview.read_spreadsheet(fp)
    assert len(data["sheets"]) == 2
    assert data["sheets"][0]["name"] == "AI News"
    assert data["sheets"][0]["columns"] == ["Headline", "Source", "Active"]
    assert data["sheets"][0]["total_rows"] == 2
    assert data["sheets"][1]["rows"] == [["Total", "2"]]

    md = preview.format_spreadsheet_markdown(data)
    assert "### AI News (2 rows)" in md
    assert "| Headline | Source | Active |" in md
    assert "Model A launched \\| fast" in md  # embedded pipe escaped so GFM table stays intact

    text, how = local_files.read_text(fp)
    assert how == "spreadsheet"
    assert text is not None and "| Headline | Source | Active |" in text


def test_read_docx_and_pptx_markdown_stdlib_only(tmp_path):
    docx_fp = tmp_path / "spec.docx"
    doc_xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body>'
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Project Brief</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Overview paragraph.</w:t></w:r></w:p>'
        '<w:tbl>'
        '<w:tr><w:tc><w:p><w:r><w:t>Name</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Status</w:t></w:r></w:p></w:tc></w:tr>'
        '<w:tr><w:tc><w:p><w:r><w:t>Alpha</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Done</w:t></w:r></w:p></w:tc></w:tr>'
        '</w:tbl>'
        '</w:body></w:document>'
    )
    with zipfile.ZipFile(docx_fp, "w") as zf:
        zf.writestr("word/document.xml", doc_xml)
    md = preview.read_docx_markdown(docx_fp)
    assert "# Project Brief" in md
    assert "Overview paragraph." in md
    assert "| Name | Status |" in md and "| Alpha | Done |" in md

    pptx_fp = tmp_path / "deck.pptx"
    s1 = '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Q4 Results</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>'
    with zipfile.ZipFile(pptx_fp, "w") as zf:
        zf.writestr("ppt/slides/slide1.xml", s1)
    pmd = preview.read_pptx_markdown(pptx_fp)
    assert "### Slide 1" in pmd and "- Q4 Results" in pmd


def test_an_agent_gets_every_row_column_and_formula_and_the_card_says_what_it_leaves_out(tmp_path):
    from openpyxl import Workbook

    fp = tmp_path / "big.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append([f"C{n}" for n in range(60)])
    for r in range(1200):
        ws.append([f"r{r}c{c}" for c in range(60)])
    ws.append(["Total", "=SUM(A1:A9)"])
    wb.save(fp)
    text, _ = local_files.read_text(fp)
    assert "r1199c59" in text and "=SUM(A1:A9)" in text and "(1201 rows)" in text
    card = preview.read_spreadsheet(fp)["sheets"][0]
    assert card["truncated"] and len(card["rows"]) == 500 and (len(card["columns"]), card["total_columns"]) == (40, 60)


def test_notes_footnotes_fields_and_line_breaks_are_read(tmp_path):
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    docx, pptx = tmp_path / "a.docx", tmp_path / "a.pptx"
    with zipfile.ZipFile(docx, "w") as zf:
        zf.writestr("word/document.xml", f'<w:document {w}><w:body><w:sdt><w:sdtContent><w:p><w:r><w:t>Name</w:t><w:tab/><w:t>Anna</w:t><w:br/><w:t>Berlin</w:t></w:r></w:p></w:sdtContent></w:sdt></w:body></w:document>')
        zf.writestr("word/footnotes.xml", f"<w:footnotes {w}><w:footnote><w:p><w:r><w:t>See page 9</w:t></w:r></w:p></w:footnote></w:footnotes>")
    text = preview.read_docx_markdown(docx)
    assert "Name\tAnna\nBerlin" in text and "See page 9" in text
    a = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
    with zipfile.ZipFile(pptx, "w") as zf:
        zf.writestr("ppt/slides/slide1.xml", f"<s {a}><a:p><a:r><a:t>Title</a:t></a:r></a:p></s>")
        zf.writestr("ppt/slides/_rels/slide1.xml.rels", '<R><r Target="../notesSlides/notesSlide7.xml"/><r Target="../charts/chart2.xml"/></R>')
        zf.writestr("ppt/notesSlides/notesSlide7.xml", f"<s {a}><a:p><a:r><a:t>Say hello</a:t></a:r></a:p></s>")
        zf.writestr("ppt/charts/chart2.xml", '<c:c xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"><c:val><c:v>42</c:v><c:v>43</c:v></c:val></c:c>')
    text = preview.read_pptx_markdown(pptx)
    assert "Title" in text and "Say hello" in text and "42 43" in text


def test_text_kind_map_and_chat_js_syntax():
    for ext in (".xlsx", ".xlsm"):
        assert ext in preview.SPREADSHEET_SUFFIXES
    for ext in (".md", ".csv", ".tsv", ".json", ".py", ".ts", ".yaml", ".xml", ".toml", ".ps1", ".sh", ".sql", ".txt", ".log"):
        assert ext in preview.TEXT_KIND_MAP
    if shutil.which("node"):
        proc = subprocess.run(["node", "--check", str(ROOT / "src" / "agentoodle" / "static" / "chat.js")], capture_output=True, text=True, timeout=10)
        assert proc.returncode == 0, proc.stderr
