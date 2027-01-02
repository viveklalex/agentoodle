"""Voices, names and the turn to speak (src/agentoodle/voice). The models themselves are not needed here; that they hear and speak is tried on the computer (docs/VOICE_PRD.md, 12)."""
import random

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agentoodle.db import PlatformSession
from agentoodle.main import app
from agentoodle.models import Agent
from agentoodle.voice import identity, ticket
from agentoodle.voice.floor import Floor
from agentoodle.voice.sounds import plain, sentences


@pytest.fixture
def client():
    from agentoodle.services.agents import seed_default_agents

    with PlatformSession() as db:
        seed_default_agents(db)
        db.commit()
    return TestClient(app)


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def floor(clock):
    return Floor(clock)


def _agent(db, name, **more):
    a = Agent(name=name, role="x", **more)
    db.add(a)
    db.flush()
    return a


def test_one_speaks_at_a_time_and_the_next_waits_for_the_end(floor):
    floor.ask("a", "Nova", ["One.", "Two."], {})
    floor.ask("b", "Alexander", ["Three."], {})
    assert [floor.next()[1], floor.next()[1]] == ["One.", "Two."]
    assert floor.next() is None                                # Alexander waits until Nova was heard
    assert floor.finished().id == "a" and floor.heard("a")
    turn, said = floor.next()
    assert (turn.who, said) == ("Alexander", "Three.")


def test_a_turn_grows_while_it_is_written(floor):
    floor.ask("a", "Nova", ["One."], {}, whole=False)
    assert floor.next()[1] == "One."
    assert floor.next() is None and floor.finished() is None     # more may come
    floor.ask("a", "Nova", ["Two."], {}, whole=True)
    assert floor.next()[1] == "Two." and floor.finished().id == "a"


def test_the_person_goes_before_everybody(floor, clock):
    floor.ask("a", "Nova", ["One.", "Two."], {})
    floor.next()
    floor.person(True)
    assert floor.next() is None
    assert floor.interrupt().id == "a"
    assert not floor.ask("a", "Nova", ["Three."], {})            # what was broken off is not taken up again
    floor.person(False)
    assert floor.next() is None


def test_news_waits_for_the_answer_and_for_a_pause_and_what_is_critical_does_not(floor, clock):
    floor.person(False, waits=True)
    floor.ask("n", "Alexander", ["The report is ready."], {}, "important")
    clock.now += 60
    assert floor.next() is None                                # the person still waits for an answer
    floor.ask("c", "Nova", ["I need your yes."], {}, "critical")
    assert floor.next()[0].id == "c" and floor.heard("c")
    floor.ask("a", "Nova", ["Here it is."], {})
    assert floor.next()[0].id == "a" and floor.heard("a")
    assert floor.next() is None
    clock.now += 3
    assert floor.next()[0].id == "n"


def test_nothing_is_said_twice_and_the_merely_informative_never(floor):
    assert floor.ask("a", "Nova", ["One."], {}) and floor.next() and floor.heard("a")
    assert not floor.ask("a", "Nova", ["One."], {})
    assert not floor.ask("i", "Nova", ["A page was opened."], {}, "informational")


def test_a_ticket_is_good_for_two_minutes_and_only_with_the_same_token():
    t = ticket.make("secret-of-this-house", 1000)
    assert ticket.good("secret-of-this-house", t, 1060)
    assert not ticket.good("secret-of-this-house", t, 1200) and not ticket.good("another", t, 1060)
    assert not ticket.good("secret-of-this-house", "9999999999." + t.split(".")[1], 1060) and not ticket.good("x", "")


def test_what_is_written_becomes_what_is_said():
    assert plain("excel_news_writer runs Python 3.15.3, _not_ 3.9") == "excel news writer runs Python three point fifteen point three, not three point nine"
    said = plain("## Result\n- **Laptops**: [three](https://x.y/z) found\n```py\nprint(1)\n```")
    assert "three" in said and not any(c in said for c in "#*[]`") and "http" not in said
    long = sentences("The three helpers are still at work on it, and the first one has found the rents in all parts of the town — the second one reads about schools, as you asked.")
    assert len(long) == 3 and " ".join(long).count("helpers") == 1 and max(map(len, long)) < 80 and sentences("Rent, schools, air.") == ["Rent, schools, air."]
    assert sentences("One is here. Two are there! And three?") == ["One is here.", "Two are there!", "And three?"]


