"""Everybody has a face of its own: kept as the choice of its parts, drawn once, the same everywhere (voice/faces.py)."""
import asyncio
import base64
import json
import random

import pytest
from fastapi.testclient import TestClient

from agentoodle.db import PlatformSession
from agentoodle.main import app
from agentoodle.models import Agent
from agentoodle.voice import faces, identity

WEBP = "data:image/webp;base64," + base64.b64encode(b"RIFF\x10\x00\x00\x00WEBPVP8 tiny").decode()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def _new(*names, **more):
    with PlatformSession() as db:
        some = [Agent(name=n, role="does things", lifecycle_type="persistent", status="active", metadata_json={"named_by": "person", **more}) for n in names]
        db.add_all(some)
        db.commit()
        return [str(a.id) for a in some]


def _gone(*numbers):
    from uuid import UUID

    with PlatformSession() as db:
        for n in numbers:
            a = db.get(Agent, UUID(n))
            a.status, a.name = "retired", f"{a.name} {n[:8]}"                  # a name is free again only when nobody in the record has it
        db.commit()


def _face(number):
    from uuid import UUID

    with PlatformSession() as db:
        return ((db.get(Agent, UUID(number)).metadata_json or {}).get("identity") or {}).get("face")


SAME = {"looks": "man", "skin": "tan", "hair": "short", "colour": "black", "eyes": "brown", "beard": "full", "glasses": "none", "hat": "none", "headset": "no", "top": "blue", "mouth": "smile"}


def _everybody_the_same(asked):
    async def ask(role, messages, schema="json"):
        asked.append(json.loads(messages[1]["content"]))
        return {"content": json.dumps({"names": [{"agent": a["agent"], "is_called": "person", "name": a["agent"], "position": "x", "sign": "🧮", "face": SAME} for a in asked[-1]["agents"]]})}
    return ask


def test_many_made_at_once_all_get_a_face_and_no_two_look_alike(client):
    numbers, asked = _new(*(f"Facey{i}" for i in range(25))), []
    try:
        asyncio.run(identity.name_them(PlatformSession, _everybody_the_same(asked)))
        some = [_face(n) for n in numbers]
        assert all(some) and not any(faces._alike(a, b) for i, a in enumerate(some) for b in some[:i])
        assert {f["looks"] for f in some} == {False} and {f["skin"] for f in some} == {"#dd9f74"}          # what the person is stays; clothes, hair and ground differ
        with PlatformSession() as db:
            assert identity.overseer(db)["face"]
        asyncio.run(identity.name_them(PlatformSession, _everybody_the_same(asked)))
        assert len(asked) == 1 and [_face(n) for n in numbers] == some                                      # it stays for good
    finally:
        _gone(*numbers)


def test_a_name_used_again_gets_a_face_of_its_own(client):
    (first,), asked = _new("Renewed"), []
    asyncio.run(identity.name_them(PlatformSession, _everybody_the_same(asked)))
    was = _face(first)
    _gone(first)
    (second,) = _new("Renewed")
    asyncio.run(identity.name_them(PlatformSession, _everybody_the_same(asked)))
    assert _face(second) and _face(first) == was                                                            # whoever is gone keeps theirs in the record
    there = {p["key"]: p for p in client.get("/api/v1/faces").json()["people"]}
    assert there[first]["here"] is False and there[second]["here"] is True
    _gone(second)


def test_a_face_is_given_also_when_the_model_says_nonsense(client):
    (number,) = _new("Nonsensia")

    async def ask(role, messages, schema="json"):
        return {"content": json.dumps({"names": [{"agent": "Nonsensia", "is_called": "person", "name": "Nonsensia", "position": "x", "face": {"hair": "tentacles", "skin": 7, "glasses": None}}]})}
    asyncio.run(identity.name_them(PlatformSession, ask))
    f = _face(number)
    assert set(faces.PARTS) <= set(f) and all(f[k] in kinds.values() for k, kinds in faces.PARTS.items())
    _gone(number)


