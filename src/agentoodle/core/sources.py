"""Does a table an agent made say what its sources say?

An agent had read eighteen orders, each saved whole in a file, and then wrote all eighteen into its program from memory: the totals were right, fifteen of the eighteen lists of goods were invented, and
one order number stood in sixteen rows. It "checked" the file by opening its own file (2026-12-31).

So a table (xlsx, csv, tsv) that a program of an agent leaves is held against what came back in this job: the pages, files and answers of tools, and what the person wrote. No site and no kind of table is
named here. Only what the agent TYPED into its program is looked at: a value that was loaded from a file, reckoned or fetched by the program is not in its text, and nothing is said about it.
  - a typed value that no source has;
  - a typed row whose values stand in the sources, but not together in one of them.
What is found is told to the agent with the row and the value. The agent decides: its own words (a heading, a category) are no fault.

A table in an answer is held against the tables that were read (`mixed`): three seasons were picked out of 42 rows by eye, and two of them came out with the year of the row below (2027-01-01)."""
from __future__ import annotations

import ast
import csv
import json
import re
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select

from agentoodle.db import SessionLocal
from agentoodle.models import ExecutionEvent
from agentoodle.orchestration import shelf

STANDS = 20_000                # characters of a table that are told with the program that wrote it
TABLES = {".xlsx", ".xlsm", ".csv", ".tsv"}
PROGRAMS = {"mcp__python__run_python", "mcp__node__run_javascript", "code"}
_WORD = re.compile(r"\d[\d,]*(?:\.\d+)?|[^\W\d_]+")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
NOTE = ("These values you typed into the program yourself; they were not loaded from what you read. Typed from memory, values get mixed up or invented. If they are to be facts from a source, let the program "
        "open the saved data (data_path, or the file itself) and take them from there, then make the table anew. What is your own words (a heading, a category, a text you wrote) may stay.")
BEFORE = ("Before this goes out: a table you made does not say what your sources say:\n{what}\n\nLoad the values from the saved data instead of typing them, make the table anew, and hold every row against its source. "
          "If what is named here is your own words or joined on purpose, it may stay. Then write your whole answer anew, without a word about this note.")
MIXED = ("Before this goes out: rows of the table in your answer join values that stand in different rows of what you read:\n{what}\n\nLook at the rows you read, and at whatever else in your answer was picked out of them by eye; "
         "a program over the saved data (data_path) picks and counts without such slips. What you joined on purpose may stay. Then write your whole answer anew, without a word about this note.")
RETYPED = ("These rows you typed into the program yourself, and they are not what you read; what the program found in them holds only by luck. Let it open the saved data instead "
           "(data_path of the call that read it, or the file itself) and run it again.")

def words(value: Any) -> set[str]:
    """What a value consists of, however it is written: 1,030.00 is 1030."""
    out = set()
    for w in _WORD.findall(str(value).casefold()):
        if w[0].isdigit():
            w = w.replace(",", "")
            w = (w.rstrip("0").rstrip(".") if "." in w else w).lstrip("0") or "0"
        out.add(w)
    return out


