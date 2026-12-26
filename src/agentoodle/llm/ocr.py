"""The words of a picture with their places, read on this computer by Tesseract. It stands in while no model that sees can be reached (NVIDIA refused every picture on
25 and 26 December 2026): an agent then still reads what is written on a page, a chart or a screen instead of getting nothing."""
from __future__ import annotations

import asyncio
import base64
import shutil
import subprocess


def _lines(tsv: str) -> list[str]:
    found: dict[tuple[str, ...], dict] = {}
    for row in tsv.splitlines()[1:]:
        cells = row.split("\t")
        if len(cells) < 12 or not cells[11].strip() or float(cells[10]) < 0:
            continue
        left, top, width, height = (int(c) for c in cells[6:10])
        line = found.setdefault(tuple(cells[1:5]), {"words": [], "left": left, "top": top, "right": 0, "bottom": 0})
        line["words"].append(cells[11].strip())
        line.update(left=min(line["left"], left), top=min(line["top"], top), right=max(line["right"], left + width), bottom=max(line["bottom"], top + height))
    return [f"({v['left']},{v['top']})-({v['right']},{v['bottom']}): {' '.join(v['words'])}" for v in sorted(found.values(), key=lambda v: (v["top"], v["left"]))]


def _words(image: str) -> list[str]:
    try:
        data = base64.b64decode(image.split(",", 1)[-1])
        rows, single = (_lines(subprocess.run(["tesseract", "stdin", "stdout", "--psm", way, "tsv"], input=data, capture_output=True, timeout=120).stdout.decode("utf-8", "replace"))
                        for way in ("6", "11"))               # as rows of text, and piece by piece: each finds what the other overlooks
        said = " ".join(r.split(": ", 1)[1] for r in rows)
        return [*rows, *(f"{s}   (second reading)" for s in single if s.split(": ", 1)[1] not in said)]
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


async def words(images: list[str]) -> str:
    """Every line of text in the pictures as (left,top)-(right,bottom): text; "" when there is none or it cannot be read here."""
    if not shutil.which("tesseract"):
        return ""
    read = await asyncio.gather(*(asyncio.to_thread(_words, i) for i in images))
    if not any(read):
        return ""
    return ("[read on this computer, without a model that sees: only the words, each line with its place in the picture in pixels; where a second reading differs, look closer. Colours, shapes and photos are not told; "
            "a program can measure those in the file]\n" + "\n\n".join((f"Picture {n}:\n" if len(read) > 1 else "") + "\n".join(r) for n, r in enumerate(read, 1)))
