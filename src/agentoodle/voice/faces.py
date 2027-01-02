"""The face of everybody: an invented person, put together from parts. What is kept for an agent is the choice of its parts, with its name and voice (voice/identity.py); static/faces.js makes the picture of them.

The picture is drawn once, by whichever page sees first that there is none, and kept under a number that comes from the parts: another face is another number, so no page shows an old one."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import random
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Agent
from agentoodle.voice.models import AgentFace

PARTS: dict[str, dict[str, Any]] = {
    "looks": {"woman": True, "man": False},
    "skin": {"very light": "#ffe0cb", "light": "#f8cdaf", "light tan": "#eeb78f", "tan": "#dd9f74", "light brown": "#c48455", "brown": "#a1663d", "dark brown": "#7c4a2b", "very dark brown": "#5d3620"},
    "colour": {"black": "#17130f", "dark brown": "#2c1c13", "brown": "#4b2c1a", "chestnut": "#75431f", "copper": "#a5602a", "dark blond": "#c8883e", "blond": "#e2b865", "red": "#8c2f1c", "grey": "#8f8f96", "white": "#dcdce0"},
    "hair": {n: n for n in ("short", "side", "quiff", "curls", "afro", "crop", "bald", "long", "waves", "bob", "bun", "tail", "ringlets")},
    "eyes": {"brown": "#4a2c17", "dark brown": "#2b1a10", "hazel": "#6b4a22", "green": "#3f6b46", "blue": "#3f72a8", "grey": "#6c7f8d"},
    "beard": {n: n for n in ("none", "stubble", "short", "full", "moustache", "goatee")},
    "glasses": {n: n for n in ("none", "round", "square")},
    "hat": {n: n for n in ("none", "cap", "beanie")},
    "headset": {"no": False, "yes": True},
    "top": {"blue": "#5b6cf0", "coral": "#e0685f", "teal": "#2f9c8a", "amber": "#f0a63c", "violet": "#8a58d6", "navy": "#3a4460", "pink": "#e48bb0", "green": "#7fb069", "white": "#f2f2f5"},
    "cap": {"blue": "#2f6fd0", "red": "#c8453b", "green": "#3f8f5f", "navy": "#2b3553", "grey": "#6f7482", "amber": "#dd9a35"},
    "mouth": {n: n for n in ("smile", "open", "soft")},
    "ground": {"violet": "#dcd3ff", "rose": "#ffd9d2", "blue": "#cfe6ff", "mint": "#d3f1e3", "sand": "#ffe9c6", "pink": "#ffd6ea", "grey": "#dfe6ee", "lime": "#e6f0c2"},
    "wide": {"narrow": 0, "usual": 1, "broad": 2},
    "nose": {"small": 0, "usual": 1, "big": 2},
}
WOMAN = ("long", "waves", "bob", "bun", "tail", "ringlets", "afro", "short", "curls")
MAN = ("short", "side", "quiff", "curls", "afro", "crop", "bald")
SEEN = ("skin", "colour", "hair", "beard", "glasses", "hat", "headset", "looks", "top", "ground")      # what one tells two small pictures apart by
CHOSEN = ("looks", "skin", "hair", "colour", "eyes", "beard", "glasses", "hat", "headset", "top", "mouth")        # what the model chooses; the rest falls by chance
MOST = 400_000
ASKED = ("\"face\": how the invented person of that name looks, in a friendly cartoon: nobody who lives or lived. It fits the name and the voice; people of one name look in many ways, so make those you give, and the whole group, as different from each other as people are: age, skin, hair, "
         "glasses. \"beard\" none for a woman. \"hat\" and \"headset\" seldom, and never both.")
SIGNED = "\"sign\": one emoji, a thing that stands for its position (a calculator, a shield), no face and no person. "
FACE = {"type": "object", "required": list(CHOSEN), "properties": {k: {"type": "string", "enum": list(PARTS[k])} for k in CHOSEN}}


def clean(said: Any, now: dict[str, Any] | None = None, chance: random.Random | None = None) -> dict[str, Any]:
    """All parts, as the drawing takes them. `said` in words or in the values themselves; what is not said stays as it is `now`, else it falls by chance."""
    said, chance, out = said if isinstance(said, dict) else {}, chance or random.Random(), dict(now or {})
    for k, kinds in PARTS.items():
        v = said.get(k)
        got = kinds.get(v.strip().lower()) if isinstance(v, str) else None
        if got is None:
            got = next((x for x in kinds.values() if type(x) is type(v) and x == v), None)
        if got is not None:
            out[k] = got
    for k, kinds in PARTS.items():
        if k not in out:
            usual = {"beard": "none", "glasses": "none", "hat": "none", "headset": False}
            out[k] = usual[k] if k in usual else chance.choice((WOMAN if out.get("looks") else MAN) if k == "hair" else list(kinds.values()))
    if out["looks"]:
        out["beard"] = "none"
    if out["hat"] != "none":
        out["headset"] = False
    out["seed"] = said.get("seed") if type(said.get("seed")) is int else out.get("seed") or chance.randrange(1, 9999)
    return out


def number(face: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps({k: face.get(k) for k in (*PARTS, "seed")}, sort_keys=True).encode()).hexdigest()[:20]


def _alike(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """In small one would take them for the same: at most two things differ."""
    return sum(a.get(k) != b.get(k) for k in SEEN) < 3


def unlike(face: dict[str, Any], others: list[dict[str, Any]], chance: random.Random | None = None) -> dict[str, Any]:
    """The same person where that is possible, in other clothes, before another ground, with other hair: until nobody else looks like that."""
    chance, first = chance or random.Random(), dict(face)
    for n in range(600):
        if not any(_alike(face, o) for o in others):
            break
        face = dict(first)
        for k in chance.sample(("ground", "top", "glasses", "colour", "hair"), min(5, 2 + n // 40)):
            face[k] = chance.choice(WOMAN if face["looks"] else MAN) if k == "hair" else chance.choice(list(PARTS[k].values()))
        face["seed"] = chance.randrange(1, 9999)
    return face


def sign(said: Any) -> str:
    """One emoji, else none."""
    said = str(said or "").strip()
    return said if 0 < len(said) <= 8 and not any(c.isascii() or c.isalpha() for c in said) else ""


def others(db: Session, but: str = "") -> list[dict[str, Any]]:
    """The faces of all who are there, the Overseer's too."""
    from agentoodle.voice import identity

    some = {str(a.id): (a.metadata_json or {}).get("identity") or {} for a in db.scalars(select(Agent).where(Agent.status != "retired", Agent.is_system.is_(False)))} | {"overseer": identity.overseer(db)}
    return [i["face"] for k, i in some.items() if i.get("face") and k != but]