def _date(value: Any) -> tuple[int, int] | None:
    """(day, month) of a value that is a date and nothing else."""
    if isinstance(value, date):                                # a datetime is one too
        return value.day, value.month
    text = str(value).strip().casefold()
    if len(text) > 40:
        return None
    if m := re.match(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)", text):
        day, month = int(m[3]), int(m[2])
    elif m := re.match(r"(\d{1,2})[-/.](\d{1,2})[-/.]\d{2,4}(?!\d)", text):
        day, month = (int(m[1]), int(m[2])) if int(m[2]) <= 12 else (int(m[2]), int(m[1]))
    elif m := re.search(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?[\s-]+(" + "|".join(_MONTHS) + r")[a-z]*\b", text):
        day, month = int(m[1]), _MONTHS.index(m[2]) + 1
    elif m := re.search(r"\b(" + "|".join(_MONTHS) + r")[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b", text):
        day, month = int(m[2]), _MONTHS.index(m[1]) + 1
    else:
        return None
    return (day, month) if 1 <= day <= 31 and 1 <= month <= 12 else None


def _has(source: set[str], value: Any) -> bool:
    if (day := _date(value)) is not None:                      # a day may be written in another way than in the source
        return str(day[0]) in source and (str(day[1]) in source or any(w.startswith(_MONTHS[day[1] - 1]) for w in source)) or words(value) <= source
    return words(value) <= source


def _parts(value: Any) -> list[str]:
    """A cell with several things in it is looked at thing by thing."""
    if not isinstance(value, str) or _date(value) is not None:
        return [value]
    return [p.strip() for p in re.split(r"[\n;•|]+|,\s+", value) if words(p)] or [value]


def rows(path: Path) -> list[tuple[str, int, list[Any]]]:
    """(sheet, number, cells) of each row that holds something."""
    if path.suffix.lower() in {".csv", ".tsv"}:
        with path.open(encoding="utf-8-sig", errors="replace", newline="") as f:
            return [("", n, r) for n, r in enumerate(csv.reader(f, delimiter="\t" if path.suffix.lower() == ".tsv" else ","), 1) if any(c.strip() for c in r)]
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True)
    try:
        return [(ws.title, n, list(r)) for ws in book.worksheets for n, r in enumerate(ws.iter_rows(values_only=True), 1) if any(c is not None for c in r)]
    finally:
        book.close()


def standing(files: dict[str, Path], job: Any = None) -> dict[str, str]:
    """file -> what stands in it now, sheet by sheet and row by row. A right table was made anew at the end, came out with pack sizes in place of the names, and was called right by its maker and by whoever
    read the answer over: nobody had been shown what was in it (2027-01-01). Of a long table the beginning, the end and the way to all of it."""
    out = {}
    for name, path in files.items():
        if path.suffix.lower() not in TABLES or path.name.startswith("~$") or not path.is_file():
            continue
        lines, last = [], None
        try:
            for sheet, n, cells in rows(path):
                if sheet != last:
                    lines += [f"[{sheet}]"] if sheet else []
                    last = sheet
                lines.append(f"{n}: " + " | ".join("" if c is None else str(c) for c in cells))
        except Exception:  # noqa: BLE001 - a table that cannot be opened is told as that; it is there all the same
            out[name] = "could not be opened as a table"
            continue
        out[name] = shelf.shown("\n".join(lines), STANDS, job)
    return out


def typed(program: str) -> set[str]:
    """The words that stand as values in a program. Names, comments and the program itself do not count."""
    try:
        tree = ast.parse(program)
    except (SyntaxError, ValueError):
        return set().union(*(words(t) for q in re.findall(r"\"([^\"\n]*)\"|'([^'\n]*)'|`([^`]*)`|(?<![\w.])(\d[\d_.]*)", program) for t in q if t), set())
    return set().union(*(words(n.value) for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, (str, int, float)) and not isinstance(n.value, bool)), set())


def _records(text: str, workspace: Path) -> list[str]:
    """What came back in one call, as the pieces it consists of: the entries of a collected list are one each, so that what belongs to one is not mixed with the next."""
    try:
        said = json.loads(text)
    except ValueError:
        return [text]
    found: list[str] = []

    def look(v: Any) -> None:
        if isinstance(v, str) and v[:1] in "{[":
            try:
                v = json.loads(v)
            except ValueError:
                return
        if isinstance(v, dict):
            if isinstance(p := v.get("data_path"), str) and p:
                file = (workspace / p).resolve()
                if file.is_relative_to(workspace.resolve()) and file.is_file():
                    whole = json.loads(file.read_text(encoding="utf-8", errors="replace")) if file.suffix == ".json" else file.read_text(encoding="utf-8", errors="replace")
                    items = whole.get("items") if isinstance(whole, dict) else None
                    found.extend(json.dumps(i, ensure_ascii=False) for i in (items if isinstance(items, list) and items else [whole]))
            for x in v.values():
                look(x)
        elif isinstance(v, list):
            for x in v:
                look(x)

    look(said)
    return [*found, json.dumps(said, ensure_ascii=False)] if not found else found


