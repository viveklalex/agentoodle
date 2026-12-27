"""The words of a picture with their places, read on this computer by Tesseract. It stands in while no model that sees can be reached (NVIDIA refused every picture on
25 and 26 December 2026): an agent then still reads what is written on a page, a chart or a screen instead of getting nothing."""
from __future__ import annotations

import asyncio
import base64
import shutil
import subprocess


APART = 1.6                  # heights of a line between two words that do not belong together


def _lines(tsv: str) -> list[str]:
    return [_told(v) for v in _pieces(tsv)]


def _told(v: dict) -> str:
    return f"({v['left']},{v['top']})-({v['right']},{v['bottom']}): {' '.join(v['words'])}"


def _as_it_stands(pieces: list[dict]) -> str:
    """The words set out as on the screen: what is beside, above or under what. From places in numbers alone the name over an open chat was not understood as its name (2026-12-27)."""
    if not pieces:
        return ""
    letter = max(1.0, sum(v["right"] - v["left"] for v in pieces) / sum(len(" ".join(v["words"])) for v in pieces))
    rows: list[list[dict]] = []
    for v in sorted(pieces, key=lambda v: v["top"] + v["bottom"]):
        middle = (v["top"] + v["bottom"]) / 2
        if rows and middle <= sum(p["bottom"] for p in rows[-1]) / len(rows[-1]):
            rows[-1].append(v)
        else:
            rows.append([v])
    out = []
    for row in rows:
        line = ""
        for v in sorted(row, key=lambda v: v["left"]):
            at = round(v["left"] / letter)
            line = line.ljust(at) if len(line) < at else line + "  "
            line += " ".join(v["words"])
        out.append(line)
    return "\n".join(out)


def _pieces(tsv: str) -> list[dict]:
    found: dict[tuple[str, ...], dict] = {}
    for row in tsv.splitlines()[1:]:
        cells = row.split("\t")
        if len(cells) < 12 or not cells[11].strip() or float(cells[10]) < 0:
            continue
        left, top, width, height = (int(c) for c in cells[6:10])
        row_of = tuple(cells[1:5])
        while (line := found.get(row_of)) and left - line["right"] > APART * max(height, line["bottom"] - line["top"]):
            row_of = (*row_of, "")                       # far to the right of it: another column. The name over an open chat stood in one line with the heading of the list beside it (2026-12-27)
        line = found.setdefault(row_of, {"words": [], "left": left, "top": top, "right": 0, "bottom": 0})
        line["words"].append(cells[11].strip())
        line.update(left=min(line["left"], left), top=min(line["top"], top), right=max(line["right"], left + width), bottom=max(line["bottom"], top + height))
    return sorted(found.values(), key=lambda v: (v["top"], v["left"]))


def _words(image: str) -> list[str]:
    try:
        data = base64.b64decode(image.split(",", 1)[-1])
        first, second = (_pieces(subprocess.run(["tesseract", "stdin", "stdout", "--psm", way, "tsv"], input=data, capture_output=True, timeout=120).stdout.decode("utf-8", "replace"))
                        for way in ("6", "11"))               # as rows of text, and piece by piece: each finds what the other overlooks
        said = " ".join(" ".join(v["words"]) for v in first)
        more = [v for v in second if " ".join(v["words"]) not in said]
        return ["As it stands there:\n" + _as_it_stands(second or first) + "\n\nEach line with its place:", *map(_told, first), *(f"{_told(v)}   (second reading)" for v in more)] if first or second else []
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


async def words(images: list[str]) -> str:
    """Every line of text in the pictures as (left,top)-(right,bottom): text; "" when there is none or it cannot be read here."""
    if not shutil.which("tesseract"):
        return ""
    read = await asyncio.gather(*(asyncio.to_thread(_words, i) for i in images))
    if not any(read):
        return ""
    return ("[read on this computer, without a model that sees: only the words, set out as they stand in the picture, and each line with its place in pixels; where a second reading differs, look closer. Colours, shapes and photos are not told; "
            "a program can measure those in the file]\n" + "\n\n".join((f"Picture {n}:\n" if len(read) > 1 else "") + "\n".join(r) for n, r in enumerate(read, 1)))
