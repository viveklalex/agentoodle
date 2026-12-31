"""Credential scrubbing with no dependencies (also used by the desktop helper)."""
from __future__ import annotations

import re

_SECRET_TEXT = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"\b(sk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
               r"AKIA[0-9A-Z]{16}|xox[abpors]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,}|hf_[A-Za-z0-9]{30,})\b"),
    re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{20,}"),
    re.compile(r"(?i)(?<![A-Za-z0-9])(password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret)"
               r"(\s*[:=]\s*)(\"[^\"]{4,}\"|'[^']{4,}'|[^\s,;]{4,})"),
    # Any name that ends in key, token or secret with a long random-looking value (letters and digits, no spaces) behind it.
    # It is looked for from the beginning of a word only, and `_random` looks at the value once: a long text without spaces took minutes (2026-12-31).
    re.compile(r"(?i)((?<!\w)\w*(?:key|token|secret)[\"']?\s*[:=]\s*[\"'`]?)([\w+/=-]{20,})"),
]


def _random(value: str) -> bool:
    return any(c.isdigit() for c in value) and any(c.isascii() and c.isalpha() for c in value)


def scrub(text: str) -> str:
    """Remove credentials from text before it enters memory (keys, tokens, private keys, password=...)."""
    if not text:
        return text
    out = _SECRET_TEXT[0].sub("[REDACTED PRIVATE KEY]", text)
    out = _SECRET_TEXT[1].sub("[REDACTED]", out)
    out = _SECRET_TEXT[2].sub(lambda m: f"{m.group(1)} [REDACTED]", out)
    out = _SECRET_TEXT[3].sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", out)
    out = _SECRET_TEXT[4].sub(lambda m: f"{m.group(1)}[REDACTED]" if _random(m.group(2)) else m.group(0), out)
    # A report often repeats the value without its name: what was a credential once in this text is one everywhere in it.
    for value in {m.group(2) for m in _SECRET_TEXT[4].finditer(text) if _random(m.group(2))}:
        out = out.replace(value, "[REDACTED]")
    return out


def scrub_all(value):
    """The same for everything inside a list or dict."""
    if isinstance(value, dict):
        return {k: scrub_all(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_all(v) for v in value]
    return scrub(value) if isinstance(value, str) else value
