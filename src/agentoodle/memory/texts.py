"""Many texts in one piece of memory, to look for words in all of them at once."""
from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterable
from threading import Lock
from typing import Any


class Texts:
    """What was said, in small letters, all of it in one piece of memory. To look for five words in ten thousand turns took the database a second; here it takes some thousandths
    (2026-12-26). A text is read once, so its id has to name one that never changes: a turn of a conversation, or a memory together with its version."""

    def __init__(self) -> None:
        self.at: dict[Any, int] = {}
        self.starts: list[int] = [0]             # where each text begins; the last number is the end of all
        self.text = b""
        self.lock = Lock()

    def points(self, ids: list[Any], worth: list[tuple[str, float]], load: Callable[[list], Iterable[tuple[Any, str]]]) -> dict[Any, float]:
        """What each of these texts is worth: the sum over the words that stand in it. Texts without any of them are left out."""
        with self.lock:
            if len(self.at) > 2 * len(ids) + 10_000:              # most of them were deleted
                self.at, self.starts, self.text = {}, [0], b""
            if new := [i for i in ids if i not in self.at]:
                parts = [self.text]
                for k in range(0, len(new), 1000):
                    for i, said in load(new[k:k + 1000]):
                        self.at[i] = len(self.starts) - 1
                        parts.append((said or "").lower().encode("utf-8", "replace") + b"\0")
                        self.starts.append(self.starts[-1] + len(parts[-1]))
                self.text = b"".join(parts)
            at, starts, text = self.at, self.starts, self.text
        points: dict[int, float] = {}
        for word, value in worth:
            wanted = word.encode("utf-8", "replace")
            pos = text.find(wanted) if wanted else -1
            while pos >= 0:
                n = bisect_right(starts, pos) - 1
                points[n] = points.get(n, 0.0) + value
                pos = text.find(wanted, starts[n + 1])            # on with the next text: once in a text is enough
        return {i: points[n] for i in ids if (n := at.get(i)) in points}

    def covers(self, ids: list[Any], words: set[str], whole: str, load: Any) -> dict[Any, float]:
        """How much of the question a text covers, not how often one word repeats in a long one; half a point more where the question stands word for word."""
        return self.points(ids, [*((w, 1 / len(words)) for w in words), (whole, 0.5)], load) if whole else dict.fromkeys(ids, 0.5)
