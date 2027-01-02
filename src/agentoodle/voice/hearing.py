"""Sound to text on the person's computer. Three models share the work: one notices that somebody speaks (Silero), one writes along while they do (Zipformer, in steps of a third of a second), and one
reads the whole sentence once more when it is over (Whisper), because it hears names and endings better. That one is the large one on the graphics card where there is room for it: it knows the English of India and a
hundred languages, and is done in a third of the time the small one takes on the processor (2027-01-02).

When is a sentence over? People stop to think. After a short silence the sentence is read; one that ends like a whole one is taken, one that hangs ("and", "because") is waited for.

While nobody has called it, only its name counts (`asleep`): what is said then is compared with the name by its sound and forgotten at once. It is written nowhere and sent nowhere."""
from __future__ import annotations

import json
import logging
import os
import re
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

from agentoodle.voice import indic
from agentoodle.voice.sounds import STRESS, Sounds

logger = logging.getLogger("agentoodle.voice")
RATE, STEP = 16000, 512
BEFORE = int(0.45 * RATE)                # what was heard just before speech was noticed belongs to it
READ_AFTER, WHOLE, HANGING = 0.1, 0.72, 1.9          # seconds of silence after it was noticed (that takes 0.2): read it; a whole sentence is over; one that hangs
WORD = rf"[A-Za-z0-9']+|{indic.LETTERS.pattern}"
NEARLY = 0.5                              # asleep: so much of a name may sound different for the sentence to be read at all
OPEN_END = re.compile(r"(?:[,…-]|\.\.\.|\b(?:and|or|but|so|because|the|a|an|to|of|for|with|in|on|at|from|by|if|when|that|which|my|your|is|are|was|i|um|uh|er|like|then|also))[.\s]*$", re.I)
ASKS = re.compile(r"\b(?:what|where|who|how|when|why|which|whether)\s+\S.*\s(?:is|are|was|were)[.\s]*$", re.I)
MADE_UP = {"you", "thank you", "thanks for watching", "thank you for watching", "bye", "so", "oh", "hmm", "uh", "um", "okay", ""}      # what Whisper writes when there was only noise


def hangs(text: str) -> bool:
    """Whether more has to come. "The reason is" hangs, "explain what an index is" is whole: it cost a second of waiting (2027-01-02)."""
    return bool(OPEN_END.search(text)) and not ASKS.search(text)


def plain_signs(sounds: Sounds, words: list[str]) -> str:
    return "".join(s for w in words for s in sounds.word(w) if s not in STRESS)


NEAR = [set("iɪᵻ"), set("əɐʌæaᵊɜ"), set("ɛeAæ"), set("ɔɑOɒ"), set("uʊ"), set("td"), set("pb"), set("kɡ"), set("fv"), set("szʃʒ"), set("ʧʤ"), set("mnŋ"), set("lɹ"), set("θðf")]


def _unlike(a: str, b: str) -> float:
    """How far two words are apart by their sounds; sounds that are easily mistaken count half."""
    row = [0.8 * i for i in range(len(b) + 1)]
    for i, x in enumerate(a, 1):
        last, row[0] = row[0], 0.8 * i
        for j, y in enumerate(b, 1):
            cost = 0.0 if x == y else 0.45 if any(x in n and y in n for n in NEAR) else 1.0
            last, row[j] = row[j], min(row[j] + 0.8, row[j - 1] + 0.8, last + cost)
    return row[-1]


