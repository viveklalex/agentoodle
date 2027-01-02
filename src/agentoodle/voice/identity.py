"""Who somebody is to the person: a name, a voice, a tone, a picture. It stays over jobs and restarts, and changes nothing else of an agent: not its work, its tools or its memory.

Every agent has a voice and a tone of its own from the start, drawn by chance among those nobody has yet; from then on they stick. The Overseer's stand in a setting of their own, and its name is also
the word that wakes the microphone."""
from __future__ import annotations

import json
import random
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, PlatformSetting
from agentoodle.voice import faces as _faces, languages
from agentoodle.voice.models import VoiceProfile

VOICES = [*(f"af_{n}" for n in ("heart", "bella", "nicole", "aoede", "kore", "sarah", "nova", "sky", "alloy", "jessica", "river")),
          *(f"am_{n}" for n in ("michael", "fenrir", "puck", "echo", "eric", "liam", "onyx", "adam")),
          *(f"bf_{n}" for n in ("emma", "isabella", "alice", "lily")), *(f"bm_{n}" for n in ("george", "fable", "lewis", "daniel"))]
TONES = ["warm and calm", "brisk and to the point", "cheerful and light", "thoughtful, weighing things", "dry, with a little humour", "precise and factual", "encouraging", "relaxed and plain", "lively and curious",
         "quiet and careful", "confident and clear", "friendly and a bit formal", "gentle and patient", "energetic", "matter-of-fact", "kind and attentive"]
WHO, SETTINGS = "overseer_identity", "voice"
SET = {"on": False, "wake": False, "news": True, "widget_at_start": False, "keep_audio_days": 0, "keep_words_days": 0, "meeting": False, "quiet_until": "", "language": languages.USUAL}      # 0 days: no sound is kept; the words are kept for good
NAME = "Overseer"
WHAT_THEY_ARE = ("The agents are programs on {person}'s computer with a name, a trade and a place, made not long ago; they are no people and this is no story. What one of them lived through, did, saw, counted or was told is its record, and nothing besides: no record of a thing means it knows nothing of it. They have no colleagues but those named here, "
                 "no users, devices, tickets, stock, suppliers or chiefs they could tell of. Approval limits, policies, budgets, accounts, approved sellers, rules of the house: there are none unless one is written here, and what is usual elsewhere is told as usual elsewhere. {person}'s own things (what they own and use, who else is there, what was paid, what was agreed) they know only as far as it stands here word for word. {person} decides about real money and real work by what is said: one invented name, figure or event does harm, "
                 "and \"I do not know that\" helps. So they bring what their trade knows in general, said as that, reckon with what was told, and name what has to be found out: by asking {person}, or by a job that looks. While they talk nobody can look, run, measure or check anything: only a job can, and what it found stands among what you got. Whoever says they just looked has made it up.\n")


def _value(db: Session, key: str) -> dict[str, Any]:
    row = db.get(PlatformSetting, key)
    return dict(row.value or {}) if row else {}


def _put(db: Session, key: str, value: dict[str, Any]) -> None:
    row = db.get(PlatformSetting, key, with_for_update=True)
    if row is None:
        db.add(PlatformSetting(key=key, value=value))
    else:
        row.value = value
    db.flush()


def settings(db: Session, change: dict[str, Any] | None = None) -> dict[str, Any]:
    now = {**SET, **{k: v for k, v in _value(db, SETTINGS).items() if k in SET}}
    if change:
        now.update({k: type(SET[k])(v) for k, v in change.items() if k in SET and v is not None})
        _put(db, SETTINGS, now)
    return now


def quiet(db: Session) -> datetime | None:
    """Until when it speaks only when it is spoken to, and of what cannot wait."""
    until = settings(db)["quiet_until"]
    when = datetime.fromisoformat(until) if until else None
    return when if when and when > datetime.now(timezone.utc) else None


