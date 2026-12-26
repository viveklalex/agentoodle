"""A text for a service that takes only so many characters in one message."""
from __future__ import annotations


def parts(text: str, most: int) -> list[str]:
    """The whole text in as many messages as it needs, each ending at the end of a line where there is one."""
    out = []
    while len(text) > most:
        end = text.rfind("\n", 1, most) + 1 or most
        out.append(text[:end])
        text = text[end:]
    return [*out, text] if text.strip() or not out else out