class Names:
    """Who is called in a sentence, by the sound of the name and not by its letters: a recognizer writes a name it does not know in other words each time."""

    def __init__(self, sounds: Sounds) -> None:
        self.sounds, self.known = sounds, []

    def set(self, names: list[dict[str, Any]]) -> None:
        """[{"key": …, "name": "Nova", "also": ["no va"]}]"""
        self.known = [(n["key"], plain_signs(self.sounds, re.findall(WORD, said)), exact) for n in names for said, exact in [(n["name"], False), *((a, True) for a in n.get("also") or [])] if said]

    def find(self, text: str, first: int = 5, also: bool = True, near: float = 0.0) -> tuple[str, str, int] | None:
        """(whose name, what was said after it, how many words stood before it). Only at the beginning, or as the very last word: in the middle a name is mostly spoken about.
        `also`: what the recognizer that writes along makes of the name counts too. `near`: so much of it may be different; enough to look closer, not to answer."""
        words = re.findall(WORD, text)
        best: tuple[float, str, int, int] | None = None
        for key, sound, exact in self.known:
            if len(sound) < 2 or exact and not also:
                continue
            may = max(near, 0.06 if exact else 0.24 if len(sound) > 4 else 0.13) * len(sound)
            for i in range(len(words)):
                for n in range(1, 5):
                    if i + n > len(words) or i >= first and i + n != len(words):
                        continue
                    heard = plain_signs(self.sounds, words[i:i + n])
                    if abs(len(heard) - len(sound)) > 3:
                        continue
                    d = _unlike(heard, sound)
                    if d <= may and (best is None or (d, i) < best[:1] + (best[2],)):
                        best = (d, key, i, n)
        if best is None:
            return None
        _, key, i, n = best
        rest = text
        for w in words[:i + n]:
            at = rest.find(w)
            rest = rest[at + len(w):]
        before = words[:i]
        if i + n == len(words) and i >= first:
            rest = text[:text.rfind(words[i])]
        return key, rest.lstrip(" ,.!?;:-'’s" if rest[:2] in ("'s", "’s") else " ,.!?;:-").strip(), len(before)


def _graphics() -> bool:
    """Whether there is a graphics card, and the library that reckons on it: other programs on this computer bring it along."""
    import ctranslate2

    if not ctranslate2.get_cuda_device_count():
        return False
    home = Path.home()
    for place in [*os.environ.get("AGENTOODLE_CUDA", "").split(os.pathsep), home / "llm" / "llama.cpp", home / "AppData/Local/Programs/Ollama/lib/ollama/cuda_v12", *os.environ.get("PATH", "").split(os.pathsep)]:
        if str(place) and (Path(place) / "cublas64_12.dll").exists():
            os.environ["PATH"] = f"{place}{os.pathsep}{os.environ.get('PATH', '')}"          # it is looked for there, by its name
            os.add_dll_directory(str(place))
            return True
    return False


