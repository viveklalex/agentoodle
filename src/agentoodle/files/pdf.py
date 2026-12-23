"""The text of a PDF with the addresses behind its words. A link in a PDF lies over the page and is no part of its text: whoever read only the text
lost it, and everything made from it afterwards had lost it too (seven links of a resume, 2026-12-23)."""
from __future__ import annotations

from typing import Any


def _bare(address: str) -> str:
    return address.split("://", 1)[-1].removeprefix("mailto:").removeprefix("tel:").removeprefix("www.").rstrip("/").lower()


def _links(page: Any) -> list[tuple[str, tuple[float, float, float, float]]]:
    out = []
    for a in page.get("/Annots") or []:
        try:
            a = a.get_object()
            uri = str((a.get("/A") or {}).get_object().get("/URI") or "")
            x0, y0, x1, y1 = (float(v) for v in a["/Rect"])
        except Exception:  # noqa: BLE001 - a note or a broken entry is no link
            continue
        if uri:
            out.append((uri, (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))))
    return out


def page_text(page: Any) -> str:
    pieces: list[list[Any]] = []

    def see(text: str, cm: Any, tm: Any, font: Any, size: Any) -> None:
        pieces.append([text, tm[4] * cm[0] + tm[5] * cm[2] + cm[4], tm[4] * cm[1] + tm[5] * cm[3] + cm[5]])
    plain = page.extract_text(visitor_text=see) or ""
    links = _links(page)
    if not links:
        return plain
    whole = "".join(p[0] for p in pieces).split() == plain.split()
    missing = []
    for uri, (x0, y0, x1, y1) in links:
        over = [i for i, (t, x, y) in enumerate(pieces) if t.strip() and x0 - 3 <= x < x1 - 2 and y0 - 3 <= y <= y1 + 1]
        if not over or not whole:
            if _bare(uri) not in plain.lower():
                missing.append(uri)
            continue
        words = "".join(pieces[i][0] for i in over)
        if uri.startswith(("mailto:", "tel:")) and _bare(uri) in words.lower():
            continue                                    # it says so itself
        text, last = pieces[over[-1]][0], over[-1]
        if words.strip().lower().rstrip("/") == _bare(uri):       # the address is written there without its beginning: whole in its place
            for i in over[:-1]:
                pieces[i][0] = ""
            pieces[last][0] = words.replace(words.strip(), uri, 1)
        elif uri not in words:
            body = text.rstrip()
            pieces[last][0] = f"{body} <{uri}>{text[len(body):]}"
    text = "".join(p[0] for p in pieces) if whole else plain
    return text + ("\n\nLinks on this page, behind words of the text above: " + ", ".join(dict.fromkeys(missing)) if missing else "")


def read(source: Any, pages: int | None = None) -> tuple[str, int]:
    """(text, number of pages) of a path or an open file. ImportError without pypdf."""
    from pypdf import PdfReader

    reader = PdfReader(source)
    return "\n".join(page_text(p) for p in reader.pages[:pages]), len(reader.pages)
