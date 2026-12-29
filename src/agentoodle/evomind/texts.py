"""Many texts in one piece of memory, to look for words in all of them at once."""
from __future__ import annotations

import logging
import re
from bisect import bisect_right
from collections.abc import Callable, Iterable, Sequence
from threading import Lock, Thread
from typing import Any

import numpy as np

logger = logging.getLogger("agentoodle.memory")
_WORD = re.compile(r"\w+")


class _Words:
    """Which of the first texts hold which word. A word that is looked for may be a part of a longer one ("dock" in "docker"), so it is looked for in the list of all different words, which is a
    tenth of the texts, and who holds one of those is known. To go through 23 MB for each word took 10 to 15 thousandths, for one after the other in each search (2026-12-27)."""

    def __init__(self, text: bytes, starts: list[int]) -> None:
        self.many = len(starts) - 1
        number: dict[str, int] = {}
        texts_of: list[np.ndarray] = []
        for n in range(self.many):
            held = {number.setdefault(w, len(number)) for w in set(_WORD.findall(text[starts[n]:starts[n + 1]].decode("utf-8")))}
            texts_of.append(np.fromiter(held, np.int32, len(held)))
        sizes = np.fromiter((len(x) for x in texts_of), np.int64, self.many)
        words = np.concatenate(texts_of) if texts_of else np.empty(0, np.int32)
        order = np.argsort(words, kind="stable")
        self.holders = np.repeat(np.arange(self.many, dtype=np.int32), sizes)[order]             # the texts of the first word, then those of the second …
        self.first = [0, *np.cumsum(np.bincount(words, minlength=len(number))).tolist()]
        said = [w.encode("utf-8") + b"\0" for w in number]
        self.told: dict[str, np.ndarray] = {}       # the last words that were asked for: in a question each one stands twice, by itself and in the whole
        self.list, self.begins = b"".join(said), [0, *np.cumsum([len(w) for w in said]).tolist()]

    def hold(self, part: str) -> np.ndarray:
        """For each text whether one of its words has this in it."""
        if (known := self.told.get(part)) is not None:
            return known
        there, wanted, found = np.zeros(self.many, bool), part.encode("utf-8"), []
        pos = self.list.find(wanted)
        while pos >= 0:
            w = bisect_right(self.begins, pos) - 1
            found.append(self.holders[self.first[w]:self.first[w + 1]])
            pos = self.list.find(wanted, self.begins[w + 1])
        if found:
            there[np.concatenate(found)] = True
        there.flags.writeable = False                 # several questions look at the same one
        if len(self.told) >= 256:                     # ten thousand texts are 10 KB each
            self.told.clear()
        self.told[part] = there
        return there


class Texts:
    """What was said, in small letters, all of it in one piece of memory. To look for five words in ten thousand turns took the database a second; here it takes some thousandths
    (2026-12-26). A text is read once, so its id has to name one that never changes: a turn of a conversation, or a memory together with its version.
    When there are many, a list of their words is made beside the work; what came after it is still looked through."""

    LIST_FROM = 1000             # so many texts without a list are looked through as fast as they are

    def __init__(self) -> None:
        self.at: dict[Any, int] = {}
        self.starts: list[int] = [0]             # where each text begins; the last number is the end of all
        self.text = b""
        self.lock = Lock()
        self.words: _Words | None = None
        self.listing = False
        self.asked: tuple[Any, Any, np.ndarray] | None = None      # the last list of ids that never changes (a tuple), and the number of each one's text

    def _list(self) -> None:
        try:
            with self.lock:
                at, starts, text = self.at, self.starts[:], self.text
            words = _Words(text, starts)
            with self.lock:
                if self.at is at:                                  # else they were all put away meanwhile
                    self.words = words
        except Exception:  # noqa: BLE001 - then they are looked through, as before
            logger.exception("the list of words could not be made")
        finally:
            self.listing = False

    @staticmethod
    def _which(word: str, text: bytes, starts: list[int], words: _Words | None) -> list[int]:
        """The numbers of the texts in which it stands, exactly as it is written (small letters)."""
        wanted, out, pos = word.encode("utf-8", "replace"), [], 0
        if not wanted:
            return out
        parts = _WORD.findall(word) if words is not None else []
        if parts:
            there = words.hold(parts[0])
            for part in parts[1:]:
                there = there & words.hold(part)
            out = np.nonzero(there)[0].tolist()
            if parts != [word]:                                    # "docker image", "c++": where all parts are, it is looked for as a whole
                out = [n for n in out if text.find(wanted, starts[n], starts[n + 1]) >= 0]
            pos = starts[words.many]
        pos = text.find(wanted, pos)
        while pos >= 0:
            n = bisect_right(starts, pos) - 1
            out.append(n)
            pos = text.find(wanted, starts[n + 1])                 # on with the next text: once in a text is enough
        return out

    def points(self, ids: list[Any], worth: list[tuple[str, float]], load: Callable[[list], Iterable[tuple[Any, str]]]) -> dict[Any, float]:
        """What each of these texts is worth: the sum over the words that stand in it. Texts without any of them are left out."""
        row = self.row(ids, worth, load)
        there = np.nonzero(row)[0]
        return {ids[n]: v for n, v in zip(there.tolist(), row[there].tolist())}

    def row(self, ids: Sequence[Any], worth: list[tuple[str, float]], load: Callable[[list], Iterable[tuple[Any, str]]]) -> np.ndarray:
        """`points` as one row of numbers in the order of the ids, 0 for none. For the same tuple of ids as last time (memory/listed.py) it is known already which text is whose."""
        with self.lock:
            asked = self.asked if self.asked is not None and self.asked[0] is ids and self.asked[1] is self.at else None
            if asked is None and len(self.at) > 2 * len(ids) + 10_000:              # most of them were deleted
                self.at, self.starts, self.text, self.words = {}, [0], b"", None
            if asked is None and (new := [i for i in ids if i not in self.at]):
                parts = [self.text]
                for k in range(0, len(new), 1000):
                    for i, said in load(new[k:k + 1000]):
                        self.at[i] = len(self.starts) - 1
                        parts.append((said or "").lower().encode("utf-8", "replace") + b"\0")
                        self.starts.append(self.starts[-1] + len(parts[-1]))
                self.text = b"".join(parts)
            if asked is None:
                order = np.fromiter((self.at.get(i, -1) for i in ids), np.int64, len(ids))
                if isinstance(ids, tuple) and len(order) and order.min() >= 0:
                    self.asked = (ids, self.at, order)
            else:
                order = asked[2]
            starts, text, words = self.starts, self.text, self.words
            bare = len(starts) - 1 - (words.many if words else 0)
            if bare > max(self.LIST_FROM, words.many // 10 if words else 0) and not self.listing:
                self.listing = True
                Thread(target=self._list, daemon=True, name="list-of-words").start()
        points = np.zeros(len(starts))                             # the last one belongs to no text: those that could not be read point there
        for word, value in worth:
            points[self._which(word, text, starts, words)] += value
        return points[order]

    def covers(self, ids: list[Any], words: set[str], whole: str, load: Any) -> dict[Any, float]:
        """How much of the question a text covers, not how often one word repeats in a long one; half a point more where the question stands word for word."""
        return self.points(ids, self.asks(words, whole), load) if whole else dict.fromkeys(ids, 0.5)

    @staticmethod
    def asks(words: set[str], whole: str) -> list[tuple[str, float]]:
        return [*((w, 1 / len(words)) for w in words), (whole, 0.5)]