def test_everybody_gets_a_voice_and_a_tone_of_their_own_and_keeps_them(client):
    with PlatformSession() as db:
        for n in range(40):
            _agent(db, f"Agent {n}")
        identity.ensure(db)
        db.commit()
        mine = {a.name: a.metadata_json["identity"] for a in db.scalars(select(Agent).where(Agent.is_system.is_(False)))}
        assert len({identity._sounds_like(i["voice"]) for i in mine.values()} | {identity._sounds_like(identity.overseer(db)["voice"])}) == len(mine) + 1
        assert identity.ensure(db) == 0
        assert {a.name: a.metadata_json["identity"] for a in db.scalars(select(Agent).where(Agent.is_system.is_(False)))} == mine


def test_thousands_of_voices_without_two_the_same_while_there_are_any():
    taken, chance = [], random.Random(1)
    for _ in range(120):
        taken.append(identity.another(taken, chance))
    assert len({identity._sounds_like(v) for v in taken}) == 120


def test_a_change_of_the_voice_changes_nothing_else_of_the_agent(client):
    with PlatformSession() as db:
        a = _agent(db, "Clerk", system_prompt="You file things.", allowed_tools=["web"], metadata_json={"acts": "asks"})
        db.commit()
    got = client.put("/api/v1/voice/people/Clerk", json={"voice": {"pitch": -2, "speed": 9}, "tone": "slow and deep"}).json()
    assert got["sound"]["pitch"] == -2 and got["sound"]["speed"] == 1.6 and got["tone"] == "slow and deep"
    with PlatformSession() as db:
        b = db.get(Agent, a.id)
        assert (b.name, b.system_prompt, b.allowed_tools, b.metadata_json["acts"]) == ("Clerk", "You file things.", ["web"], "asks")


def test_the_overseer_has_the_name_the_person_gives_it_and_nobody_else_takes_it(client):
    with PlatformSession() as db:
        _agent(db, "Clerk")
        db.commit()
    assert client.get("/api/v1/voice").json()["me"]["name"] == "Overseer"
    assert client.put("/api/v1/voice/people/overseer", json={"name": "Nova", "say": "no vah"}).json()["name"] == "Nova"
    who = client.get("/api/v1/voice/who").json()
    assert {"key": "overseer", "name": "Nova", "also": []} in who["names"] and who["say"]["Nova"] == "no vah"
    assert client.put("/api/v1/voice/people/Clerk", json={"name": "nova"}).status_code == 409
    assert client.put("/api/v1/voice/people/overseer", json={"name": "Clerk"}).status_code == 409
    assert client.put("/api/v1/voice/people/Nobody", json={"tone": "x"}).status_code == 404


def test_a_kept_voice_has_versions_and_who_used_it_keeps_the_sound_when_it_goes(client):
    with PlatformSession() as db:
        _agent(db, "Clerk")
        db.commit()
    v = client.post("/api/v1/voice/voices", json={"name": "Calm", "recipe": {"mix": {"bm_george": 1}, "pitch": -1}}).json()
    client.put("/api/v1/voice/people/Clerk", json={"voice": {"profile": v["id"]}})
    w = client.put(f"/api/v1/voice/voices/{v['id']}", json={"name": "Calm", "recipe": {"mix": {"bm_george": 1}, "pitch": -3}}).json()
    assert w["version"] == 2 and w["versions"][0]["recipe"]["pitch"] == -1
    assert client.get("/api/v1/voice/voices").json()["voices"][0]["used_by"] == ["Clerk"]
    assert client.delete(f"/api/v1/voice/voices/{v['id']}").status_code == 204
    clerk = next(p for p in client.get("/api/v1/voice/people").json() if p["name"] == "Clerk")
    assert clerk["sound"]["pitch"] == -3 and not clerk["voice"].get("profile")


