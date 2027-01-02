"""The process that hears and speaks, on the person's computer (port 8767, this computer only). The desktop helper starts it when a page wants to talk, and it ends by itself when nobody has needed it for a while.

One door, a WebSocket. A page sends the sound of the microphone (16 kHz, 16 bits) and small messages; it gets back what was heard and the sound to play (24 kHz). Who may be heard is decided here (`floor.py`), for
all windows together: the microphone and the loudspeaker are with one of them at a time, the last that asked for them. Nothing is written to disk, neither sound nor words."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from agentoodle import speed
from agentoodle.voice import languages, ticket
from agentoodle.voice.floor import Floor
from agentoodle.voice.sounds import plain, sentences

logger = logging.getLogger("agentoodle.voice")
PORT = 8767
MODELS = Path(os.environ.get("AGENTOODLE_VOICE_MODELS") or Path.home() / ".agentoodle-desktop-host" / "voice-models")
ALONE = 600.0                      # seconds without any page before the memory is given back
AHEAD = 1.6                        # seconds of sound made in advance: enough to play on without a gap, little to throw away
DOUBT = 0.9                        # seconds a noise may hold up the speaker before it goes on
ORIGIN = re.compile(r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$")
AFTER_TALK = 25.0                  # seconds of silence after which it waits for its name again, when it does that


class Page:
    def __init__(self, door: Any) -> None:
        self.door, self.ear = door, None
        self.sound: asyncio.Queue[bytes | None] = asyncio.Queue()

    async def tell(self, **said: Any) -> None:
        try:
            await self.door.send(json.dumps(said, ensure_ascii=False))
        except Exception:  # noqa: BLE001 - it is gone; its own loop notices
            pass


class Service:
    def __init__(self, token: str) -> None:
        self.token, self.floor = token, Floor()
        self.pages: set[Page] = set()
        self.holder: Page | None = None
        self.models = self.speaker = self.names = None
        self.ready: asyncio.Task | None = None
        self.settings: dict[str, Any] = {"wake": False, "names": [], "say": {}, "hints": "", "keep_audio_days": 0, "language": languages.USUAL}
        self.more = asyncio.Event()
        self.plays_until, self.saying, self.held = 0.0, "", 0.0
        self.last_page = self.last_talk = time.monotonic()
        self.state = "idle"

    def _load(self) -> None:
        from agentoodle.voice.hearing import Models, Names
        from agentoodle.voice.speaking import Speaker

        self.speaker = Speaker(MODELS / "kokoro")
        sounds = self.speaker.sounds("american")
        self.models, self.names = Models(MODELS, sounds), Names(sounds)

    async def load(self) -> None:
        if self.ready is None:
            self.ready = asyncio.create_task(asyncio.to_thread(self._load))
        await asyncio.shield(self.ready)

    async def all(self, **said: Any) -> None:
        for p in list(self.pages):
            await p.tell(**said)

    async def is_(self, state: str, **more: Any) -> None:
        self.state = state
        await self.all(k="state", state=state, **more)

    # ------------------------------------------------------------------ the microphone
    def _set(self, given: dict[str, Any]) -> None:
        self.settings.update({k: v for k, v in given.items() if k in self.settings})
        self.speaker.say_names(self.settings["say"] or {})
        self.names.set(self.settings["names"] or [])
        if self.holder and self.holder.ear and not self.settings["wake"]:
            self.holder.ear.asleep = False

    async def listen(self, page: Page) -> None:
        from agentoodle.voice.hearing import Ear

        if self.holder is not None and self.holder is not page:
            await self.holder.tell(k="taken")                 # another window has the microphone now
            self.holder.ear = None
        if self.holder is not page:
            self._silence()
        page.ear = Ear(self.models, self.names, lambda: self.settings["hints"], lambda: languages.of(self.settings["language"])["hears"])
        page.ear.asleep = bool(self.settings["wake"])
        self.holder = page
        await self.is_("asleep" if page.ear.asleep else "listening")

    async def hears(self, page: Page) -> None:
        """Reads the microphone of one page, beside everything else."""
        while (sound := await page.sound.get()) is not None:
            while not page.sound.empty() and (more := page.sound.get_nowait()) is not None:
                sound += more
            if page.ear is None or page is not self.holder:
                continue
            for e in await asyncio.to_thread(page.ear.feed, sound):
                await self._heard(page, e)
            if self.held and time.monotonic() - self.held > DOUBT and self.floor.person_speaks and not self._words(page):
                await self._go_on(page)
            if (self.settings["wake"] and page.ear is not None and not page.ear.asleep and page.ear.stream is None and self.floor.now is None and not self.floor.person_waits
                    and time.monotonic() - self.last_talk > AFTER_TALK):
                page.ear.asleep = True
                await self.is_("asleep")

    def _words(self, page: Page) -> str:
        """What the person said so far, without what only came back from the loudspeaker."""
        said = re.findall(r"[a-z']+", page.ear.words if page.ear else "")
        own = set(re.findall(r"[a-z']+", self.saying.lower()))
        new = [w for w in said if w not in own]
        return " ".join(said) if said and (not self.saying or len(new) * 2 > len(said) or len(new) >= 3) else ""

    async def _go_on(self, page: Page) -> None:
        self.held = 0.0
        self.floor.person(False)
        await page.tell(k="go_on")
        await self.is_("speaking" if self.floor.now else "listening")
        self.more.set()

    async def _stop(self, page: Page) -> None:
        """The person really says something: who was speaking stops for good."""
        self.held = 0.0
        was = self._silence()
        await page.tell(k="stop", turn=was or "")
        await self.is_("interrupted", turn=was or "")

    def _silence(self) -> str:
        was = self.floor.interrupt()
        self.plays_until, self.saying = 0.0, ""
        return was.id if was else ""

    async def _heard(self, page: Page, e: dict[str, Any]) -> None:
        kind, heard = e["k"], e.pop("sound", None)
        if heard is not None and e.get("t") and self.settings["keep_audio_days"]:
            await asyncio.to_thread(self._keep, heard)
        self.last_talk = time.monotonic()
        speaking = self.floor.now is not None or self.plays_until > time.monotonic()
        if page.ear is not None and page.ear.asleep and kind in ("begins", "nothing"):
            if e.get("called"):                               # it sounded like the name and was not
                self.floor.person(False)
                await self.is_("speaking" if self.floor.now else "asleep")
            return                                            # somebody talks, not to us
        if kind == "called":
            if speaking:
                await self._stop(page)
            self.floor.person(True)
            await page.tell(k="called")
            await self.is_("listening")
        elif kind == "begins":
            self.floor.person(True)
            if speaking:
                self.held = time.monotonic()
                await page.tell(k="hold")                      # silent at once; whether it was the person shows in the next moment
            else:
                await self.is_("listening", hears=True)
        elif kind == "words":
            if self.held and self._words(page):
                await self._stop(page)
            if not self.held:
                await page.tell(k="words", t=e["t"])
        elif kind == "ahead":
            if not self.held:                                 # not sure yet that it is all: only for thinking
                await page.tell(**e)
        elif kind in ("said", "woke"):
            if self.held and not self._words_of(e["t"]):
                return await self._go_on(page)
            if self.held:
                await self._stop(page)
            asked = bool(e["rest"] if kind == "said" and e.get("whose") else e["t"])        # only the name: nothing to think about, it listens
            self.floor.person(False, waits=asked)
            await page.tell(**e)
            await self.is_("processing" if asked else "listening")
        elif kind == "nothing":
            if self.held:
                return await self._go_on(page)
            self.floor.person(False)
            await self.is_("processing" if self.floor.person_waits else "listening")

    def _keep(self, sound: Any) -> None:
        """Only when the person switched it on: what they said to us, for as many days as they set."""
        import wave

        place, now = MODELS.parent / "voice-records", time.time()
        place.mkdir(exist_ok=True)
        for f in place.glob("*.wav"):
            if now - f.stat().st_mtime > self.settings["keep_audio_days"] * 86400:
                f.unlink(missing_ok=True)
        with wave.open(str(place / f"{time.strftime('%Y-%m-%d %H-%M-%S')}-{int(now * 1000) % 1000:03}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes((sound * 32767).astype("int16").tobytes())

    def _words_of(self, text: str) -> bool:
        said, own = re.findall(r"[^\W\d_]+(?:'\w+)?", text.lower()), set(re.findall(r"[a-z']+", self.saying.lower()))
        return bool(said) and sum(w not in own for w in said) * 2 > len(said)

    # ------------------------------------------------------------------ the loudspeaker
    async def speaks(self) -> None:
        """Gives one sentence after the other to the page that has the loudspeaker."""
        while True:
            self.more.clear()
            now, page = time.monotonic(), self.holder
            if (done := self.floor.finished()) is not None and now >= self.plays_until:
                self.floor.heard(done.id)
                self.saying, self.last_talk = "", now
                if page:
                    await page.tell(k="heard", turn=done.id)
                if not any(t.said < len(t.sentences) for t in self.floor.turns.values()):
                    await self.is_("processing" if self.floor.person_waits else "listening")
                continue
            got = self.floor.next() if page is not None and self.speaker is not None and self.plays_until - now < AHEAD else None
            if got is None:
                try:
                    await asyncio.wait_for(self.more.wait(), 0.08)
                except asyncio.TimeoutError:
                    pass
                continue
            turn, sentence = got
            began = time.perf_counter()
            sound = await asyncio.to_thread(self.speaker.say, sentence, turn.voice)
            if turn.id not in self.floor.turns or page is not self.holder or not len(sound):
                continue                                       # interrupted while it was made
            if turn.said == 1:
                await self.is_("speaking", who=turn.who, turn=turn.id)
            self.saying = f"{self.saying} {sentence}"[-1200:]
            self.plays_until = max(self.plays_until, time.monotonic()) + len(sound) / 24000
            await page.tell(k="sound", turn=turn.id, who=turn.who, t=sentence, s=round(len(sound) / 24000, 2), ms=round((time.perf_counter() - began) * 1000))
            try:
                await page.door.send(sound.tobytes())
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ the door
    async def message(self, page: Page, m: dict[str, Any]) -> None:
        kind = m.get("k")
        if kind == "settings":
            was = self.settings["wake"]
            self._set(m)
            ear = self.holder.ear if self.holder else None
            if ear and self.settings["wake"] != was and self.state in ("asleep", "listening") and ear.stream is None:        # the line went on saying the other one until the next sentence (2027-01-02)
                ear.asleep = bool(self.settings["wake"])
                await self.is_("asleep" if ear.asleep else "listening")
        elif kind == "listen":
            self._set(m)
            await self.listen(page)
        elif kind == "say":
            text = str(m.get("t") or "")
            new = str(m.get("turn") or "") not in self.floor.turns
            if self.floor.ask(str(m.get("turn") or ""), str(m.get("who") or ""), sentences(plain(text), new), m.get("voice") or {}, str(m.get("rank") or "answer"), m.get("more") is not True):
                self.more.set()
        elif kind == "quiet":                                  # mute, or the person pressed stop
            was = self._silence()
            self.floor.person(False, waits=False)
            await page.tell(k="stop", turn=was)
            await self.is_("listening" if self.holder and self.holder.ear else "idle")
        elif kind == "drop":
            self.floor.drop(str(m.get("turn") or ""))
        elif kind == "answered":                               # the work is done and there was nothing to say
            self.floor.person_waits = False
            if self.state == "processing" and not self.floor.person_speaks:
                await self.is_("listening" if self.holder and self.holder.ear else "idle")
        elif kind == "sleep" and page.ear and self.settings["wake"]:        # always open, it would forget the sentence that has just begun
            page.ear.forget()
            page.ear.asleep = True
            await self.is_("asleep")
        elif kind == "wake" and page.ear:
            page.ear.asleep, self.last_talk = False, time.monotonic()
            await self.is_("listening")
        elif kind == "off":
            if self.holder is page:
                self._silence()
                self.holder = None
                await self.is_("idle")
                await self.all(k="free")
            page.ear = None
        elif kind == "preview":
            sound = await asyncio.to_thread(self.speaker.say, plain(str(m.get("t") or "Hello, this is how I sound."))[:300], m.get("voice") or {})
            await page.tell(k="preview", id=m.get("id"), s=round(len(sound) / 24000, 2))
            await page.door.send(sound.tobytes())
        elif kind == "check":                                  # the Models page: says something, reads it, and tells how long both took
            await page.tell(k="checked", id=m.get("id"), **await asyncio.to_thread(self._check))
        elif kind == "learn_name":                             # says the name in many voices and listens to what it understands
            await page.tell(k="learned_name", id=m.get("id"), **await asyncio.to_thread(self._learn, str(m.get("name") or "")))

    def _check(self) -> dict[str, Any]:
        import numpy as np

        a = time.monotonic()
        said = self.speaker.say("Good morning, this is a short test of hearing and speaking.", {"mix": {self.speaker.names[0]: 1}})
        b = time.monotonic()
        heard = self.models.read(np.interp(np.arange(0, len(said), 1.5), np.arange(len(said)), said / 32768).astype(np.float32), "", ["en"])
        return {"heard": heard, "speaks_ms": round((b - a) * 1000), "hears_ms": round((time.monotonic() - b) * 1000), **self.models.runs}

    def _learn(self, name: str) -> dict[str, Any]:
        """A name nobody trained a recognizer for: what does it write when somebody says it? Each of those counts as the name from then on."""
        from agentoodle.voice.hearing import NEARLY, Names

        also, right = [], 0
        voices = [n for n in self.speaker.names if n[0] in "ab"][::4]
        plain_name = Names(self.models.sounds)
        plain_name.set([{"key": "x", "name": name}])
        for n, v in enumerate(voices):
            sound = self.speaker.say(f"Hey {name}, what is the time?" if n % 2 else f"{name}, how is it going?", {"mix": {v: 1}, "speed": (0.9, 1.0, 1.15)[n % 3]})
            import numpy as np

            low = np.interp(np.arange(0, len(sound), 1.5), np.arange(len(sound)), sound / 32768).astype(np.float32)
            s = self.models.along.create_stream()
            s.accept_waveform(16000, np.concatenate([np.zeros(7200, dtype=np.float32), low * 0.7, np.zeros(9600, dtype=np.float32)]))
            while self.models.along.is_ready(s):
                self.models.along.decode_stream(s)
            text = self.models.along.get_result(s).strip().lower()
            if plain_name.find(text, near=NEARLY) and plain_name.find(self.models.read(low, name)):        # as it goes when somebody calls: near enough to be read, and read as the name
                right += 1
            if plain_name.find(text):
                continue
            said = re.sub(r"^(hey|hay|hi|a)\s+", "", text)
            said = re.split(r"\s+(?:what|what's|how|how's|is)\b", said)[0].strip()
            if 2 < len(said) <= 30 and said not in also and not (" " not in said and said in self.models.sounds.words):        # "gentle" is a word people say: it must not wake anybody
                also.append(said)
        return {"name": name, "also": also, "woke": right, "of": len(voices)}

    async def page(self, door: Any) -> None:
        from urllib.parse import parse_qs, urlsplit

        origin, asked = door.request.headers.get("Origin") or "", parse_qs(urlsplit(door.request.path).query)
        if not ORIGIN.match(origin) or not ticket.good(self.token, (asked.get("ticket") or [""])[0]):
            await door.close(4401, "no ticket")
            return
        page = Page(door)
        self.pages.add(page)
        await page.tell(k="state", state="loading" if self.speaker is None or self.names is None else self.state)
        ears = asyncio.create_task(self.hears(page))
        try:
            await self.load()
            await page.tell(k="ready", voices=self.speaker.names, state=self.state)
            async for m in door:
                if isinstance(m, bytes):
                    page.sound.put_nowait(m)
                    continue
                try:
                    await self.message(page, json.loads(m))
                except (ValueError, KeyError, TypeError) as exc:
                    await page.tell(k="error", t=f"{type(exc).__name__}: {exc}"[:300])
        except Exception as exc:  # noqa: BLE001 - closed, or the models are missing
            if "ConnectionClosed" not in type(exc).__name__:
                logger.exception("a page that talks")
                await page.tell(k="error", t=f"{type(exc).__name__}: {exc}"[:300])
        finally:
            self.pages.discard(page)
            self.last_page = time.monotonic()
            page.sound.put_nowait(None)
            ears.cancel()
            if self.holder is page:
                self._silence()
                self.holder = None
                self.floor.person(False, waits=False)
                await self.is_("idle")
                await self.all(k="free")

    async def run(self, port: int) -> None:
        from websockets.asyncio.server import serve

        async with serve(self.page, "127.0.0.1", port, max_size=2**22, ping_interval=20, open_timeout=60):
            speaks = asyncio.create_task(self.speaks())
            while self.pages or time.monotonic() - self.last_page < ALONE:
                await asyncio.sleep(2)
                if speaks.done():
                    logger.error("the speaking part ended: %r", speaks.exception())
                    speaks = asyncio.create_task(self.speaks())
            speaks.cancel()


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    a.add_argument("--port", type=int, default=PORT)
    port = a.parse_args().port
    speed.normal()
    if sys.stderr is None or sys.stdout is None:
        sys.stdout = sys.stderr = open(MODELS.parent / "voice.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("websockets").setLevel(logging.ERROR)
    logging.getLogger("faster_whisper").setLevel(logging.WARNING)       # it notes when and how long somebody spoke; that is written nowhere
    token = os.environ.get("DESKTOP_HOST_TOKEN") or ""
    if len(token) < 16:
        raise SystemExit("DESKTOP_HOST_TOKEN is missing; the desktop helper starts this with it.")
    asyncio.run(Service(token).run(port))


if __name__ == "__main__":
    main()