def ideas(db: Session, now: dict[str, Any], but: str, how_many: int = 6) -> list[dict[str, Any]]:
    """Other faces to choose from: the same kind of person, the rest by chance, none like one that is there."""
    chance, out, there = random.Random(), [], others(db)
    for _ in range(how_many):
        woman = now.get("looks", chance.random() < .5)
        said = {"looks": woman, "skin": now.get("skin"), "hair": chance.choice(WOMAN if woman else MAN), "glasses": chance.choice(("none", "none", "round", "square")),
                "beard": "none" if woman else chance.choice(tuple(PARTS["beard"])), "hat": chance.choice(("none",) * 6 + ("cap", "beanie")), "headset": chance.random() < .12}
        out.append(unlike(clean(said, chance=chance), [*there, *out], chance))
    return out


def everybody(db: Session) -> dict[str, Any]:
    """Who has which face, for every page; and which pictures still have to be drawn."""
    from agentoodle.core import agents
    from agentoodle.voice import identity

    me, people, parts = identity.overseer(db), [], {}
    some = list(db.scalars(select(Agent).order_by(Agent.created_at)))
    for a in some:
        mine = (a.metadata_json or {}).get("identity") or {}
        if a.is_system or not mine.get("face") and a.status == "retired":
            continue
        people.append({"key": str(a.id), "name": a.name, "hue": mine.get("hue"), "sign": mine.get("sign") or "", "here": a.status != "retired", "face": number(mine["face"]) if mine.get("face") else None, "before": (a.metadata_json or {}).get("called_before") or []})
        if mine.get("face"):
            parts[number(mine["face"])] = mine["face"]
    main = next((a for a in some if a.is_system and a.status != "retired"), None)
    people.append({"key": "overseer", "also": [str(main.id), main.name] if main else [], "name": me["name"], "hue": me.get("hue"), "sign": "👑", "here": True, "face": number(me["face"]) if me.get("face") else None, "before": []})
    if me.get("face"):
        parts[number(me["face"])] = me["face"]
    drawn = set(db.scalars(select(AgentFace.number)))
    for p in people:
        p["drawn"] = p["face"] in drawn
    return {"people": people, "to_draw": [{"number": n, "parts": p} for n, p in parts.items() if n not in drawn]}


def keep(db: Session, which: str, picture: str) -> bool:
    """A page has drawn it. Only for a face somebody has, only a small picture, and only once: what is there stays."""
    if db.get(AgentFace, which) is not None:
        return True
    if which not in {d["number"] for d in everybody(db)["to_draw"]}:
        raise KeyError("Nobody has this face.")
    kind, _, data = picture.partition(";base64,")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raw = b""
    kind = "image/webp" if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP" else "image/png" if raw[:8] == b"\x89PNG\r\n\x1a\n" else ""
    if not kind or len(raw) > MOST:
        raise ValueError("This is no small picture.")
    db.add(AgentFace(number=which, kind=kind, picture=raw))
    db.flush()
    return True


def tell() -> None:
    """The open pages look again who looks how."""
    import logging

    from agentoodle import live

    try:
        live.tell({"k": "faces"})
    except Exception:  # noqa: BLE001 - a page looks by itself when it meets somebody it does not know
        logging.getLogger(__name__).debug("the pages were not told of new faces")
