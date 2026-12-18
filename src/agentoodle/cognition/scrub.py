"""Credential scrubbing with no dependencies (also used by the desktop helper)."""
from __future__ import annotations

import re

_SECRET_TEXT = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"\b(sk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
               r"AKIA[0-9A-Z]{16}|xox[abpors]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,}|hf_[A-Za-z0-9]{30,})\b"),
    re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{20,}"),
    re.compile(r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret)"
               r"(\s*[:=]\s*)(\"[^\"]{4,}\"|'[^']{4,}'|[^\s,;]{4,})"),
]


def scrub(text: str) -> str:
    """Remove credentials from text before it enters memory (keys, tokens, private keys, password=...)."""
    if not text:
        return text
    out = _SECRET_TEXT[0].sub("[REDACTED PRIVATE KEY]", text)
    out = _SECRET_TEXT[1].sub("[REDACTED]", out)
    out = _SECRET_TEXT[2].sub(lambda m: f"{m.group(1)} [REDACTED]", out)
    return _SECRET_TEXT[3].sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", out)