def _sounds_like(v: dict[str, Any]) -> tuple[str, int]:
    """What the ear tells apart: whose voice is the strongest in it, and how high."""
    mix = v.get("mix") or {}
    return (max(mix, key=mix.get) if mix else "", round(float(v.get("pitch") or 0)))


def another(taken: list[dict[str, Any]], chance: random.Random | None = None, sounds: str = "") -> dict[str, Any]:
    """A voice nobody has yet: first each of the single voices, then mixtures and other heights. There are many thousands."""
    chance, used = chance or random.Random(), {_sounds_like(v) for v in taken}
    strongest, all_ = {u[0] for u in used}, [v for v in VOICES if v[1] == {"woman": "f", "man": "m"}.get(sounds, v[1])]
    free = [v for v in all_ if v not in strongest]
    for _ in range(400):
        first = chance.choice(free or all_)
        same = [v for v in VOICES if v[1] == first[1] and v != first]
        mix = {first: 1.0} if free else {first: 0.65, chance.choice(same): 0.35}
        recipe = {"mix": mix, "speed": round(chance.uniform(0.94, 1.08), 2), "pitch": 0.0 if free else float(chance.choice((-2, -1, 1, 2))), "pause": 1.0, "accent": "british" if first[0] == "b" else "american"}
        if _sounds_like(recipe) not in used:
            break
    return recipe


def clean(recipe: Any) -> dict[str, Any]:
    """A recipe as the speaking part takes it; what makes no sense is left out."""
    r = recipe if isinstance(recipe, dict) else {}
    number = lambda k, low, high, usual: max(low, min(high, float(r[k]))) if isinstance(r.get(k), (int, float)) else usual  # noqa: E731
    mix = {str(n): round(float(w), 3) for n, w in (r.get("mix") or {}).items() if n in VOICES and isinstance(w, (int, float)) and w > 0}
    return {"mix": mix or {VOICES[0]: 1.0}, "speed": number("speed", 0.6, 1.6, 1.0), "pitch": number("pitch", -6, 6, 0.0), "pause": number("pause", 0.3, 3, 1.0), "accent": "british" if r.get("accent") == "british" else "american"}


def _given(mine: dict[str, Any], taken: list[dict[str, Any]], tones: list[str], hues: list[int] = []) -> dict[str, Any]:  # noqa: B006 - only read
    free = [t for t in TONES if t not in tones] or TONES
    apart = lambda h: min(min(abs(h - o), 360 - abs(h - o)) for o in (265, 160, *hues))  # noqa: E731 - 265 is the Overseer, 160 the person
    return {**mine, "voice": mine.get("voice") or another(taken, sounds=str(mine.get("sounds") or "")), "tone": mine.get("tone") or random.choice(free), "hue": mine.get("hue") if mine.get("hue") is not None else max(random.sample(range(0, 360, 15), 24), key=apart)}


def overseer(db: Session) -> dict[str, Any]:
    mine = _value(db, WHO)
    if not mine.get("voice"):
        mine = {**mine, "voice": {"mix": {"af_heart": 1.0}, "speed": 1.0, "pitch": 0.0, "pause": 1.0, "accent": "american"}, "tone": mine.get("tone") or "warm, clear and brief", "hue": 265}
        _put(db, WHO, mine)
    return {"name": NAME, "also": [], "say": "", "personality": "", **mine, "key": "overseer"}