def _results(job: str) -> list[tuple[dict[str, Any], str]]:
    """What each call of this job gave, whole."""
    with SessionLocal() as db:
        told = [e or {} for e in db.scalars(select(ExecutionEvent.details).where(ExecutionEvent.task_id == UUID(job), ExecutionEvent.event_type == "tool.completed").order_by(ExecutionEvent.created_at))]
    return [(d, (shelf.whole(job, d["result_ref"]) if d.get("result_ref") else None) or str(d.get("result_preview") or "")) for d in told]


def came_back(job: str, asked: list[str], workspace: Path, programs: list[str]) -> list[set[str]]:
    """The words of everything this job was given. What a program printed counts without what the agent had typed into that program; `programs` are those of this agent as they were (the record of the steps
    keeps only the beginning of a long one)."""
    out = [words(t) for t in asked if t]
    for d, text in _results(job):
        if d.get("tool") in PROGRAMS:
            args = d.get("arguments") or {}
            begun = str(args.get("code") or args.get("javascript") or args.get("program") or "")
            whole = next((p for p in programs if begun and p.startswith(begun[:3000])), begun)      # one that names files of the person was run with other paths in it, but it says the same
            out.append(words(text) - typed(whole))
            continue
        try:
            out += [words(r.replace("\\n", " ")) for r in _records(text, workspace)]
        except (OSError, ValueError):
            out.append(words(text))
    return [s for s in out if s]


def _typed_in(cells: list[Any], own: set[str]) -> list[tuple[int, Any]]:
    """(column, value) of what in this row was typed."""
    return [(i, p) for i, c in enumerate(cells) if c not in (None, "") and not isinstance(c, bool) and not str(c).startswith("=") for p in _parts(c) if words(p) and words(p) <= own]


def _headed(table: list[tuple[str, int, list[Any]]], own: set[str]) -> dict[str, int]:
    """sheet -> its first column, where that holds the headings of the rows: typed, with something beside it that was not. "Total December Orders" beside a reckoned 18 was named as a value that no
    source has; to please that note an agent made a right table anew from an old file, with every name in it wrong (2027-01-01)."""
    count: dict[str, list[int]] = {}
    first: dict[str, int] = {}
    seen: set[str] = set()
    for sheet, _, cells in table:
        filled = [i for i, c in enumerate(cells) if c not in (None, "")]
        if sheet not in seen:                                  # the names of the columns
            seen.add(sheet)
            first[sheet], count[sheet] = min(filled, default=0), [0, 0]
        elif len(filled) > 1:
            count[sheet][0] += 1
            count[sheet][1] += {i for i, _ in _typed_in(cells, own)} == {first[sheet]}
    return {s: first[s] for s, (all_, only) in count.items() if only * 2 > all_}