class Models:
    """Loaded once, shared by all who listen."""

    def __init__(self, folder: Path, sounds: Sounds) -> None:
        import sherpa_onnx
        from faster_whisper import WhisperModel

        z = folder / "zipformer-en"
        part = lambda n: str(z / f"{n}-epoch-99-avg-1-chunk-16-left-128.int8.onnx")  # noqa: E731
        self.along = sherpa_onnx.OnlineRecognizer.from_transducer(tokens=str(z / "tokens.txt"), encoder=part("encoder"), decoder=part("decoder"), joiner=part("joiner"), num_threads=2, provider="cpu")
        self.folder, self.sounds, self.so, self.make = folder, sounds, sherpa_onnx, WhisperModel
        self.runs: dict[str, str] = {}
        self.whole = self._chosen() or self._small()

    def _runs(self, name: str, on: str) -> None:
        self.runs = {"name": name, "on": on}
        try:
            (self.folder.parent / "voice-hearing.json").write_text(json.dumps(self.runs), encoding="utf-8")        # the Models page shows it
        except OSError:
            pass

    def _chosen(self) -> Any:
        """The one that was chosen on the Models page, else the most accurate one that is here (store.py). On the graphics card; without one only if the person wanted this very one, for a large one reads slower than one speaks."""
        from agentoodle.voice import host, store

        name = store.chosen()
        if not name or name == "whisper-base.en" and not host._note().get("hears_with"):
            return None
        for on, how in (("cuda", "int8_float16"), ("cpu", "int8")):
            if on == "cuda" and not _graphics() or on == "cpu" and host._note().get("hears_with") != name:
                continue
            try:
                m = self.make(str(self.folder / name), device=on, compute_type=how, cpu_threads=4)
                list(m.transcribe(np.zeros(RATE, dtype=np.float32), language="en", beam_size=1)[0])      # the first time takes longer than all others
                self.all_languages = bool(m.model.is_multilingual)
                self._runs(name, "graphics card" if on == "cuda" else "processor")
                return m
            except Exception as exc:  # noqa: BLE001 - no room on the card just now, or another one: then the next way
                logger.warning("%s cannot run on %s: %s", name, on, str(exc)[:300])
        return None

    def _small(self) -> Any:
        self.all_languages = False
        self._runs("whisper-base.en", "processor")
        m = self.make(str(self.folder / "whisper-base.en"), device="cpu", compute_type="int8", cpu_threads=4)
        list(m.transcribe(np.zeros(RATE, dtype=np.float32), language="en", beam_size=1)[0])
        return m

    def noticing(self) -> Any:
        c = self.so.VadModelConfig()
        c.silero_vad.model, c.sample_rate = str(self.folder / "silero" / "onnx" / "model.onnx"), RATE
        c.silero_vad.threshold, c.silero_vad.min_speech_duration, c.silero_vad.min_silence_duration = 0.5, 0.05, 0.12
        return self.so.VoiceActivityDetector(c, buffer_size_in_seconds=60)

    def read(self, sound: np.ndarray, names: str = "", hears: list[str] | None = None) -> str:
        """The whole sentence. `names`: those that may occur, so that they are written as they are written. `hears`: the languages it may be in."""
        try:
            return self._read(sound, names, hears or ["en"])
        except RuntimeError as exc:                           # somebody else took the room on the card: this sentence is not lost
            if not self.all_languages:
                raise
            logger.warning("the graphics card failed while reading: %s", str(exc)[:300])
            self.whole = self._small()
            return self._read(sound, names, ["en"])

    def _read(self, sound: np.ndarray, names: str, hears: list[str]) -> str:
        language = hears[0] if self.all_languages else "en"
        if len(hears) > 1 and self.all_languages:
            sure = dict(self.whole.detect_language(sound)[2])
            language = max(hears, key=lambda h: sure.get(h, 0.0))
        parts = [p for p in self.whole.transcribe(sound, language=language, beam_size=3, without_timestamps=True, condition_on_previous_text=False, initial_prompt=names or None)[0]]
        if not parts or all(p.no_speech_prob > 0.7 and p.avg_logprob < -0.8 for p in parts):
            return ""
        return " ".join(p.text.strip() for p in parts).strip()