def ensure(db: Session, also: list[Agent] | None = None) -> int:
    """Everybody who has no voice or tone yet gets them. `also`: these too, though their work is over."""
    some = list(db.scalars(select(Agent).where(Agent.is_system.is_(False), Agent.status != "retired").order_by(Agent.created_at)))
    some += [a for a in also or [] if a not in some]
    have = [i for a in some if (i := (a.metadata_json or {}).get("identity"))]
    taken, tones, new = [overseer(db)["voice"], *(i["voice"] for i in have if i.get("voice"))], [i["tone"] for i in have if i.get("tone")], 0
    for a in some:
        mine = (a.metadata_json or {}).get("identity") or {}
        if mine.get("voice") and mine.get("tone") and mine.get("hue") is not None:
            continue
        mine = _given(mine, taken, tones, [i["hue"] for i in have if i.get("hue") is not None])
        have.append(mine)
        a.metadata_json = {**(a.metadata_json or {}), "identity": mine}
        taken.append(mine["voice"])
        tones.append(mine["tone"])
        new += 1
    db.flush()
    return new


def of(db: Session, agent: Agent | None) -> dict[str, Any]:
    if agent is None or agent.is_system:
        return overseer(db)
    if not ((agent.metadata_json or {}).get("identity") or {}).get("voice"):
        ensure(db)
    return {"also": [], "say": "", "personality": "", **((agent.metadata_json or {}).get("identity") or {}), "key": str(agent.id), "name": agent.name, "role": agent.role, "description": agent.description,
            "leads": bool((agent.metadata_json or {}).get("leads"))}


def sound(db: Session, identity: dict[str, Any]) -> dict[str, Any]:
    """The recipe to speak with. One taken from the registry follows what is changed there."""
    v = identity.get("voice") or {}
    if (number := v.get("profile")) and (kept := db.get(VoiceProfile, UUID(str(number)))):
        return clean(kept.recipe)
    return clean(v)


def find(db: Session, who: str) -> Agent | None:
    """None: the Overseer. KeyError: nobody is called that."""
    if str(who).strip().lower() in ("overseer", "", overseer(db)["name"].lower()):
        return None
    some = list(db.scalars(select(Agent).where(Agent.status != "retired")))
    got = next((a for a in some if str(a.id) == str(who) or a.name.lower() == str(who).strip().lower()), None)
    if got is None:
        from agentoodle.core import agents

        if (got := agents.find(db, who)) is None:
            raise KeyError(agents.nobody(db, who))
    return None if got.is_system else got


CHANGEABLE = ("voice", "tone", "personality", "say", "also", "hue", "face")


def change(db: Session, who: str, what: dict[str, Any]) -> dict[str, Any]:
    """Name, voice, tone, personality, how the name is said. Nothing else of the agent is touched."""
    agent = find(db, who)
    now = of(db, agent)
    new = {k: what[k] for k in CHANGEABLE if what.get(k) is not None}
    if "voice" in new and not (new["voice"] or {}).get("profile"):
        new["voice"] = clean({**sound(db, now), **new["voice"]})
    if "face" in new:
        from agentoodle.voice import faces

        new["face"] = faces.clean(new["face"], now.get("face"))
        if any(faces.number({**o, "seed": 0}) == faces.number({**new["face"], "seed": 0}) for o in faces.others(db, now["key"])):
            raise ValueError("Somebody else looks exactly like that already. Change one thing more.")
    name = " ".join(str(what.get("name") or "").split())[:60]
    if name and name.lower() != now["name"].lower():
        if any(a.name.lower() == name.lower() for a in db.scalars(select(Agent).where(Agent.status != "retired"))) or agent is not None and name.lower() == overseer(db)["name"].lower():
            raise ValueError(f"Somebody is called {name} already.")
        new.setdefault("also", [])                              # heard under the old name: that is over
        new.setdefault("say", "")
    if agent is None:
        _put(db, WHO, {**{k: v for k, v in now.items() if k != "key"}, **new, **({"name": name} if name else {})})
    else:
        agent.metadata_json = {**(agent.metadata_json or {}), **({"named_by": what.get("by") or "person"} if name else {}), **({"called_before": [*((agent.metadata_json or {}).get("called_before") or []), agent.name]} if name and name.lower() != agent.name.lower() else {}), "identity": {**((agent.metadata_json or {}).get("identity") or {}), **new}}
        if name and name.lower() != agent.name.lower():
            from agentoodle.core import agents

            agents._free(db, name)                          # one that was taken out does not hold it
        agent.name = name or agent.name
    db.flush()
    return of(db, agent)


