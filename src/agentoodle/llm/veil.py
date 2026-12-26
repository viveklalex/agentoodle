"""Passwords and keys never leave this computer for a model provider.

What agents read (files, terminal output, mails) goes to the model as it is, and a file often holds a password. So right before a call goes out, every
credential in it is replaced by a stand-in (SECRET_3fa9c1d2e4), and in the reply the stand-in is replaced by the real value again. The model can still
save a changed settings file or use a password in a form; it only never sees it. Nothing with a stand-in is kept anywhere: a talk that is saved, a
file that is written and the person's answer all have the real value. A model on this computer gets the text as it is.

Not covered: a password in a picture, and one in running text that nothing marks as one.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import ipaddress
import json
import os
import re
from collections import OrderedDict
from functools import lru_cache
from typing import Any, Callable
from urllib.parse import unquote_plus, urlsplit

_SALT = os.urandom(16)                      # a stand-in tells nothing about its value, and is another one after a restart
_STAND_IN = re.compile(r"SECRET_[0-9a-f]{10}", re.I)
_PASS = r"pass(?:wor[dt]|wd|phrase|code)|pwd"
_KEY = r"secret|token|(?:api|access|private|account|auth|encryption|signing)[ _-]?key"
_OPEN = r"(?:\\*[\"'`*])*"                  # quotes and bold marks around a name or value, also as they stand inside JSON
_BARE = r"(?:(?!\\[nrt\"'])[^\s,;\"'`<>(){}\[\]|]){4,300}(?![\w.]*[(\[])"        # not a call like get_password()
_QUOTED = r"(?<=[\"'`])[^\"'`\\\n]{4,300}(?=\\*[\"'`])"
_NAMED = re.compile(rf"(?i)(?P<name>{_PASS}|{_KEY})[\w-]{{0,40}}{_OPEN}\s{{0,8}}(?P<sep>=>?|:|\bis\b){_OPEN}\s{{0,8}}{_OPEN}(?P<v>{_QUOTED}|{_BARE})")
_SHAPES = [re.compile(p, re.S) for p in (
    r"(?P<v>-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----)",
    r"\b(?P<v>[a-z]{2,10}[-_](?=[\w-]{0,200}\d)(?=[\w-]{0,200}[A-Z])(?=[\w-]{0,200}[a-z])[\w-]{20,200})",      # sk-…, ghp_…, nvapi-…: a short name, then a long mixed word
    r"\b(?P<v>AKIA[0-9A-Z]{16}|AIza[\w-]{30,}|eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]+)",
    r"(?i)\bbearer\s+(?P<v>[\w.~+/=-]{20,})",
    r"://[^\s:/@\"'\\]{0,80}:(?P<v>[^\s:/@\"'\\]{3,200})@",
)]
_LINES = re.compile(r"\\r\\n|\\n|\r?\n")
_COLUMN = re.compile(rf"(?i)[\w -]{{0,30}}(?:{_PASS}|secret|(?:api|access)[ _-]?(?:key|token))[\w -]{{0,20}}")
_MAY = re.compile(rf"(?i){_PASS}|{_KEY}|bearer|://|eyJ|AKIA|AIza|PRIVATE KEY|[a-z]{{2,10}}[-_][\w-]{{20}}")
_known: OrderedDict[str, None] = OrderedDict()      # values replaced lately (in memory only), so that one is noticed on its way out


def _mixed(v: str) -> bool:
    return re.search(r"\d", v) is not None and re.search(r"[A-Za-z]", v) is not None


def _is_value(m: re.Match) -> bool:
    v = m["v"]
    if v[0] in "$%{<*•#" or _STAND_IN.match(v) or v.startswith(("[REDACTED", "...")) or not re.search(r"\w", v):
        return False                                                    # a place for a value, not a value
    if re.fullmatch(rf"(?i){_PASS}", m["name"]):
        if m["sep"].lower() == "is":
            return _mixed(v)                                            # "the password is required"
        return not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+", v)  # settings.db_password
    return len(v) >= 12 and _mixed(v) and " " not in v                  # "total_tokens: 4096", "secret: the sauce"


@lru_cache(maxsize=512)
def _spans(text: str) -> tuple[tuple[int, int], ...]:
    """Where the credentials stand in this text. The same long texts go out again with every step, so each is looked through once."""
    if not _MAY.search(text):
        return ()
    found = [m.span("v") for m in _NAMED.finditer(text) if _is_value(m)]
    found += [m.span("v") for p in _SHAPES for m in p.finditer(text) if not _STAND_IN.match(m["v"])]
    found += _columns(text)
    out: list[tuple[int, int]] = []
    for a, b in sorted(found, key=lambda s: (s[0], -s[1])):
        if not out or a >= out[-1][1]:
            out.append((a, b))
    return tuple(out)


def _columns(text: str) -> list[tuple[int, int]]:
    """The cells under a heading like "password" in a table (a browser's exported passwords, a Markdown table)."""
    out, start, column = [], 0, None
    filled = False                          # a row of this | table was already there: what comes now is content and no heading. "Passwords stored with MD5" in a list of
    #                                         weaknesses had hidden every cell below it (2026-12-26)
    for end, after in [*((m.start(), m.end()) for m in _LINES.finditer(text)), (len(text), len(text))]:
        line, at, start = text[start:end], start, after
        inner, was_filled = line.strip().startswith("|"), filled
        filled = inner and (filled or re.search(r"[^\W_]", line) is not None)
        mark = column[0] if column else next((c for c in "\t|;," if c in line), "") if _COLUMN.search(line) else ""
        if not mark:
            continue
        cells = next(csv.reader([line.replace('\\"', '"')], delimiter=mark), [])
        names = [c.strip(" *\"'") for c in cells]
        if not (inner and was_filled) and (head := [i for i, c in enumerate(names) if _COLUMN.fullmatch(c)]):
            column = (mark, len(cells), head)
        elif column and len(cells) == column[1]:
            where = at
            for i, cell in enumerate(names):
                here = text.find(cell, where, end) if cell else -1
                if here >= 0:
                    where = here + len(cell)
                    if i in column[2] and len(cell) >= 4 and not re.fullmatch(r"[\W_]+", cell) and not _STAND_IN.match(cell):
                        out.append((here, where))
        elif line.strip():
            column = None
    return out


@lru_cache(maxsize=1)
def _own() -> tuple[str, ...]:
    """The platform's own keys and passwords, wherever they turn up."""
    return tuple(v for k, v in os.environ.items() if re.search(rf"(?i){_PASS}|{_KEY}|_key$", k) and len(v) >= 12 and _mixed(v))


def _walk(x: Any, change: Callable[[str], str]) -> Any:
    if isinstance(x, str):
        return change(x)
    if isinstance(x, dict):
        return {k: v if k == "images" else _walk(v, change) for k, v in x.items()}
    return [_walk(v, change) for v in x] if isinstance(x, (list, tuple)) else x


class Veil:
    """The stand-ins of one call."""

    NOTE = ("Words like SECRET_0a1b2c3d4e stand for real passwords or keys that are kept from you. Use such a word exactly as it is wherever its value "
            "belongs (in a file, a field, your answer): the real value is put in for you. Never call it a placeholder that somebody has to fill in.")

    def __init__(self) -> None:
        self.real: dict[str, str] = {}

    def _stand_in(self, value: str) -> str:
        if "\\" in value:                       # as it stands inside JSON: \n in a private key is a line break
            try:
                value = json.loads(f'"{value}"')
            except ValueError:
                pass
        word = "SECRET_" + hmac.new(_SALT, value.encode("utf-8", "replace"), hashlib.sha256).hexdigest()[:10]
        self.real[word] = value
        return word

    def hide(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        everywhere: set[str] = set(_own())      # what is a credential in one place is one in every place

        def look(text: str) -> str:
            everywhere.update(v for a, b in _spans(text) if len(v := text[a:b]) >= 6 and (_mixed(v) or len(v) >= 16))
            return text

        _walk(messages, look)
        words = {}
        for v in everywhere:
            word = self._stand_in(v)
            words |= {v: word, self.real[word]: word, json.dumps(self.real[word], ensure_ascii=False)[1:-1]: word}
        again = re.compile("|".join(rf"(?<![A-Za-z0-9]){re.escape(v)}(?![A-Za-z0-9])" for v in sorted(words, key=len, reverse=True))) if words else None
        used: set[str] = set()

        def swap(m: re.Match) -> str:
            used.add(words[m.group()])
            return words[m.group()]

        def cover(text: str) -> str:
            out, at = [], 0
            for a, b in _spans(text):
                word = self._stand_in(text[a:b])
                used.add(word)
                out += [text[at:a], word]
                at = b
            text = "".join([*out, text[at:]])
            return again.sub(swap, text) if again else text

        hidden = _walk(messages, cover)
        self.real = {w: v for w, v in self.real.items() if w in used}
        if not self.real:
            return messages
        for v in self.real.values():
            _known[v] = None
            _known.move_to_end(v)
        while len(_known) > 500:
            _known.popitem(last=False)
        first = hidden[0] if hidden and hidden[0].get("role") == "system" else None
        note = {"role": "system", "content": f"{first.get('content') or ''}\n\n{self.NOTE}" if first else self.NOTE}
        return [note, *(hidden[1:] if first else hidden)]

    def show(self, x: Any) -> Any:
        """The reply with the real values."""
        if not self.real:
            return x

        def put_back(text: str) -> str:
            if not _STAND_IN.search(text):
                return text
            inside_json = text.lstrip()[:1] in ("{", "[") and _parses(text)
            return _STAND_IN.sub(lambda m: m.group() if (v := self.real.get("SECRET_" + m.group()[7:].lower())) is None
                                 else json.dumps(v, ensure_ascii=False)[1:-1] if inside_json else v, text)

        return _walk(x, put_back)


def _parses(text: str) -> bool:
    try:
        json.loads(text)
        return True
    except ValueError:
        return False


def one_way(text: str) -> str:
    """For what only goes out and never comes back (a text turned into numbers for search)."""
    return Veil().hide([{"role": "user", "content": text}])[-1]["content"]


def holds_secret(x: Any) -> bool:
    """Whether a credential that was kept from a model lately stands in this: then it is about to go somewhere."""
    text = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False, default=str)
    text += " " + unquote_plus(text)
    return any(len(v) >= 6 and _mixed(v) and v in text for v in _known)


def leaves_computer(url: str) -> bool:
    """Whether a server at this address is somewhere else than on this computer or in its own network."""
    host = (urlsplit(url).hostname or "").lower()
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host and not host.endswith((".local", ".localhost", ".internal", ".lan"))
