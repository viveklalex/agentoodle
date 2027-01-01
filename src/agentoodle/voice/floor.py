"""Who may be heard. One voice at a time, whoever asks, whatever window it comes from; the person before everybody. No model decides here: it is a queue with rules (docs/VOICE_PRD.md, 8.2).

A turn belongs to one speaker and grows while its text is still being written. What the person interrupts is dropped; what others want to say waits until the person's talk is over."""
from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

URGENT, ANSWER, NEWS = 0, 1, 2              # something critical; an answer to the person; an important word nobody asked for. What is only informative is never spoken
RANK = {"critical": URGENT, "answer": ANSWER, "important": NEWS}
QUIET = 2.5                                 # seconds without the person's talk before somebody begins of their own accord


@dataclass
class Turn:
    id: str
    who: str
    voice: dict[str, Any]
    rank: int = ANSWER
    sentences: list[str] = field(default_factory=list)
    said: int = 0                           # sentences that were given to the loudspeaker
    whole: bool = False                     # nothing more comes
    at: float = field(default_factory=time.monotonic)


class Floor:
    def __init__(self, clock: Any = time.monotonic) -> None:
        self.clock = clock
        self.turns: OrderedDict[str, Turn] = OrderedDict()
        self.now: Turn | None = None
        self.over: OrderedDict[str, str] = OrderedDict()          # turn → heard, interrupted or dropped: the same thing is never said twice
        self.person_speaks = self.person_waits = False            # the person is talking; they said something and no answer was heard yet
        self.last_talk = -1e9

    def ask(self, turn: str, who: str, sentences: list[str], voice: dict[str, Any], rank: str = "answer", whole: bool = True) -> bool:
        """Somebody wants to say this; more may follow under the same turn. False when it is not wanted (any more)."""
        if turn in self.over or rank not in RANK:
            return False
        t = self.turns.get(turn)
        if t is None:
            t = self.turns[turn] = Turn(turn, who, voice, RANK[rank], at=self.clock())
        t.sentences += sentences
        t.whole = t.whole or whole
        return True

    def _end(self, t: Turn, how: str) -> None:
        self.turns.pop(t.id, None)
        self.over[t.id] = how
        while len(self.over) > 2000:
            self.over.popitem(last=False)
        if self.now is t:
            self.now = None
            self.last_talk = self.clock()

    def _may(self, t: Turn) -> bool:
        if self.person_speaks:
            return False
        if t.rank == ANSWER:
            return True
        if self.person_waits and t.rank != URGENT:
            return False
        return t.rank == URGENT or self.clock() - self.last_talk >= QUIET

    def next(self) -> tuple[Turn, str] | None:
        """The next sentence that may be heard, and whose it is."""
        if self.person_speaks:
            return None
        if self.now is None:
            ready = [t for t in self.turns.values() if t.said < len(t.sentences) and self._may(t)]
            if not ready:
                return None
            self.now = min(ready, key=lambda t: (t.rank, t.at))
            if self.now.rank == ANSWER:
                self.person_waits = False
        t = self.now
        if t.said < len(t.sentences):
            t.said += 1
            return t, t.sentences[t.said - 1]
        return None

    def heard(self, turn: str) -> bool:
        """The loudspeaker is done with all it was given. Then the next one may begin, when this one has nothing more to say."""
        t = self.turns.get(turn)
        if t is not None and t.whole and t.said >= len(t.sentences):
            self._end(t, "heard")
            return True
        return False

    def finished(self) -> Turn | None:
        """The one who has the floor but turned out to have nothing (more) to say."""
        t = self.now
        return t if t is not None and t.whole and t.said >= len(t.sentences) else None

    def interrupt(self) -> Turn | None:
        """The person speaks: who was talking stops for good, other answers to what they asked before are dropped, news waits."""
        was = self.now
        for t in [t for t in self.turns.values() if t is was or t.rank == ANSWER]:
            self._end(t, "interrupted" if t is was else "dropped")
        return was

    def drop(self, turn: str) -> bool:
        t = self.turns.get(turn)
        if t is not None:
            self._end(t, "dropped")
        return t is not None

    def person(self, speaks: bool, waits: bool | None = None) -> None:
        self.person_speaks = speaks
        if waits is not None:
            self.person_waits = waits
        self.last_talk = self.clock()
