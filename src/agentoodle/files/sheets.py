"""Workbooks whose formulas have no saved result. A program that writes a workbook puts down the formula only; the result is there once Excel has opened and saved it.
Read for its values, such a cell comes back empty: 53 formulas were reported to a person as missing data (2026-12-26)."""
from __future__ import annotations

from typing import Any, Iterator


def _pairs(source: Any, sheet: str | None = None) -> Iterator[tuple[str, tuple, tuple]]:
    """(sheet, values, the same row as it was written) for every row."""
    from openpyxl import load_workbook

    again = (lambda: source.seek(0)) if hasattr(source, "seek") else (lambda: None)
    values = load_workbook(source, read_only=True, data_only=True)
    again()
    written = load_workbook(source, read_only=True)
    try:
        for ws in [values[sheet]] if sheet else values.worksheets:
            for a, b in zip(ws.iter_rows(values_only=True), written[ws.title].iter_rows(values_only=True)):
                yield ws.title, a, b
    finally:
        values.close()
        written.close()


def _open(value: Any, written: Any) -> bool:
    return value is None and written is not None


def rows(source: Any, sheet: str | None = None) -> Iterator[tuple[str, tuple]]:
    """(sheet, row) with the saved values, and the formula itself where it has no saved result."""
    for name, values, written in _pairs(source, sheet):
        yield name, tuple(getattr(w, "text", w) if _open(v, w) else v for v, w in zip(values, written))


def without_result(source: Any) -> dict[str, int]:
    """Sheet -> how many of its formulas have no saved result."""
    found: dict[str, int] = {}
    for name, values, written in _pairs(source):
        if n := sum(_open(v, w) for v, w in zip(values, written)):
            found[name] = found.get(name, 0) + n
    return found