def test_listening_all_the_time_and_keeping_sound_are_off_until_the_person_wants_them(client):
    now = client.get("/api/v1/voice").json()["settings"]
    assert now["wake"] is False and now["keep_audio_days"] == 0 and now["widget_at_start"] is False
    assert client.put("/api/v1/voice/settings", json={"wake": True}).json()["wake"] is True
    assert client.get("/api/v1/voice/who").json()["wake"] is True


class _Heard:
    """Stands for the three models: what is loud is speech; what was understood is given."""

    def __init__(self, along: str, read: str) -> None:
        self.words, self.text, self.loud, self.along, self.reads = along, read, False, self, 0

    def noticing(self): return self
    def accept_waveform(self, *a): self.loud = bool(abs(a[-1]).max() > 0.1)
    def is_speech_detected(self): return self.loud
    def empty(self): return True
    def create_stream(self): return self
    def is_ready(self, s): return False
    def get_result(self, s): return self.words

    def read(self, sound, names="", hears=None):
        self.reads += 1
        return self.text


@pytest.mark.parametrize("along, read, wakes, reads", [
    ("hey nova what is the time", "Hey Nova, what is the time?", "what is the time?", 1),
    ("heye over open the jobs page", "Hey Nova, open the jobs page.", "open the jobs page.", 1),      # mistaken by the one that writes along, read rightly
    ("hang over the towel please", "Hang over the towel, please.", None, 1),                          # near to the name, and not it
    ("buy some milk tomorrow", "Buy some milk tomorrow.", None, 0),                                   # nothing like it: not even read
])
def test_only_its_name_wakes_it_and_what_sounds_like_it_is_read_first(along, read, wakes, reads):
    import numpy as np

    from agentoodle.voice.hearing import Ear, Names

    says = {"hey": "hA", "nova": "nOvə", "over": "Ovəɹ", "hang": "hæŋ", "heye": "hI"}

    class Sounds:
        def word(self, w): return says.get(w.lower(), "ksʃ" + w.lower())
    names, models = Names(Sounds()), _Heard(along, read)
    names.set([{"key": "overseer", "name": "Nova"}])
    ear = Ear(models, names)
    ear.asleep = True
    got = ear.feed((np.full(16000, 12000, dtype=np.int16)).tobytes())
    for _ in range(40):
        got += ear.feed(np.zeros(1600, dtype=np.int16).tobytes())
        if ear.reading is not None:
            ear.reading.result(5)
    woke = [e["t"] for e in got if e["k"] == "woke"]
    assert woke == ([wakes] if wakes else []) and models.reads == reads and ear.asleep is (wakes is None)