NAMES = ("Each of `agents` works for one person and is to be called as a person is called; what it does is its position. Go through all of them, one by one, `agent` as it stands. \"is_called\": what its name is now: \"person\", a name people give their children (Mira, Omar), or \"work\", a position, a task, a tool, a "
         "description or an abbreviation (IT Manager, Budget Analyst, Hiring Worker). \"name\": for \"person\" the same as it is; for \"work\" a new one, one first name that is easy to say and to hear, from any part of the world, that goes with its voice (woman or man) and sounds unlike each of `taken` and the others you give. \"position\": what it does, in one to four words, as it stands in `position`; where that is a sentence or says nothing (specialist), a short one from its name and `does`. Who has `keeps_its_name` keeps it: \"person\", and the same name. " + _faces.SIGNED + _faces.ASKED)
_NAMES = {"type": "object", "required": ["names"], "properties": {"names": {"type": "array", "items": {"type": "object", "required": ["agent", "is_called", "name", "position", "sign", "face"], "properties": {"agent": {"type": "string"}, "is_called": {"type": "string", "enum": ["person", "work"]}, "name": {"type": "string"}, "position": {"type": "string"}, "sign": {"type": "string"}, "face": _faces.FACE}}}}}


def everybody(db: Session) -> list[Agent]:
    """All who are there now: the kept ones, and those of a running job or chat."""
    from agentoodle.core import agents

    return [*agents.kept(db), *(a for a in db.scalars(select(Agent).where(Agent.status == "active", Agent.is_system.is_(False), Agent.lifecycle_type.in_((agents.LIVES["chat"], agents.LIVES["job"]))).order_by(Agent.created_at)) if (a.metadata_json or {}).get(agents.ONLY_FOR))]


async def name_them(session: Any, ask: Any) -> list[str]:
    """"Security" is a position and no name (owner, 2027-01-02): everybody gets a name of its own and a face that goes with it, once, unless the person gave one, whoever made it and for however long. Everything it has belongs to its number, so nothing else changes."""
    from agentoodle.core import agents, structure

    mine_of = lambda a: (a.metadata_json or {}).get("identity") or {}  # noqa: E731
    bare_of = lambda a: not mine_of(a).get("face") or mine_of(a).get("signed_as") != its.get(a.id, "")  # noqa: E731 - the sign stands for the position: with another one it is asked for again
    with session() as db:
        its = agents.positions(db)
        new = [a for a in everybody(db) if not (a.metadata_json or {}).get("named_by") or bare_of(a)]
        me = overseer(db)
        asked = {"agents": [{"agent": a.name, "position": its.get(a.id, ""), "does": a.description or "", "voice": "woman" if _sounds_like(sound(db, of(db, a)))[0][1:2] == "f" else "man", **({"keeps_its_name": True} if (a.metadata_json or {}).get("named_by") else {})} for a in new]
                 + ([{"agent": me["name"], "position": "Overseer", "does": "leads all the others and talks with the person", "voice": "woman" if _sounds_like(sound(db, me))[0][1:2] == "f" else "man", "keeps_its_name": True}] if not me.get("face") else []), "taken": [me["name"], *(a.name for a in everybody(db) if a not in new or (a.metadata_json or {}).get("named_by"))]}
        db.commit()
    if not asked["agents"]:
        return []
    said = json.loads((await ask("decision", [{"role": "system", "content": NAMES}, {"role": "user", "content": json.dumps(asked, ensure_ascii=False)}], _NAMES)).get("content") or "{}")
    said, out = {structure.bare(n.get("agent")): n for n in said.get("names") or []}, []
    faced = 0
    with session() as db:
        if not (me := overseer(db)).get("face"):
            _put(db, WHO, {**_value(db, WHO), "face": _faces.unlike(_faces.clean((said.get(structure.bare(me["name"])) or {}).get("face")), _faces.others(db, "overseer"))})
            faced += 1
        for a in everybody(db):
            named = (a.metadata_json or {}).get("named_by")
            if a.id not in {n.id for n in new} or structure.bare(a.name) not in said and not named:
                continue
            n, was = said.get(structure.bare(a.name)) or {}, a.name
            if named:
                pass
            elif n.get("is_called") != "person":
                if structure.bare(name := str(n.get("name") or "")) in ("", structure.bare(was), structure.bare(its.get(a.id))):
                    continue                                # asked again next time
                try:
                    change(db, str(a.id), {"name": name, "by": "platform"})
                except ValueError:                          # taken meanwhile: another one next time
                    continue
                if a.id not in structure.positions(db) and (does := " ".join(str(n.get("position") or "").split())[:80]):
                    a.description, a.role = a.description or a.role, does
                out.append(f"{was}: {name}")
            else:
                a.metadata_json = {**(a.metadata_json or {}), "named_by": "itself"}
            if bare_of(a):                                  # together with the name, so that it fits it
                mine, have = of(db, a)["voice"], a.metadata_json["identity"]
                a.metadata_json = {**a.metadata_json, "identity": {**have, "sign": _faces.sign(n.get("sign")) or have.get("sign") or "", "signed_as": its.get(a.id, ""), "face": have.get("face") or _faces.unlike(_faces.clean(n.get("face") or {"looks": "woman" if _sounds_like(clean(mine))[0][1:2] == "f" else "man"}), _faces.others(db, str(a.id)))}}
                faced += 1
        db.commit()
    if faced or out:
        _faces.tell()
    return out


