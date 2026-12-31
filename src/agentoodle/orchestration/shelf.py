"""Results that are too long for the model: the whole of it is kept, the agent gets a part and a reference, and reads or searches the rest.

What others do was read first (2026-12-23): Claude Code saves a long tool result to a file and shows the path; Anthropic's agents "pass lightweight
references"; Deep Agents write it to a store and show a preview; OpenClaw trims old results and keeps the whole talk on disk. Before, an agent here
got the beginning and the rest was gone, unless the tool was called again.

A reference is made from the text itself: the same text kept twice is one file, and one job cannot read what another one kept.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)
JOB: ContextVar[str] = ContextVar("shelf_job", default="")
MOST = 20_000_000          # characters of one result
JOB_MOST = 300_000_000     # bytes on disk for one job
DAYS = 7
ROOM = 500_000_000         # bytes the disk keeps free for everything else
TOOL = "result_read"
_WINDOW = 700
_RECORDS = "RECORDS\n"
# Written beside the work: the disk is a slow share, and everybody in the worker waited up to 1.5 s for each long result (2026-12-26). Until it is there, it is read from here; one that
# could not be written stays here. The pool is waited for when the program ends.
_WRITER = ThreadPoolExecutor(1, thread_name_prefix="shelf")
_ON_THE_WAY: dict[tuple[str, str], str] = {}
_SIZES: dict[str, int] = {}
_TOLD: set[str] = set()
_LOCK = threading.Lock()


def _root() -> Path:
    from agentoodle.config import get_settings

    return get_settings().workspace_dir.resolve().parent / "data" / "results"


def _folder(job: Any) -> Path | None:
    try:
        return _root() / str(UUID(str(job)))
    except ValueError:
        return None


def _tidy() -> None:
    """Jobs that ended long ago do not need their results any more; the disk is small."""
    for old in _root().glob("*"):
        if old.is_dir() and time.time() - old.stat().st_mtime > DAYS * 86400:
            shutil.rmtree(old, ignore_errors=True)


def keep(text: str, job: Any = None) -> str:
    """The reference of the text, or "" when it cannot be kept (outside a job, no room): the caller then says that the rest is gone."""
    folder = _folder(job or JOB.get())
    if folder is None or not text:
        return ""
    ref = "r" + hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:10]
    here, file = (folder.name, ref), folder / f"{ref}.gz"
    try:
        if here in _ON_THE_WAY or file.is_file():
            return ref
        if folder.name not in _SIZES:                          # the first of this job here
            if not folder.is_dir():
                folder.mkdir(parents=True, exist_ok=True)
                _WRITER.submit(_tidy)
            _SIZES[folder.name] = sum(f.stat().st_size for f in folder.glob("*.gz"))
        if len(text) > MOST or _SIZES[folder.name] > JOB_MOST:
            return ""
    except OSError:
        return ""
    with _LOCK:
        _ON_THE_WAY[here] = text
    _WRITER.submit(_write, here, file, text)
    return ref


def written() -> None:
    """Come back when all that was kept so far stands on the disk."""
    _WRITER.submit(lambda: None).result()


def _write(here: tuple[str, str], file: Path, text: str) -> None:
    """On a disk that is nearly full nothing is written: the text stays in memory, where it can be read as well, and goes to the disk as soon as there is room. It was cut off for good before, and
    nobody was told that the disk was the reason (2026-12-31)."""
    if here not in _ON_THE_WAY:
        return                                                 # written meanwhile
    try:
        if shutil.disk_usage(file.parent).free < ROOM:
            if here[0] not in _TOLD:
                _TOLD.add(here[0])
                logger.warning("the disk is nearly full: long results of job %s stay in memory", here[0])
            return
        small = gzip.compress(text.encode("utf-8", "replace"), 5)
        file.parent.mkdir(parents=True, exist_ok=True)
        part = file.with_name(f"{here[1]}.{time.monotonic_ns()}.part")
        part.write_bytes(small)
        part.replace(file)
    except OSError:
        logger.exception("a long result could not be written; it is kept in memory")
        return
    with _LOCK:
        _SIZES[here[0]] = _SIZES.get(here[0], 0) + len(small)
        _ON_THE_WAY.pop(here, None)
        waiting = next(iter(_ON_THE_WAY.items()), None)
    if waiting:                                                # one that had no room before
        (job, ref), rest = waiting
        _WRITER.submit(_write, (job, ref), _root() / job / f"{ref}.gz", rest)


def any_kept(job: Any) -> bool:
    folder = _folder(job)
    return bool(folder and (any(name == folder.name for name, _ in list(_ON_THE_WAY)) or folder.is_dir() and next(folder.glob("*.gz"), None)))


def how(ref: str) -> str:
    return f"The whole is kept: {TOOL} with ref \"{ref}\" and find (words to look for) or start (a position) gives you any part of it, take (words next to a number) the lowest, highest, sum and average over all its lines"


def shown(text: str, room: int, job: Any = None) -> str:
    """What the model gets of a long text: its beginning, its end and the way to the rest. A text that fits stays as it is."""
    if len(text) <= room:
        return text
    ref = keep(text, job)
    if not ref:
        return text[:room] + (f"\n…[cut here: {len(text) - room} more characters exist. Call this tool again for the part you "
                              "need (a next offset, a smaller range, a search word) before saying anything about it.]")
    tail = room // 5
    return (f"{text[:room - tail]}\n…[LONG RESULT: {len(text)} characters, {len(text) - room} of them left out here. {how(ref)}. Look there before you say that "
            f"something is not in it, and before you count or list all of it.]…\n{text[-tail:]}")


def keep_records(records: list[dict[str, Any]], job: Any = None) -> str:
    """Many results under one reference, each with what is known about it: {"from", "about", "state", "files", "text"}. A place that is found
    then says whose it is (of a thousand results the right three were found, and nobody could tell from which agents they were, 2026-12-23)."""
    return keep(_RECORDS + json.dumps([{k: v for k, v in r.items() if v not in (None, "", [])} for r in records], ensure_ascii=False), job)


def _load(job: Any, ref: str) -> str | None:
    folder = _folder(job)
    if folder is not None and (text := _ON_THE_WAY.get((folder.name, str(ref)))) is not None:
        return text
    file = folder / f"{ref}.gz" if folder and re.fullmatch(r"r[0-9a-f]{10}", str(ref or "")) else None
    return gzip.decompress(file.read_bytes()).decode("utf-8", "replace") if file is not None and file.is_file() else None


def whole(job: Any, ref: Any) -> str | None:
    """All of a kept text; None when it is gone."""
    return _load(job, str(ref)) if ref else None


def _low(text: str) -> str:
    return text.lower() if len(text.lower()) == len(text) else text                     # a few letters change their length in small print


def _hits(piece: str, words: list[str], phrase: str) -> int:
    """How many of the words stand in it; all of them side by side count double."""
    hits = sum(bool(re.search(rf"\b{re.escape(w)}", piece)) for w in words)
    return hits + (len(words) if hits and phrase in " ".join(piece.split()) else 0)


def _in_records(records: list[dict[str, Any]], ref: str, find: str, who: str, start: int, room: int) -> dict[str, Any]:
    plain = lambda x: " ".join(re.findall(r"\w+", str(x or "").lower()))  # noqa: E731
    out: dict[str, Any] = {"ok": True, "ref": ref, "results": len(records)}
    if who:
        mine = [r for r in records if plain(r.get("from")) == plain(who)] or [r for r in records if plain(who) and f" {plain(who)} " in f" {plain(r.get('from'))} "]
        if not mine:
            return {**out, "found": 0, "note": f"None of them is from \"{who[:80]}\"."}
        records = mine
    words = list(dict.fromkeys(re.findall(r"\w+", find.lower())))
    if words:
        phrase = " ".join(find.lower().split())
        rated = [(n, i) for i, r in enumerate(records) if (n := _hits(_low(json.dumps(r, ensure_ascii=False)), words, phrase))]
        if not rated:
            return {**out, "found": 0, "note": "None of these words is in any of the results."}
        best = max(n for n, _ in rated)
        named = [records[i] for _, i in rated if f" {plain(find)} " in f" {plain(records[i].get('from'))} "]
        if named and len(named) < len(rated):              # "734" is the agent of that number, not every price of 734
            out["also"] = f"The words stand in the text of {len(rated) - len(named)} other results too; ask for them with more words."
        records = named or [records[i] for n, i in sorted(rated, key=lambda x: (-x[0], x[1])) if n >= max(1, best // 2)]
        out["found_in"] = [str(r.get("from")) for r in records[start:start + 100]]
    # Of several only the place itself: with a thousand characters around each, the model overlooked one of three.
    each, shown_, used = max(300, min(room, _WINDOW if words and len(records) > 1 else room, room // max(1, len(records)) - 120)), [], 0
    for r in records[start:]:
        text = str(r.get("text") or "")
        at = 0
        if len(text) > each and words:
            low = _low(text)
            at = -max((_hits(low[i:i + each], words, phrase), -i) for i in range(0, len(text), max(1, each // 2)))[1]
        row = {**{k: v for k, v in r.items() if k != "text"}, "text": ("…" if at else "") + text[at:at + each] + ("…" if at + each < len(text) else "")}
        used += len(json.dumps(row, ensure_ascii=False))
        if shown_ and used > room:
            break
        shown_.append(row)
    after = start + len(shown_)
    return {**out, "found": len(records), **({"found_in": out["found_in"]} if words else {}), "shown": shown_, **({"next_start": after, "note": f"{len(records) - after} more: ask again with start {after}."} if after < len(records) else {})}


_NUMBER = re.compile(r"-?\d{1,3}(?:[ ,]\d{3})+(?:\.\d+)?(?!\d)|-?\d+(?:\.\d+)?")


def _value(text: str, label: str) -> float | None:
    """The number that stands with these words: the first one behind them, else the one right before ("45 units")."""
    at = _low(text).find(label)
    if at < 0:
        return None
    end = at + len(label)
    m = _NUMBER.search(text[end:end + 60]) or next(iter(list(_NUMBER.finditer(text[max(0, at - 20):at]))[-1:]), None)
    return float(re.sub(r"[ ,]", "", m.group(0))) if m else None


def _reckoned(rows: list[tuple[str, str]], label: str, find: str) -> dict[str, Any]:
    """One number out of each of many results or lines, and what they come to. Code counts: a model cannot look through a thousand of them."""
    words, label = re.findall(r"\w+", find.lower()), " ".join(label.lower().split())
    if words:
        rows = [(w, t) for w, t in rows if (low := f"{w} {t}".lower()) and all(re.search(rf"\b{re.escape(x)}", low) for x in words)]
    got = [(v, w) for w, t in rows if (v := _value(t, label)) is not None]
    without = [w for w, t in rows if _value(t, label) is None]
    if not got:
        return {"ok": True, "looked_at": len(rows), "with_a_number": 0, "note": f"Nowhere does a number stand with \"{label}\". Give the words exactly as they stand next to the number; find shows you how it is written."}
    got.sort(key=lambda x: x[0])
    neat = lambda v: int(v) if v == int(v) else round(v, 4)  # noqa: E731
    row = lambda x: {"value": neat(x[0]), "from": x[1][:120]}  # noqa: E731
    total = sum(v for v, _ in got)
    return {"ok": True, "looked_at": len(rows), "with_a_number": len(got), "lowest": [row(x) for x in got[:5]], "highest": [row(x) for x in got[::-1][:5]], "sum": neat(total),
            "average": neat(total / len(got)), **({"without_a_number": len(without), "for_example": [w[:80] for w in without[:5]]} if without else {})}


def read(job: Any, ref: str, find: str = "", start: Any = 0, room: int = 20_000, who: str = "", take: str = "") -> dict[str, Any]:
    text = _load(job, ref)
    if text is None:
        return {"ok": False, "error": f"No result is kept under \"{str(ref)[:40]}\" in this job. The reference stands in the text of the long result, for example r1a2b3c4d5."}
    try:
        at = max(0, int(start or 0))
    except (TypeError, ValueError):
        at = 0
    if str(take or "").strip():
        rows = ([(str(r.get("from")), str(r.get("text") or "")) for r in json.loads(text[len(_RECORDS):])] if text.startswith(_RECORDS)
                else [(x.strip(), x) for x in text.splitlines() if x.strip()])
        return {"ref": ref, **_reckoned(rows, str(take), str(find or ""))}
    if text.startswith(_RECORDS):
        return _in_records(json.loads(text[len(_RECORDS):]), ref, str(find or ""), str(who or ""), at, room)
    words = list(dict.fromkeys(re.findall(r"\w+", str(find or "").lower())))
    if not words:
        part = text[at:at + room]
        after = at + len(part)
        return {"ok": True, "ref": ref, "characters": len(text), "start": at, "text": part, **({"next_start": after} if after < len(text) else {"end": True})}
    low, phrase = _low(text), " ".join(str(find).lower().split())
    rated = [(n, -i) for i in range(0, len(text), _WINDOW) if (n := _hits(low[i:i + _WINDOW + 200], words, phrase))]      # what stands across a border is found as well
    if not rated:
        return {"ok": True, "ref": ref, "characters": len(text), "found": 0, "note": "None of these words is anywhere in the whole result."}
    best, most = max(r for r, _ in rated), max(1, room // (_WINDOW + 260))
    rated = [r for r in rated if r[0] >= max(1, best // 2)]
    ahead = [r for r in rated if -r[1] >= at]                  # an agent that asked to go on from a position got the same places three times (2026-12-24)
    if not ahead:
        return {"ok": True, "ref": ref, "characters": len(text), "found": len(rated), "parts": [], "end": True, "note": f"No such place behind position {at}; all of them stand before it."}
    chosen = sorted(-i for _, i in sorted(ahead, reverse=True)[:most])
    parts = [{"start": i, "text": text[i:i + _WINDOW + 200]} for i in chosen]
    top = [-i for n, i in ahead if n == max(r for r, _ in ahead)]
    out = {"ok": True, "ref": ref, "characters": len(text), "found": len(rated), "parts": parts}
    if len(top) > most:                                        # equally good ones come in their order: the next page follows
        return {**out, "next_start": chosen[-1] + _WINDOW, "note": f"{len(top) - most} more such places: ask again with the same words and start {chosen[-1] + _WINDOW}."}
    return {**out, **({"note": f"{len(ahead) - len(parts)} weaker places left out; look for more exact words to see them."} if len(ahead) > len(parts) else {"end": True})}
