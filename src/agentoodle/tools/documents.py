"""A Markdown text as a document to send: PDF or Word. Real text (searchable, readable for other programs), no pictures of it.

PDF is set by PyMuPDF in the Python sandbox, Word by pandoc; both come with the platform.
"""
from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

KINDS = {"pdf", "docx"}
OFFICE = {"doc", "xls", "xlsx", "xlsm", "ppt", "pptx", "odt", "ods", "odp", "epub"}        # packed files, which the built-in table of file types does not know

_PDF = '''
import io, markdown, pymupdf

CSS = """body{font-family:sans-serif;font-size:%(b).2fpt;line-height:1.25;color:#1a1a1a}
h1{font-size:%(h1).2fpt;margin:0 0 2pt 0}h2{font-size:%(h2).2fpt;margin:7pt 0 2pt 0;color:#1f3a5f}h3{font-size:%(h3).2fpt;margin:5pt 0 1pt 0}
p{margin:0 0 3pt 0}ul,ol{margin:0 0 3pt 0;padding-left:14pt}li{margin:0 0 1pt 0}
table{border-collapse:collapse}td,th{border:0.5pt solid #999;padding:2pt 4pt}code,pre{font-family:monospace;font-size:%(c).2fpt}a{color:#1f4e9e}"""

def run(markdown_text, target, max_pages=0):
    html = markdown.markdown(markdown_text, extensions=["tables", "fenced_code", "sane_lists"])
    page, pages = pymupdf.paper_rect("a4"), 0
    size, edge = 10.5, 48
    while True:
        story = pymupdf.Story(html=html, user_css=CSS % {"b": size, "h1": size * 1.7, "h2": size * 1.15, "h3": size * 1.03, "c": size * .9})
        doc = story.write_with_links(lambda n, filled: (page, page + (edge, edge * .8, -edge, -edge * .8), None))
        pages = doc.page_count
        # A table that is wider than the page was cut off at its edge: such a document lies on its side, and gets smaller when that is not enough.
        wide = any(w[2] > page.width - edge + 2 for p in doc for w in p.get_text("words", flags=0))
        if wide and page.width < page.height:
            page = pymupdf.paper_rect("a4-l")
            continue
        if wide and size > 6.6:
            size, edge = size - 0.3, max(24, edge - 2)
            continue
        if not max_pages or pages <= max_pages or size <= 8.6:
            break
        size, edge = size - 0.3, max(34, edge - 2)
    doc.save(target, garbage=3, deflate=True)
    return {"pages": pages, "font_size": round(size, 1)}
'''


_KEPT = re.compile(r"(```.*?```|`[^`\n]*`|!?\[[^\]\n]*\]\([^)\n]*\)|<[^>\n]+>)", re.S)
_FILE = re.compile(r"(?<![^\s|(\"'*])(?:[A-Za-z]:|~|\.{1,2})?[\\/][^\s|*]*_[^\s|*]*")          # the place of a file: "_-_Data_" in a name is no emphasis, it lost its underscores
_MAIL = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
_WEB = r"https?://[^\s<>()\[\]|]+"
_BARE = r"(?:[a-z0-9-]{2,}\.)+[a-z]{2,}/[^\s<>()\[\]|]*|(?:[a-z0-9-]{2,}\.){2,}[a-z]{2,}"          # a name with one dot and nothing behind it may be a product (Node.js)


def with_links(text: str) -> str:
    """Addresses that stand in the text as plain words can be clicked in the document. What is already a link, or code, stays as it is."""
    def link(m: re.Match[str]) -> str:
        said = m.group(0).rstrip(".,;:!?*_")
        rest = m.group(0)[len(said):]
        shown = re.sub(r"^https?://(?:www\.)?", "", said).rstrip("/")
        return f"[{shown}]({'mailto:' if '@' in said and '/' not in said else '' if '://' in said else 'https://'}{said}){rest}"
    find = re.compile(rf"(?<![\w@/.-])(?:{_WEB}|{_MAIL}|{_BARE})(?![\w@])", re.I)
    text = re.sub(r"(?<![\[(<`])([^\s\[\]<>`]+) <(https?://[^>\s]+)>", r"[\1](\2)", text)         # a link as the reader of a PDF writes it: word <address>
    parts = _KEPT.split(re.sub(r"<(https?://[^>\s]+)>", r"\1", text))
    return "".join(p if i % 2 else find.sub(link, _FILE.sub(lambda m: re.sub(r"(?<!\\)_", r"\\_", m.group()), p)) for i, p in enumerate(parts))


def with_lines(text: str) -> str:
    """Lines written one under the other stay so: "Name", "Address", "Skills: ..." became one paragraph. Prose that was only wrapped at a width flows on."""
    out, code = [], False
    for block in re.split(r"(\n\s*\n)", text):
        lines = block.split("\n")
        fenced = sum(x.lstrip().startswith("```") for x in lines)
        if not code and not fenced and len(lines) > 1 and block.strip() and not re.match(r"\s*(#{1,6} |[-*+] |\d+[.)] |\||>|    )", block):
            long = [len(x) for x in lines[:-1]]
            if not (min(long) >= 60 and max(long) - min(long) <= 20):
                lines = [x.rstrip() + "  " if x.strip() and i < len(lines) - 1 else x for i, x in enumerate(lines)]
        code ^= bool(fenced % 2)
        out.append("\n".join(lines))
    return "".join(out)


async def write(kind: str, text: str, target: Path, max_pages: int = 0) -> dict[str, Any]:
    """Writes `target`; returns what is known about it ({"pages": n} for a PDF). Raises with the reason when it cannot."""
    text = with_lines(with_links(text))
    target.parent.mkdir(parents=True, exist_ok=True)
    if kind == "docx":
        tool = shutil.which("pandoc")
        if not tool:
            raise RuntimeError("Word files need pandoc, which is not installed here; save it as PDF or Markdown instead")
        done = await asyncio.to_thread(subprocess.run, [tool, "-f", "gfm", "-t", "docx", "-o", str(target)], input=text.encode("utf-8"),
                                       capture_output=True, timeout=60)
        if done.returncode:
            raise RuntimeError(f"pandoc: {done.stderr.decode('utf-8', 'replace')[:300]}")
        return {}
    from agentoodle.tools import custom

    result = await asyncio.to_thread(custom.execute, _PDF, {"markdown_text": text, "target": str(target.resolve()), "max_pages": max_pages}, 90)
    if not result.get("ok") or not target.is_file():
        raise RuntimeError(f"the PDF could not be made: {str(result.get('error') or result)[:300]}")
    return dict(result.get("result") or {}) if isinstance(result.get("result"), dict) else {}