def test_the_sign_stands_for_the_position_and_is_asked_for_again_with_another_one(client):
    from agentoodle.core import structure

    (number,), asked = _new("Signa"), []
    asyncio.run(identity.name_them(PlatformSession, _everybody_the_same(asked)))
    was = _face(number)
    with PlatformSession() as db:
        structure.arrange(db, [{"name": "Signs", "people": [{"name": "Signa", "position": "Painter"}]}], "person", lambda p: None)
        db.commit()
    asyncio.run(identity.name_them(PlatformSession, _everybody_the_same(asked)))
    asyncio.run(identity.name_them(PlatformSession, _everybody_the_same(asked)))
    assert len(asked) == 2 and [a["agent"] for a in asked[1]["agents"]] == ["Signa"] and _face(number) == was      # the face stays
    assert next(p for p in client.get("/api/v1/faces").json()["people"] if p["key"] == number)["sign"] == "🧮"
    assert faces.sign("calculator") == "" and faces.sign("<b>") == "" and faces.sign("🛡️") == "🛡️"
    _gone(number)


def test_the_picture_is_kept_once_and_only_for_a_face_somebody_has(client):
    (number,) = _new("Pictura")
    asyncio.run(identity.name_them(PlatformSession, _everybody_the_same([])))
    which = faces.number(_face(number))
    assert client.get(f"/api/v1/faces/{which}.webp").status_code == 404 and which in {d["number"] for d in client.get("/api/v1/faces").json()["to_draw"]}
    assert client.put(f"/api/v1/faces/{which}", json={"picture": "data:text/html;base64," + base64.b64encode(b"<script>").decode()}).status_code == 422
    assert client.put("/api/v1/faces/0123456789abcdef0123", json={"picture": WEBP}).status_code == 404
    assert client.put(f"/api/v1/faces/{which}", json={"picture": WEBP}).json()["ok"] and client.put(f"/api/v1/faces/{which}", json={"picture": WEBP}).json()["ok"]
    got = client.get(f"/api/v1/faces/{which}.webp")
    assert got.headers["content-type"] == "image/webp" and "immutable" in got.headers["cache-control"] and got.content.startswith(b"RIFF")
    assert which not in {d["number"] for d in client.get("/api/v1/faces").json()["to_draw"]}
    _gone(number)


def test_the_person_chooses_another_face(client):
    one, two = _new("Choosa", "Chosen")
    asyncio.run(identity.name_them(PlatformSession, _everybody_the_same([])))
    got, was = client.get("/api/v1/faces/people/Choosa").json(), _face(one)
    assert got["now"] == was and len(got["others"]) == 6 and not any(faces._alike(o, _face(two)) for o in got["others"])
    assert client.put("/api/v1/voice/people/Choosa", json={"face": got["others"][0]}).status_code == 200
    new = _face(one)
    assert faces.number(new) == faces.number(got["others"][0]) != faces.number(was)
    client.put("/api/v1/voice/people/Choosa", json={"face": {"glasses": "round", "hat": "none"}})            # in words, as by voice: only what is said changes
    now = _face(one)
    assert now["glasses"] == "round" and now["skin"] == new["skin"] and now["hair"] == new["hair"]
    assert client.put("/api/v1/voice/people/Choosa", json={"face": _face(two)}).status_code == 409           # no two the same
    client.put("/api/v1/voice/people/overseer", json={"face": {"hair": "curls"}})
    assert next(p for p in client.get("/api/v1/faces").json()["people"] if p["key"] == "overseer")["face"]
    assert client.get("/api/v1/faces/people/nobody at all").status_code == 404
    _gone(one, two)


def test_a_woman_has_no_beard_and_nobody_a_hat_with_a_headset():
    for n in range(300):
        f = faces.clean({"looks": "woman", "beard": "full", "hat": "cap", "headset": "yes"} if n % 2 else {}, chance=random.Random(n))
        assert not (f["looks"] and f["beard"] != "none") and not (f["hat"] != "none" and f["headset"])


def test_the_open_pages_hear_of_faces_and_rooms_and_nothing_of_it_is_kept():
    from agentoodle.live import Ear

    ear = Ear()
    for m in ({"k": "faces"}, {"k": "room", "j": "1"}, {"k": "board", "j": "", "s": ""}):
        ear.heard(m)
    assert ear.jobs == {}
    ear.heard({"k": "say", "j": "1", "w": "a", "t": "Hel"})
    ear.heard({"k": "say", "j": "1", "w": "a", "t": "lo"})
    assert ear.jobs["1"][0]["t"] == "Hello"