class Ear:
    """One microphone. `feed` takes its sound and gives back what happened: speech begins, words so far, the name was called, the whole sentence."""

    def __init__(self, models: Models, names: Names, hints: Callable[[], str] = lambda: "", hears: Callable[[], list[str]] = lambda: ["en"]) -> None:
        self.m, self.names, self.hints, self.hears = models, names, hints, hears
        self.asleep = False
        self.notices = models.noticing()
        self.rest = np.zeros(0, dtype=np.float32)
        self.reader = ThreadPoolExecutor(1, thread_name_prefix="voice-read")
        self.before: deque[np.ndarray] = deque(maxlen=max(1, BEFORE // STEP))
        self._new()

    def _new(self) -> None:
        self.speech: list[np.ndarray] = []
        self.stream, self.words, self.silence, self.reading, self.called, self.told = None, "", 0.0, None, False, False

    def forget(self) -> None:
        self._new()
        self.before.clear()

    def feed(self, sound: bytes) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        whole = np.concatenate([self.rest, np.frombuffer(sound, dtype=np.int16).astype(np.float32) / 32768])
        n = len(whole) // STEP * STEP
        self.rest = whole[n:]
        for i in range(0, n, STEP):
            self._step(whole[i:i + STEP], out)
        return out

    def _step(self, piece: np.ndarray, out: list[dict[str, Any]]) -> None:
        self.notices.accept_waveform(piece)
        speaks = self.notices.is_speech_detected()
        while not self.notices.empty():
            self.notices.pop()
        if self.stream is None:
            self.before.append(piece)
            if not speaks:
                return
            self.stream = self.m.along.create_stream()
            self.speech, self.silence = [np.zeros(STEP, dtype=np.float32)] * (self.before.maxlen - len(self.before)) + list(self.before), 0.0      # spoken the moment the microphone opened, or close on another sentence: without quiet before it the first word, its name, is lost (5 of 5, 2027-01-02)
            self.before.clear()
            self._along(np.concatenate(self.speech))
            out.append({"k": "begins"})
            return
        self.speech.append(piece)
        self._along(piece)
        words = self.m.along.get_result(self.stream).strip().lower()
        if words != self.words:
            self.words = words
            if self.asleep and not self.called and self.names.find(words, also=False):
                self.called = True
                out.append({"k": "called"})
            if not self.asleep or self.called:
                out.append({"k": "words", "t": words})
        if speaks:
            self.silence, self.reading, self.told = 0.0, None, False                # it goes on: what was read so far is read again with the rest
            return
        self.silence += STEP / RATE
        if self.reading is None and self.silence >= READ_AFTER:
            self.reading = self.reader.submit(self._whole, np.concatenate(self.speech), self.words, self.called)      # beside the listening, so nothing of it is late
        if self.reading is not None and not self.told and self.reading.done():
            self.told = True
            self._ahead(out, self.reading.result()[0])
        if self.reading is not None and self.silence >= (HANGING if hangs(self.words) else WHOLE) and (self.reading.done() or self.silence >= HANGING):
            text, took = self.reading.result()
            if self.silence >= HANGING or not hangs(text):
                self._over(out, text, took)

    def _ahead(self, out: list[dict[str, Any]], text: str) -> None:
        """What was said so far, told before it is sure that nothing more comes: whoever has to think about it can begin. Nothing may be done for it yet."""
        whose = self.names.find(text, also=False) if text and not hangs(text) else None
        if whose or text and not self.asleep and not hangs(text):
            out.append({"k": "ahead", "t": text, "whose": whose[0] if whose else "", "rest": whose[1] if whose else text})

    def _along(self, piece: np.ndarray) -> None:
        self.stream.accept_waveform(RATE, piece)
        while self.m.along.is_ready(self.stream):
            self.m.along.decode_stream(self.stream)

    def _whole(self, sound: np.ndarray, words: str, called: bool) -> tuple[str, float]:
        if self.asleep and not called and not self.names.find(words, near=NEARLY):
            return "", 0.0                                     # nothing in it sounds like a name: it is not even read
        began = time.perf_counter()
        text = self.m.read(sound, self.hints(), self.hears())
        return "" if not words and re.sub(r"[^\w ]", "", text.lower()).strip() in MADE_UP else text, time.perf_counter() - began

    def _over(self, out: list[dict[str, Any]], text: str, took: float) -> None:
        called, words, sound = self.called, self.words, np.concatenate(self.speech)
        seconds = len(sound) / RATE
        asleep = self.asleep
        self._new()
        if asleep:
            read = self.names.find(text, also=False)
            found = read or self.names.find(words, also=False)        # the one that writes along is easily mistaken in a name: what it took for one has to be read as one too
            if not found:
                out.append({"k": "nothing", "called": called})
                return
            self.asleep = False
            out.append({"k": "woke", "whose": found[0], "t": read[1] if read else text, "s": round(seconds, 2), "sound": sound})
            return
        whose = self.names.find(text, also=False) if text else None
        out.append({"k": "said", "t": text, "whose": whose[0] if whose else "", "rest": whose[1] if whose else text, "s": round(seconds, 2), "ms": round(took * 1000), "sound": sound} if text else {"k": "nothing"})