def words(identity: dict[str, Any]) -> str:
    """For whoever speaks in this name."""
    return " ".join(p for p in (f"Your tone with the person: {identity['tone']}." if identity.get("tone") else "", str(identity.get("personality") or "")) if p)


DESCRIBED = ("You choose a voice for a speaking assistant from what the person says it should be like. What can be set: \"mix\": one to three of these voices with their weights (they add up to 1); af_ and am_ are "
             "American women and men, bf_ and bm_ British: {voices}. Known of them: af_heart warm and natural, af_bella lively, af_nicole whispering and soft, af_sky young and light, am_onyx very deep, am_fenrir "
             "strong, am_puck playful, am_michael calm, bf_emma clear and composed, bm_george older and dignified, bm_fable story-telling. \"speed\" 0.6 to 1.6, 1 is usual. \"pitch\" in semitones, -6 to 6, 0 is usual, more "
             "than 3 sounds made up. \"pause\" 0.3 to 3: how long it rests between sentences. \"accent\" american or british. What the person asks that none of this can do (a feeling, the voice of somebody they know, another "
             "language) stands in \"cannot\", in one short sentence for them, else \"\". Change only what they ask for when there is a voice now.")
_RECIPE = {"type": "object", "required": ["mix", "speed", "pitch", "pause", "accent", "cannot"], "properties": {
    "mix": {"type": "object", "additionalProperties": {"type": "number"}}, "speed": {"type": "number"}, "pitch": {"type": "number"}, "pause": {"type": "number"}, "accent": {"type": "string"}, "cannot": {"type": "string"}}}


async def described(words: str, now: dict[str, Any] | None, ask: Any) -> tuple[dict[str, Any], str]:
    """(the recipe, what of it is not possible here)"""
    import json

    said = await ask("decision", [{"role": "system", "content": DESCRIBED.format(voices=", ".join(VOICES))}, {"role": "user", "content": json.dumps({"asked": words, **({"voice_now": now} if now else {})}, ensure_ascii=False)}], _RECIPE)
    got = json.loads(said.get("content") or "{}")
    return clean(got), str(got.get("cannot") or "").strip()