def held(files: dict[str, Path], program: str, sources: list[set[str]]) -> dict[str, dict[str, Any]]:
    """file -> what in it was typed and does not stand so in the sources. A table that has nothing to do with them (no typed value of it stands there) is the agent's own work."""
    own, all_, found = typed(program), set().union(*sources, set()), {}
    if not own or not sources:
        return {}
    for name, path in files.items():
        if path.suffix.lower() not in TABLES or path.name.startswith("~$") or not path.is_file():
            continue
        nowhere, apart, heads, before = [], [], {}, None
        about: set[str] = set()                                # the sheets that say something of what was read; another one (a summary with its own headings) is the agent's own work
        table = rows(path)
        headed = _headed(table, own)
        for sheet, n, cells in table:
            if sheet != before:                                # the first row of a sheet names its columns
                before, heads = sheet, {i: str(c) for i, c in enumerate(cells) if c not in (None, "")}
                continue
            mine = [(i, p) for i, p in _typed_in(cells, own) if i != headed.get(sheet)]
            there = [(i, p) for i, p in mine if any(_has(s, p) for s in sources)]
            if any(len(words(p)) > 1 or len(str(p)) > 3 for _, p in there):
                about.add(sheet)
            at = f"{sheet + ', ' if sheet else ''}row {n}"
            nowhere += [{"sheet": sheet, "where": at, "column": heads.get(i, str(i + 1)), "value": str(p)} for i, p in mine if (i, p) not in there and not words(p) <= all_ or (i, p) not in there and len(words(p)) > 1]
            if len(there) > 1:
                best = max(sources, key=lambda s: sum(_has(s, p) for _, p in there))
                if other := [(i, p) for i, p in there if not _has(best, p)]:
                    apart.append({"sheet": sheet, "where": at, "does_not_stand_with_the_rest_of_the_row": {heads.get(i, str(i + 1)): str(p) for i, p in other}})
        nowhere, apart = ([{k: v for k, v in x.items() if k != "sheet"} for x in some if x["sheet"] in about] for some in (nowhere, apart))
        if nowhere or apart:
            found[name] = {**({"in_no_source": nowhere} if nowhere else {}), **({"from_another_source_than_the_rest": apart} if apart else {}), "note": NOTE}
    return found


def told(found: dict[str, dict[str, Any]]) -> str:
    """The same in words, for the last look before the answer."""
    lines = []
    for name, f in found.items():
        lines += [f"{name}, {x['where']}, {x['column']}: “{x['value']}” stands in nothing you read" for x in f.get("in_no_source") or []]
        lines += [f"{name}, {x['where']}: {k} “{v}” belongs to another entry than the rest of the row" for x in f.get("from_another_source_than_the_rest") or [] for k, v in x["does_not_stand_with_the_rest_of_the_row"].items()]
    return "\n".join(f"- {line}" for line in lines)


def _leaves(v: Any, workspace: Path) -> list[str]:
    """Every text in what a call gave, as it is, with the files it names as its data."""
    if isinstance(v, str):
        if v[:1] in "{[":
            try:
                return _leaves(json.loads(v), workspace)
            except ValueError:
                pass
        return [v]
    if isinstance(v, list):
        return [t for x in v for t in _leaves(x, workspace)]
    if not isinstance(v, dict):
        return []
    out = [t for x in v.values() for t in _leaves(x, workspace)]
    if isinstance(p := v.get("data_path"), str) and p:
        file = (workspace / p).resolve()
        if file.is_relative_to(workspace.resolve()) and file.is_file():
            out += _leaves(file.read_text(encoding="utf-8", errors="replace"), workspace)
    return out


def _lines(text: str) -> list[list[str]]:
    """The rows of the tables in a text: a page gives its cells with tabs between them, a written table with strokes."""
    out = []
    for line in text.splitlines():
        cells = line.split("\t") if "\t" in line else line.strip().strip("|").split("|") if "|" in line else []
        if len(cells) > 2 and not all(re.fullmatch(r"[\s:\-–—=]*", c) for c in cells):
            out.append([c.strip() for c in cells])
    return out


def rows_read(job: str, workspace: Path) -> list[list[str]]:
    """The rows of all tables that came back in this job."""
    out = []
    for _, text in _results(job):
        try:
            out += [r for t in _leaves(text, workspace) for r in _lines(t)]
        except (OSError, ValueError):
            out += _lines(text)
    return out


def _tables(answer: str) -> list[list[list[str]]]:
    """The written tables of an answer, each with its heading."""
    out: list[list[list[str]]] = [[]]
    for line in answer.splitlines():
        if line.strip().startswith("|"):
            out[-1] += _lines(line)
        elif out[-1]:
            out.append([])
    return [t for t in out if len(t) > 1]