def test_the_round_has_a_soft_edge_and_a_ring_of_options_around_it():
    import math

    from agentoodle.voice.orb import HOLE, RING, Orb, buttons

    for scale in (1.0, 1.25, 1.5, 2.0):
        o = Orb(scale)
        o.look["state"] = "listening"
        seen = [o.draw(n * .05) for n in range(20)][-1]
        side = o.sizes()[2]
        cover = seen[side // 2, :, 3]
        assert cover[side // 2] == 1 and cover[0] < .1 and seen.shape[:2] == (side, side)          # nothing is there around the ball until the pointer comes
        assert [name for _, _, name in buttons(o.look)] == ["Mute", "Chat", "Open", "Close"]       # no pause
        assert o.hit(side // 2, side // 2) == "ball" and o.hit(1, 1) == ""
        o.inside = True
        seen = [o.draw(1 + n * .05) for n in range(20)][-1]
        wide, high = o.whole()
        mid, far = wide / 2, (RING + HOLE) / 2 * scale
        assert seen.shape[:2] == (high, wide) and wide == high and seen[0, 0, 3] == 0 and o.hit(mid, mid) == "ball"
        at = lambda turn, far=far: o.hit(mid + math.sin(math.radians(turn)) * far, mid - math.cos(math.radians(turn)) * far)  # noqa: E731
        assert [at(0), at(90), at(180), at(270)] == ["mute", "chat", "open", "off"] and [at(44), at(46), at(-44), at(-46)] == ["mute", "chat", "mute", "off"]
        assert at(0, (RING + 2) * scale) == "" and at(0, (HOLE - 3) * scale) == "ring"             # beside it nothing is pressed
        before = seen[round(mid), round(mid + far) + 8, :3].sum()
        o.over = "chat"
        assert o.draw(3.0)[round(mid), round(mid + far) + 8, :3].sum() > before + .1               # what is under the pointer lights up
    o.look["muted"] = True
    assert buttons(o.look)[0][2] == "Unmute"
    o.look.update(state="idle", text="The microphone is not there.")
    assert buttons(o.look)[0][0] == "start"
    o.inside = False
    seen = [s for n in range(20) if (s := o.draw(4 + n * .05)) is not None][-1]
    assert o.whole()[0] > o.whole()[1] and seen[:, :200, 3].max() > .9 and o.hit(60, o.whole()[1] / 2) == ""          # a sentence stands beside it, without the pointer


def test_a_page_that_windows_brought_back_without_its_round_is_ended(monkeypatch):
    import socket
    from types import SimpleNamespace

    from agentoodle.voice import host

    ended, mine = [], host.DATA / "voice-window"
    with socket.socket() as there, socket.socket() as gone:
        there.bind(("127.0.0.1", 0))
        there.listen()
        gone.bind(("127.0.0.1", 0))                             # bound, but nobody listens
        alive, dead = there.getsockname()[1], gone.getsockname()[1]
        lines = [f"11 msedge.exe --app=x/voice.html#orb={alive}.k --user-data-dir={mine}", f"12 msedge.exe --app=x/voice.html#orb={dead}.k --user-data-dir={mine}",
                 f"13 msedge.exe --app=x/voice.html#orb={dead}.k --user-data-dir=C:\\other", "14 msedge.exe --profile-directory=Default"]

        def run(command, **_):
            if command[0] == "taskkill":
                ended.append(command[2])
            return SimpleNamespace(stdout="\n".join(lines))
        monkeypatch.setattr(host.subprocess, "run", run)
        assert host._strays() == 1 and ended == ["12"]


def test_only_the_name_means_it_listens_and_does_not_think():
    import asyncio
    from types import SimpleNamespace

    from agentoodle.voice import server

    async def go():
        s, told = server.Service("t" * 20), []

        async def tell(**m):
            told.append(m)
        page = SimpleNamespace(tell=tell, ear=SimpleNamespace(asleep=False, words="", stream=None))
        s.holder = page
        s.pages = [page]
        await s._heard(page, {"k": "said", "t": "Overseer.", "whose": "overseer", "rest": ""})
        assert s.state == "listening" and not s.floor.person_waits
        await s._heard(page, {"k": "said", "t": "Overseer, what is new?", "whose": "overseer", "rest": "what is new?"})
        assert s.state == "processing" and s.floor.person_waits
        await s.message(page, {"k": "answered"})
        assert s.state == "listening" and not s.floor.person_waits
        s.speaker, s.names = SimpleNamespace(say_names=lambda _: None), SimpleNamespace(set=lambda _: None)
        for wake, state in ((True, "asleep"), (True, "asleep"), (False, "listening")):      # the switch in Profile shows at once
            await s.message(page, {"k": "settings", "wake": wake})
            assert s.state == state and page.ear.asleep is wake and told[-1]["state"] == state
    asyncio.run(go())


def test_a_sentence_right_at_the_start_has_quiet_before_it():
    """Said the moment the microphone opened, its first word, the name, was lost."""
    from types import SimpleNamespace

    import numpy as np

    from agentoodle.voice import hearing

    got, n = [], hearing.STEP
    along = SimpleNamespace(create_stream=lambda: SimpleNamespace(accept_waveform=lambda rate, x: got.append(x)), is_ready=lambda s: False, get_result=lambda s: "")
    notices = SimpleNamespace(accept_waveform=lambda x: None, is_speech_detected=lambda: True, empty=lambda: True)
    ear = hearing.Ear(SimpleNamespace(along=along, noticing=lambda: notices), SimpleNamespace(find=lambda *a, **k: None))
    ear.feed((np.ones(n, dtype=np.int16) * 9000).tobytes())
    assert len(got[0]) >= 0.4 * hearing.RATE and not got[0][:-n].any() and got[0][-n:].all()


def test_what_was_said_is_told_in_a_moment_of_silence_and_read_in_the_language_chosen():
    """The thinking begins before it is sure that nothing more comes; going on speaking, it is told anew."""
    from types import SimpleNamespace

    import numpy as np

    from agentoodle.voice import hearing

    got, n, languages = [], hearing.STEP, []
    loud = [True]
    along = SimpleNamespace(create_stream=lambda: SimpleNamespace(accept_waveform=lambda rate, x: None), is_ready=lambda s: False, get_result=lambda s: "what is new")

    def read(sound, names="", hears=None):
        languages.append(hears)
        return "What is new?"
    ear = hearing.Ear(SimpleNamespace(along=along, read=read, noticing=lambda: SimpleNamespace(accept_waveform=lambda x: None, is_speech_detected=lambda: loud[0], empty=lambda: True)),
                      SimpleNamespace(find=lambda *a, **k: None), hears=lambda: ["hi"])

    def hear(seconds, speaks):
        loud[0], out = speaks, []
        for _ in range(int(seconds * hearing.RATE / n)):
            out += ear.feed(np.ones(n, dtype=np.int16).tobytes())
            if ear.reading is not None:
                ear.reading.result(5)
        return [e["k"] for e in out if e["k"] in ("ahead", "said")]
    assert hear(0.5, True) == [] and hear(0.3, False) == ["ahead"]
    assert hear(0.5, True) == [] and hear(1.2, False) == ["ahead", "said"] and languages == [["hi"], ["hi"]]


def test_hindi_is_pronounced_from_its_letters():
    from agentoodle.voice import indic, languages, sounds

    assert ["".join(indic.word(w)) for w in ("क्या", "करना", "तैयार", "हूँ", "हिंदी")] == ["kjˈaː", "kəɾnˈaː", "tɛːjˈaːɾ", "hˈu\u0303ː", "hɪndˈiː"]
    assert sounds.sentences("नमस्ते। Report तैयार है।") == ["नमस्ते।", "Report तैयार है।"]
    assert languages.of("nothing")["name"] == "English (India)" and all(v["hears"] and v["says"] for v in languages.LANGUAGES.values())


def test_the_first_breath_of_an_answer_is_short():
    from agentoodle.voice.sounds import sentences

    said = "Your interview is on Thursday, at four in the afternoon, and the report is ready. Shall I open it?"
    assert sentences(said, True)[0] == "Your interview is on Thursday," and len(sentences(said)) == 2 and " ".join(sentences(said, True)) == said
    assert sentences("Good morning, Vivek. All is quiet.", True) == ["Good morning, Vivek.", "All is quiet."]


def test_when_a_sentence_hangs():
    from agentoodle.voice.hearing import hangs

    assert all(hangs(t) for t in ("The reason is", "I want to", "What is", "remind me and", "Open the..."))
    assert not any(hangs(t) for t in ("Explain what a database index is.", "Tell me where the report is", "How are you?", "Open the calendar."))


def test_the_page_speaks_only_with_ranks_the_service_knows():
    """"One moment, the model is overloaded" was thrown away in silence, because the page called it urgent (2027-01-02)."""
    import re
    from pathlib import Path

    from agentoodle.voice.floor import RANK

    page = (Path(__file__).parents[1] / "src/agentoodle/static/voice.js").read_text(encoding="utf-8")
    assert set(re.findall(r"rank: '(\w+)'", page)) <= set(RANK) and "critical" in re.findall(r"rank: '(\w+)'", page)