def _shapes(read: list[list[str]]) -> dict[int, dict[tuple[frozenset[str], ...], list[str]]]:
    """The rows that were read, by how many cells they have: the pages of one list are one table."""
    out: dict[int, dict[tuple[frozenset[str], ...], list[str]]] = {}
    for r in read:
        out.setdefault(len(r), {})[tuple(frozenset(words(c)) for c in r)] = r
    return out


def _apart(head: list[str], body: list[list[str]], shapes: dict[int, dict[tuple[frozenset[str], ...], list[str]]]) -> list[str]:
    """The rows whose values stand in the same columns of a table that was read, but in different rows of it. A value the table does not have there (reckoned, rounded, one's own word) says nothing."""
    mine = [[frozenset(words(c)) for c in r] for r in body]
    wide = max(map(len, mine))
    best: list[tuple[int, int, list[str], list[int]]] = [(0, 0, [], []) for _ in body]
    for there in shapes.values():
        has = [set(col) - {frozenset()} for col in zip(*there, strict=True)]
        title = next(iter(there))
        named = [frozenset(words(c)) for c in head]
        place = {}                                             # column here -> the column there that has most of its values; the same name decides between two
        for i in range(wide):
            fits = [(sum(len(r) > i and r[i] in col for r in mine), i < len(named) and bool(named[i]) and named[i] == title[k], k == i, -k) for k, col in enumerate(has)]
            if fits and (top := max(fits))[0]:
                place[i] = -top[3]
        for n, r in enumerate(mine):
            known = [i for i, k in place.items() if i < len(r) and r[i] in has[k]]
            if len(known) < 3 or len({place[i] for i in known}) < len(known):
                continue
            keys = max(there, key=lambda t: sum(t[place[i]] == r[i] for i in known))
            off = [i for i in known if keys[place[i]] != r[i]]
            agree = len(known) - len(off)
            if (agree, -len(off)) > (best[n][0], -best[n][1]):
                best[n] = (agree, len(off), there[keys], off)
    return [f"- {' | '.join(r)}: {', '.join(f'“{r[i]}”' for i in off)} does not stand in one row with the rest. The row that fits best says: {' | '.join(near)}"
            for r, (agree, _, near, off) in zip(body, best, strict=True) if off and agree > 1]


def mixed(answer: str, read: list[list[str]]) -> str:
    """The rows of tables in an answer that join values of different rows of what was read. "" when every row is as it was read, or is the agent's own."""
    shapes = _shapes(read)
    return "\n".join(line for head, *body in _tables(answer) for line in _apart(head, body, shapes))


def _rows_typed(program: str) -> list[list[str]]:
    """The rows of data that stand in a program: lines with tabs or strokes in its texts, and lists and entries made of plain values."""
    try:
        tree = ast.parse(program)
    except (SyntaxError, ValueError):
        return _lines(program.replace("\\t", "\t").replace("\\n", "\n"))
    plain = lambda n: isinstance(n, ast.Constant) or isinstance(n, ast.UnaryOp) and isinstance(n.operand, ast.Constant)  # noqa: E731
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            out += _lines(n.value)
        elif isinstance(n, (ast.List, ast.Tuple, ast.Dict)):
            cells = n.values if isinstance(n, ast.Dict) else n.elts
            if len(cells) > 2 and all(map(plain, cells)):
                out.append(["" if v is None else str(v) for v in map(ast.literal_eval, cells)])
    return out


def retyped(program: str, read: list[list[str]]) -> dict[str, Any]:
    """What an agent typed into a program as the data it had read, and is not what it had read. Seventeen rows of a page were typed from memory with invented figures, while the page lay in a file, and the
    answer was right by luck (2027-01-01)."""
    if not read:
        return {}
    shapes, alike = _shapes(read), {}
    for r in _rows_typed(program):
        alike.setdefault(len(r), []).append(r)
    found = [line for some in alike.values() for line in _apart([], some, shapes)]
    return {"rows": found, "note": RETYPED} if found else {}
