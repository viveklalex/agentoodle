"""Universal Context Intelligence (UCI): what the Overseer knows about the owner AND the world around them.

The coverage model (groups → areas → optional sub-areas, environmental levels L0–L9, intelligence dimensions) is a
VIEW, not storage: memories stay in the domains the engine discovered on its own. Every remembered fact is mapped to
the area(s) it is about and the level it sits at (the owner, their home and family, … the planet). The local model
judges that, in batches, cached per fact; embeddings are the fallback, and are the only thing used for held facts
(sensitive, not authorized: never sent to the model, only counted).

From that it reports: coverage per area (rich / growing / thin / empty) and what to ask about the gaps; coverage per
environmental level; cross-area connections (facts and relations that join two areas); how strong each kind of
intelligence is (descriptive, historical, relational, causal, predictive, temporal, spatial, adaptive) from what the
engine has actually recorded; the World / Personal-context / Intelligence split; and proposals for NEW areas when
facts fit none of the existing ones (the model is a starting taxonomy, not a closed list).

The model lives in OVERSEER_DATA_DIR/coverage_model.json: the owner can rename, add, nest, disable or remove anything.
Coverage is not collection: nothing here gathers data. It only shows what the Overseer has been allowed to remember."""
from __future__ import annotations

import uuid
import hashlib
import json
import os
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.overseer.vault.memory_storage import cosine, embed
from agentoodle.overseer.vault.store import (DOMAIN_CATEGORY, DomainEvent, DomainLink, MemoryDomain, MemoryEntity,
                                             MemoryMention, MemoryRelation, OwnerMemory, WorldFact, decrypt, state_get, state_put)


def _a(name: str, about: str, ask: str = "") -> dict[str, str]:
    return {"name": name, "about": about, "ask": ask}


DEFAULT_MODEL: dict[str, Any] = {
    "name": "Universal Context Intelligence",
    "version": 1,
    "note": "A starting taxonomy, not a closed list. Rename, nest (give an area its own 'areas'), disable or add anything.",
    "groups": [
        {"name": "Individual & Human Existence", "enabled": True, "areas": [
            _a("Identity & Personal Profile", "Background, identity, history, characteristics.",
               "What should I know about your background and who you are?"),
            _a("Health & Biology", "Physical health, mental health, genetics, fitness, nutrition, sleep.",
               "How are you sleeping and feeling lately? Anything about your health I should keep in mind?"),
            _a("Psychology & Cognition", "Thinking, learning, memory, intelligence, emotions, attention, problem-solving.",
               "When do you think most clearly, and how do you like to work through hard problems?"),
            _a("Personality & Behaviour", "Habits, reactions, behavioural patterns, temperament, communication style.",
               "How do you prefer people to communicate with you, and what tends to frustrate you?"),
            _a("Values & Beliefs", "Principles, ethics, philosophies, opinions, boundaries.",
               "What principles or boundaries should I always respect when acting for you?"),
            _a("Goals & Motivation", "Ambitions, desires, intentions, priorities, short and long-term goals.",
               "What are your top goals for this month, and for the next few years?"),
            _a("Capabilities & Skills", "Knowledge, expertise, abilities, limitations, knowledge gaps.",
               "What are you best at, and what would you like to get better at?"),
        ]},
        {"name": "Personal Life & Immediate Environment", "enabled": True, "areas": [
            _a("Family & Relationships", "Family, friends, partners, colleagues, important people, social connections.",
               "Who are the important people in your work and life that I should know about?"),
            _a("Household & Living", "Home, living conditions, household responsibilities, utilities.",
               "Is there anything about your home or household I should help keep track of?"),
            _a("Lifestyle & Daily Activities", "Daily routines, hobbies, entertainment, recreation, lifestyle choices.",
               "What does a normal day look like for you?"),
            _a("Financial Ecosystem", "Income, expenses, assets, liabilities, investments, budgeting, risk preferences.",
               "Are there financial goals or obligations you'd like me to keep track of?"),
            _a("Career & Professional Life", "Employment, business, projects, colleagues, performance, professional growth.",
               "What are you working on right now, and where do you want your career to go?"),
            _a("Education & Development", "Learning, courses, institutions, qualifications, research, learning preferences.",
               "What are you learning at the moment, and how do you learn best?"),
            _a("Social & Cultural Life", "Customs, communities, traditions, cultural activities, identity.",
               "Which communities, traditions or cultural activities matter to you?"),
            _a("Legal & Administrative Life", "Contracts, obligations, documents, deadlines, rights, compliance.",
               "Are there contracts, renewals or official deadlines I should watch for you?"),
        ]},
        {"name": "Physical & Geographical Environment", "enabled": True, "areas": [
            _a("Geography & Location", "Countries, cities, regions, neighbourhoods, places that matter.",
               "Which city and places matter most in your life and work?"),
            _a("Built Environment & Infrastructure", "Buildings, roads, transport networks, electricity, water, internet access.",
               "Does any infrastructure (power, internet, roads) regularly affect your day?"),
            _a("Natural Environment", "Climate, weather, ecosystems, biodiversity, natural resources, pollution.",
               "Does weather or air quality affect your plans or health?"),
            _a("Mobility & Transportation", "Travel, commuting, logistics, accessibility.",
               "How do you usually get around, and do you have trips coming up?"),
            _a("Safety & Security", "Physical safety, emergencies, environmental risks, cybersecurity, risk awareness.",
               "Who should be contacted in an emergency, and are there risks you want me to watch for?"),
        ]},
        {"name": "Society & Institutional Ecosystem", "enabled": True, "areas": [
            _a("Community & Society", "Communities, social structures, demographics, social movements.",
               "Are there community or social issues you follow or care about?"),
            _a("Government & Politics", "Governance, political systems, public administration, policies, regulation.",
               "Are there policies or regulations that affect your work or life?"),
            _a("Economy & Markets", "Economic conditions, industries, employment, trade, markets, prices.",
               "Which industries or markets affect your work or plans?"),
            _a("Organizations & Institutions", "Companies, clients, employers, hospitals, universities, NGOs, institutions.",
               "Which companies and institutions do you deal with most?"),
            _a("Science, Technology & Information", "Scientific discoveries, AI, software, media, internet, digital ecosystems.",
               "Which technologies or sources of information do you follow most closely?"),
        ]},
    ],
    "levels": [
        {"code": "L0", "name": "Individual", "about": "the owner as a person"},
        {"code": "L1", "name": "Immediate", "about": "home, family, own workplace"},
        {"code": "L2", "name": "Social", "about": "friends, colleagues, community they belong to"},
        {"code": "L3", "name": "Organizational", "about": "companies, clients, institutions"},
        {"code": "L4", "name": "Local", "about": "city, neighbourhood"},
        {"code": "L5", "name": "Regional", "about": "state, province, region"},
        {"code": "L6", "name": "National", "about": "country, national economy and policy"},
        {"code": "L7", "name": "International", "about": "relationships between countries"},
        {"code": "L8", "name": "Global", "about": "global economy, technology, geopolitics"},
        {"code": "L9", "name": "Planetary", "about": "climate, oceans, biodiversity, Earth systems"},
    ],
    "intelligence": ["descriptive", "historical", "relational", "causal", "predictive", "temporal", "spatial", "adaptive"],
}

INTELLIGENCE_ABOUT = {
    "descriptive": "what exists: facts it holds",
    "historical": "what happened: superseded facts and structural history",
    "relational": "how things connect: relations between entities and links between domains",
    "causal": "why things happen: relations that say one thing causes or affects another",
    "predictive": "what might happen: plans, expectations and time-limited facts",
    "temporal": "change over time: how long it has been learning, facts that changed or expire",
    "spatial": "geography: places it knows and facts at local-to-planetary levels",
    "adaptive": "updating when the world changes: replaced facts, merges, splits, reclassifications",
}


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


MATCH = _f("OVERSEER_COVERAGE_MATCH", 0.38)      # embedding fallback: a fact counts for an area at or above this
ALSO = _f("OVERSEER_COVERAGE_ALSO", 0.03)        # ... and for other areas this close to its best one
RICH = int(_f("OVERSEER_COVERAGE_RICH", 10))
THIN = int(_f("OVERSEER_COVERAGE_THIN", 3))      # fewer facts than this = thin
CAUSAL = re.compile(r"\b(caus|affect|lead|impact|influenc|result|because|due to|driv|trigger|prevent|depend|enabl|block|reduc|increas)", re.I)
PLACE = re.compile(r"\b(place|city|country|location|region|address|area|site|office|town|state|neighbo|venue|building)", re.I)


# ----------------------------------------------------------------------------- the model (editable)
def _data() -> Path:
    from agentoodle.overseer.settings import data_dir
    return data_dir()


def model() -> dict[str, Any]:
    path = _data() / "coverage_model.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("groups"):
                return data
        except (OSError, ValueError):
            pass
    try:   # first use: write the default so the owner can edit it (the Brain's folder is read-only: skip there)
        path.write_text(json.dumps(DEFAULT_MODEL, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return DEFAULT_MODEL


def save_model(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict) or not isinstance(data.get("groups"), list):
        raise ValueError("The coverage model needs a list of groups.")
    for g in data["groups"]:
        if not isinstance(g, dict) or not str(g.get("name") or "").strip():
            raise ValueError("Every group needs a name.")
    if not _leaves(data):
        raise ValueError("At least one enabled area is needed.")
    data.setdefault("levels", DEFAULT_MODEL["levels"])
    data.setdefault("intelligence", DEFAULT_MODEL["intelligence"])
    (_data() / "coverage_model.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return data


def add_area(group: str, name: str, about: str, ask: str = "") -> dict[str, Any]:
    """Accept a proposed area (or add one by hand) into a group, creating the group if needed."""
    if not name.strip():
        raise ValueError("An area needs a name.")
    data = model()
    g = next((x for x in data["groups"] if x.get("name", "").lower() == group.strip().lower()), None)
    if g is None:
        g = {"name": group.strip() or "Discovered", "enabled": True, "areas": []}
        data["groups"].append(g)
    if any(a.get("name", "").lower() == name.strip().lower() for a in _leaves(data)):
        raise ValueError(f"An area called {name} already exists.")
    g.setdefault("areas", []).append(_a(name.strip()[:80], about.strip()[:400], ask.strip()[:300]))
    return save_model(data)


def _leaves(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Enabled leaf areas, each with its group and path (areas may nest their own 'areas')."""
    out: list[dict[str, Any]] = []

    def walk(items: list, group: str, path: list[str]) -> None:
        for a in items or []:
            if not isinstance(a, dict) or not a.get("name") or a.get("enabled") is False:
                continue
            if a.get("areas"):
                walk(a["areas"], group, path + [a["name"]])
            else:
                out.append({**a, "group": group, "path": " › ".join(path + [a["name"]])})
    for g in data.get("groups") or []:
        if isinstance(g, dict) and g.get("enabled", True) is not False:
            walk(g.get("areas") or [], g.get("name", ""), [])
    return out


# ----------------------------------------------------------------------------- labelling (cached)
LABEL = """You map facts an owner's personal assistant remembers onto areas of the owner's world, and the environmental
level each fact sits at. A fact may fit 1-3 areas: pick what it is really ABOUT, not words it happens to contain.
If a fact fits none of the areas, give it an empty list. Levels: {levels}.
Reply with JSON only, using each area's exact "name" (not its description):
{{"labels": [{{"id": <fact id>, "areas": ["area name", ...], "level": "L0".."L9"}}]}}"""

PROPOSE = """These facts an owner's assistant remembers fit none of the existing areas of the owner's world model.
Propose at most 3 NEW areas that would hold them (a short name, one-line description, which existing group fits best or
a new group name, and one question the assistant could ask the owner to learn more). Do not repeat existing areas.
Reply with JSON only: {"proposals": [{"name": "", "about": "", "group": "", "ask": "", "fact_ids": [ids]}]}"""


def _load_cache(db: Session, key: str) -> dict[str, Any]:
    """memory id -> areas and level, plus proposals; kept encrypted in the vault (VaultState)."""
    data = state_get(db, "coverage_labels")
    if isinstance(data, dict) and data.get("key") == key:
        return data
    return {"key": key, "labels": {}, "proposals": {}}


_VEC_CACHE: dict[str, list[float] | None] = {}


def _area_vec(area: dict[str, Any]) -> list[float] | None:
    text = f"{area['name']}: {area.get('about', '')}"
    key = hashlib.sha256(text.encode()).hexdigest()
    if _VEC_CACHE.get(key) is None:
        _VEC_CACHE[key] = embed(text)
    return _VEC_CACHE[key]


def _by_embedding(m: OwnerMemory, areas: list[dict], vecs: list) -> list[str]:
    if not m.embedding:
        return []
    scores = [cosine(m.embedding, v) if v else -1.0 for v in vecs]
    best = max(scores, default=-1.0)
    return [areas[i]["name"] for i, sc in enumerate(scores) if sc >= MATCH and sc >= best - ALSO]


def _match(text: Any, names: list[str]) -> str | None:
    """The model may echo 'Name: description' or change case; map it back to an area name."""
    t = str(text or "").split(":")[0].strip().lower()
    return next((n for n in names if n.lower() == t), None) or next((n for n in names if t and (t in n.lower() or n.lower() in t)), None)


def _level(n: int) -> str:
    return "empty" if n == 0 else "thin" if n < THIN else "rich" if n >= RICH else "growing"


def _strength(n: int) -> str:
    return "missing" if n == 0 else "emerging" if n < 5 else "active"


# ----------------------------------------------------------------------------- the report
async def coverage(db: Session) -> dict[str, Any]:
    from agentoodle.overseer.vault.memory_engine import _llm
    data = model()
    areas = _leaves(data)
    names = [a["name"] for a in areas]
    levels = data.get("levels") or DEFAULT_MODEL["levels"]
    codes = [lv["code"] for lv in levels]
    key = hashlib.sha256(json.dumps([names, codes], sort_keys=True).encode()).hexdigest()[:16]
    cache = _load_cache(db, key)
    labels: dict[str, dict] = cache["labels"]
    vecs = [_area_vec(a) for a in areas]

    domains = {d.id: d for d in db.scalars(select(MemoryDomain))}
    mems = list(db.scalars(select(OwnerMemory).where(OwnerMemory.category == DOMAIN_CATEGORY,
                                                     OwnerMemory.status.in_(["active", "needs_confirmation", "held"]))))
    live_ids = {str(m.id) for m in mems}

    # 1. label what is new (usable facts only; held facts never reach the model)
    todo = [m for m in mems if m.status != "held" and str(m.id) not in labels]
    judged_by = "model"
    fallback: dict[str, dict] = {}
    system = LABEL.format(levels="; ".join(f"{lv['code']} {lv['name']} ({lv.get('about', '')})" for lv in levels))
    for start in range(0, len(todo), 20):
        batch = todo[start:start + 20]
        payload = {"areas": [{"name": a["name"], "about": a.get("about", "")} for a in areas],
                   "facts": [{"id": n, "fact": decrypt(db, m.statement_enc)} for n, m in enumerate(batch)]}
        r = await _llm(system, json.dumps(payload, ensure_ascii=False), max_tokens=2000) or {}
        got: dict[int, dict] = {}
        for x in r.get("labels") or []:
            if isinstance(x, dict) and str(x.get("id", "")).isdigit():
                lv = str(x.get("level") or "").upper()[:2]
                got[int(x["id"])] = {"areas": list(dict.fromkeys(filter(None, (_match(a, names) for a in x.get("areas") or []))))[:3],
                                     "level": lv if lv in codes else codes[0]}
        for n, m in enumerate(batch):
            if n in got:
                labels[str(m.id)] = got[n]
            else:   # model unavailable or skipped it: embeddings now, ask the model again next time
                judged_by = "model + embeddings"
                fallback[str(m.id)] = {"areas": _by_embedding(m, areas, vecs), "level": codes[0]}
    cache["labels"] = {k: v for k, v in labels.items() if k in live_ids}
    overrides: dict[str, dict] = state_get(db, "coverage_overrides", {}) or {}

    def lab(m: OwnerMemory) -> dict:
        if m.status == "held":
            return {"areas": _by_embedding(m, areas, vecs), "level": None}
        if str(m.id) in overrides:        # the owner corrected it: their mapping always wins
            o = overrides[str(m.id)]
            base = cache["labels"].get(str(m.id)) or {}
            return {"areas": o.get("areas") or base.get("areas") or [], "level": o.get("level") or base.get("level")}
        return cache["labels"].get(str(m.id)) or fallback.get(str(m.id)) or {"areas": [], "level": None}

    # 2. per area and per level
    rows = {a["name"]: {"facts": 0, "held": 0, "confirmed": 0, "world": 0, "domains": {}, "levels": Counter()} for a in areas}
    level_counts: Counter = Counter()
    pair_facts: Counter = Counter()
    unplaced: list[OwnerMemory] = []
    mem_areas: dict[str, list[str]] = {}
    for m in mems:
        lb = lab(m)
        held = m.status == "held"
        mem_areas[str(m.id)] = [] if held else lb["areas"]
        if not lb["areas"]:
            unplaced.append(m)
            continue
        if lb["level"] and not held:
            level_counts[lb["level"]] += 1
        for i, a in enumerate(lb["areas"]):
            r = rows[a]
            if held:
                r["held"] += 1           # counted, never shown or sent to the model
                continue
            r["facts"] += 1
            r["confirmed"] += m.status == "active"
            if lb["level"]:
                r["levels"][lb["level"]] += 1
            d = domains.get(m.domain_id)
            if d is not None and d.status == "active" and (not d.sensitive or d.authorized):   # names can be revealing
                r["domains"][str(d.id)] = decrypt(db, d.name_enc)
            for b in lb["areas"][i + 1:]:
                pair_facts[tuple(sorted((a, b)))] += 1

    # 2b. the WORLD model (news and markets, kept apart from facts about the owner) counts towards areas and levels
    world = list(db.scalars(select(WorldFact).where(WorldFact.status == "active")))
    world_levels: Counter = Counter()
    for wf in world:
        a = _match(wf.area, names)
        if a:
            rows[a]["world"] += 1
            rows[a]["levels"][wf.level] += 1
        world_levels[wf.level] += 1

    # 3. cross-area connections: facts about two areas at once, and entity relations that join two areas
    ent_areas: dict[str, set[str]] = {}
    for mm in db.scalars(select(MemoryMention)):
        ent_areas.setdefault(str(mm.entity_id), set()).update(mem_areas.get(str(mm.memory_id), []))
    rels = list(db.scalars(select(MemoryRelation).where(MemoryRelation.valid_to.is_(None))))
    ents = {str(e.id): e for e in db.scalars(select(MemoryEntity))}
    pair_rel: Counter = Counter()
    pair_example: dict[tuple, str] = {}
    causal = 0
    for rel in rels:
        verb = str(decrypt(db, rel.relation_enc) or "")
        causal += bool(CAUSAL.search(verb))
        sa, sb = ent_areas.get(str(rel.src_entity), set()), ent_areas.get(str(rel.dst_entity), set())
        for x in sa:
            for y in sb:
                if x == y:
                    continue
                p = tuple(sorted((x, y)))
                pair_rel[p] += 1
                if p not in pair_example and str(rel.src_entity) in ents and str(rel.dst_entity) in ents:
                    pair_example[p] = (f"{decrypt(db, ents[str(rel.src_entity)].name_enc)} {verb} "
                                       f"{decrypt(db, ents[str(rel.dst_entity)].name_enc)}")
    impacts = (state_get(db, "world_digest") or {}).get("impacts") or []
    wf_area = {wf.subject: _match(wf.area, names) for wf in world}
    for i in impacts:   # the world touching the owner: "heavy rain may affect your commute"
        x, y = wf_area.get(i.get("subject")), _match(i.get("owner_area"), names)
        if x and y and x != y:
            p = tuple(sorted((x, y)))
            pair_rel[p] += 1
            pair_example.setdefault(p, i.get("note", ""))
    connections = sorted(({"a": p[0], "b": p[1], "facts": pair_facts[p], "relations": pair_rel[p],
                           "example": pair_example.get(p, "")} for p in set(pair_facts) | set(pair_rel)),
                         key=lambda x: -(x["facts"] + x["relations"]))[:20]

    # 4. intelligence dimensions, from what the engine has actually recorded
    usable = [m for m in mems if m.status != "held"]
    superseded = db.scalar(select(func.count()).select_from(OwnerMemory).where(OwnerMemory.status == "superseded")) or 0
    events = Counter(a for (a,) in db.execute(select(DomainEvent.action)))
    links = db.scalar(select(func.count()).select_from(DomainLink)) or 0
    places = [e for e in ents.values() if PLACE.search(e.kind or "")]
    outer = sum(level_counts[c] for c in codes[4:]) + sum(world_levels[c] for c in codes[4:])
    future = (sum(1 for m in usable if m.expires) + sum(1 for m in usable if m.memory_type == "inference")
              + sum(1 for i in impacts if i.get("note")))   # impact notes are expectations about the owner's world
    first = min((m.first_observed for m in mems), default=None)
    span_days = (datetime.now(timezone.utc) - (first if first.tzinfo else first.replace(tzinfo=timezone.utc))).days if first else 0
    adapt = superseded + events.get("merge", 0) + events.get("split", 0) + events.get("reclassify", 0)
    from agentoodle.overseer.vault.store import KnowledgeLink, Prediction
    causal_links = db.scalar(select(func.count()).select_from(KnowledgeLink).where(KnowledgeLink.kind == "causal")) or 0
    forecasts = db.scalar(select(func.count()).select_from(Prediction)) or 0
    checked = db.scalar(select(func.count()).select_from(Prediction).where(Prediction.status.in_(["true", "false"]))) or 0
    causal += causal_links
    future += forecasts
    adapt += checked + (db.scalar(select(func.count()).select_from(OwnerMemory).where(OwnerMemory.status == "faded")) or 0)
    evidence = {
        "descriptive": (len(usable), f"{len(usable)} facts"),
        "historical": (superseded + sum(events.values()), f"{superseded} replaced facts, {sum(events.values())} history events"),
        "relational": (len(rels) + links, f"{len(rels)} relations, {links} links between domains"),
        "causal": (causal, f"{causal} cause-and-effect relations ({causal_links} inferred and second-checked)"),
        "predictive": (future, f"{future} plans, expectations or time-limited facts, incl. {forecasts} forecasts ({checked} checked)"),
        "temporal": (superseded + sum(1 for m in usable if m.expires), f"learning for {span_days} days, {superseded} facts changed"),
        "spatial": (len(places) + outer, f"{len(places)} places, {outer} facts at local-to-planetary levels"),
        "adaptive": (adapt, f"{adapt} updates (replaced facts, merges, splits, reclassifications)"),
    }
    intelligence = [{"name": k, "about": INTELLIGENCE_ABOUT.get(k, ""), "strength": _strength(evidence.get(k, (0, ""))[0]),
                     "evidence": evidence.get(k, (0, "not measured"))[1]} for k in data.get("intelligence") or []]

    # 5. three models: world (what exists), personal context (the owner and their world), intelligence (inference)
    kinds = Counter((e.kind or "thing").lower() for e in ents.values())
    three = {"world_model": {"entities": len(ents), "kinds": dict(kinds.most_common(8)), "world_facts": len(world),
                             "impacts": len(impacts),
                             "facts_beyond_personal": sum(level_counts[c] for c in codes[3:]) + len(world)},
             "personal_context": {"facts": sum(level_counts[c] for c in codes[:3]),
                                  "held": sum(1 for m in mems if m.status == "held")},
             "intelligence_model": {"relations": len(rels), "causal": causal,
                                    "inferences": sum(1 for m in usable if m.memory_type in {"inference", "observation"})}}

    # 6. discovery: facts that fit no area → the model proposes new areas (the owner accepts them)
    usable_unplaced = [m for m in unplaced if m.status != "held"]
    pkey = ",".join(sorted(str(m.id) for m in usable_unplaced))
    proposals = cache["proposals"].get(pkey) if pkey else []
    if pkey and proposals is None:
        r = await _llm(PROPOSE, json.dumps({"existing_areas": names, "groups": [g.get("name") for g in data["groups"]],
                                            "facts": [{"id": n, "fact": decrypt(db, m.statement_enc)}
                                                      for n, m in enumerate(usable_unplaced[:40])]}, ensure_ascii=False),
                       max_tokens=900) or {}
        proposals = [{"name": str(p.get("name") or "")[:80], "about": str(p.get("about") or "")[:300],
                      "group": str(p.get("group") or "Discovered")[:80], "ask": str(p.get("ask") or "")[:300],
                      "facts": len(p.get("fact_ids") or [])}
                     for p in r.get("proposals") or []
                     if isinstance(p, dict) and p.get("name") and not _match(str(p["name"]), names)][:3]
        if r:
            cache["proposals"] = {pkey: proposals}
    state_put(db, "coverage_labels", cache)
    db.commit()

    groups_out = []
    for g in data.get("groups") or []:
        if not isinstance(g, dict) or g.get("enabled", True) is False:
            continue
        items = []
        for a in [x for x in areas if x["group"] == g.get("name")]:
            r = rows[a["name"]]
            lv = _level(r["facts"] + r["held"] + r["world"])
            items.append({"name": a["name"], "path": a["path"], "about": a.get("about", ""), "level": lv,
                          "facts": r["facts"], "held": r["held"], "confirmed": r["confirmed"], "world": r["world"],
                          "levels": dict(sorted(r["levels"].items())),
                          "domains": [{"id": k, "name": v} for k, v in list(r["domains"].items())[:6]],
                          "ask": a.get("ask", "") if lv in {"empty", "thin"} else ""})
        groups_out.append({"name": g.get("name"), "areas": items,
                           "summary": {s: sum(i["level"] == s for i in items) for s in ("rich", "growing", "thin", "empty")}})
    flat = [i for g in groups_out for i in g["areas"]]
    return {"name": data.get("name"), "version": data.get("version"), "judged_by": judged_by,
            "total_facts": len(mems), "unplaced": len(unplaced), "groups": groups_out,
            "summary": {s: sum(i["level"] == s for i in flat) for s in ("rich", "growing", "thin", "empty")},
            "gaps": [i["name"] for i in flat if i["level"] == "empty"],
            "levels": [{**lv, "facts": level_counts[lv["code"]], "world": world_levels[lv["code"]]} for lv in levels],
            "connections": connections, "intelligence": intelligence, "models": three, "proposals": proposals or [],
            "note": "A view only: memories stay in the domains the Overseer discovered. Coverage never collects data; "
                    "held facts are counted, not shown."}


# ----------------------------------------------------------------------------- the Overseer's own use
# The Overseer (only) studies this: the heartbeat refreshes it and notes what changed, its chat and briefings read it.
# The snapshot (encrypted, in the vault) holds area names and counts only, never fact text. Changed preferences are read live from the vault,
# and only from domains the owner allowed the Overseer to ANALYSE.

def snapshot(db: Session) -> dict[str, Any] | None:
    return state_get(db, "coverage_snapshot")


async def refresh(db: Session) -> dict[str, Any]:
    """Re-measure coverage, compare with the last snapshot, and return the Overseer's notes about what changed."""
    rep = await coverage(db)
    before = snapshot(db) or {}
    old_levels = {a["name"]: a["level"] for g in before.get("groups", []) for a in g.get("areas", [])}
    old_pairs = {(c["a"], c["b"]) for c in before.get("connections", [])}
    order = ["empty", "thin", "growing", "rich"]
    notes = []
    for g in rep["groups"]:
        for a in g["areas"]:
            was = old_levels.get(a["name"])
            if was and was != a["level"]:
                notes.append(f"{a['name']}: {was} → {a['level']}" + (" (I know more now)" if order.index(a["level"]) > order.index(was) else ""))
    for c in rep["connections"]:
        if (c["a"], c["b"]) not in old_pairs:
            notes.append(f"New connection between {c['a']} and {c['b']}" + (f": {c['example']}" if c["example"] else ""))
    for p in rep["proposals"]:
        if p["name"] not in {q.get("name") for q in before.get("proposals", [])}:
            notes.append(f"Proposed a new area: {p['name']} ({p['about']})")
    snap = {"at": datetime.now(timezone.utc).isoformat(), "summary": rep["summary"], "gaps": rep["gaps"],
            "groups": [{"name": g["name"], "areas": [{k: a[k] for k in ("name", "level", "facts", "held", "ask")} for a in g["areas"]]}
                       for g in rep["groups"]],
            "levels": [{k: lv[k] for k in ("code", "name", "facts")} for lv in rep["levels"]],
            "connections": [{k: c[k] for k in ("a", "b", "facts", "relations")} for c in rep["connections"]],
            "intelligence": [{k: i[k] for k in ("name", "strength", "evidence")} for i in rep["intelligence"]],
            "proposals": rep["proposals"], "notes": (notes or before.get("notes", []))[:20],
            "notes_at": datetime.now(timezone.utc).isoformat() if notes else before.get("notes_at")}
    state_put(db, "coverage_snapshot", snap)
    db.commit()
    return {"report": rep, "notes": notes}


def preference_changes(db: Session, days: int = 30, limit: int = 8) -> list[dict[str, str]]:
    """Facts the owner changed recently (old → new), only from domains the Overseer may analyse."""
    from datetime import timedelta
    from agentoodle.overseer.vault.memory_engine import usable_domain_ids
    allowed = set(usable_domain_ids(db, "analyse"))
    since = datetime.now(timezone.utc) - timedelta(days=days)
    out = []
    for old in db.scalars(select(OwnerMemory).where(OwnerMemory.status == "superseded", OwnerMemory.updated_at >= since)
                          .order_by(OwnerMemory.updated_at.desc()).limit(50)):
        new = db.get(OwnerMemory, old.superseded_by) if old.superseded_by else None
        if new is None or old.domain_id not in allowed or new.domain_id not in allowed or new.status == "held":
            continue
        out.append({"was": decrypt(db, old.statement_enc), "now": decrypt(db, new.statement_enc),
                    "when": (old.updated_at or old.first_observed).date().isoformat()})
        if len(out) >= limit:
            break
    return out


def digest(db: Session) -> str:
    """A compact text the Overseer reasons with: coverage, gaps, connections, intelligence, notes, changed preferences."""
    s = snapshot(db)
    if not s:
        return ""
    lines = [f"Coverage of the owner's world (measured {s['at'][:16]}): " + ", ".join(f"{v} {k}" for k, v in s["summary"].items()) + " areas."]
    known = [f"{a['name']} ({a['level']}, {a['facts']} facts)" for g in s["groups"] for a in g["areas"] if a["level"] in {"rich", "growing"}]
    if known:
        lines.append("Best known: " + "; ".join(known[:8]))
    if s.get("gaps"):
        lines.append("Knows nothing yet about: " + ", ".join(s["gaps"][:12]))
    held = [a["name"] for g in s["groups"] for a in g["areas"] if a.get("held")]
    if held:
        lines.append("Has held (unauthorized, unusable) facts in: " + ", ".join(held))
    lv = [f"{x['code']} {x['name']}: {x['facts']}" for x in s.get("levels", []) if x["facts"]]
    if lv:
        lines.append("Facts by level: " + "; ".join(lv))
    if s.get("connections"):
        lines.append("Cross-area connections: " + "; ".join(f"{c['a']} ↔ {c['b']}" for c in s["connections"][:6]))
    lines.append("Intelligence: " + "; ".join(f"{i['name']} {i['strength']}" for i in s.get("intelligence", [])))
    try:   # the world right now (news and markets), and how it may affect the owner
        wd = state_get(db, "world_digest") or {}
        facts = list(db.scalars(select(WorldFact).where(WorldFact.status == "active").order_by(WorldFact.updated_at.desc()).limit(10)))
        if facts:
            lines.append("The world now (from news and markets, untrusted sources summarised): "
                         + " | ".join(f"[{f.level} {f.area}] {decrypt(db, f.statement_enc)}" for f in facts))
        if wd.get("impacts"):
            lines.append("How the world may affect the owner: " + " | ".join(f"(severity {i['severity']}) {i['note']}" for i in wd["impacts"]))
    except Exception:  # noqa: BLE001
        pass
    if s.get("notes"):
        lines.append("My latest notes: " + " | ".join(s["notes"][:6]))
    if s.get("proposals"):
        lines.append("Areas I proposed adding: " + ", ".join(p["name"] for p in s["proposals"]))
    try:
        changes = preference_changes(db)
    except Exception:  # noqa: BLE001
        changes = []
    if changes:
        lines.append("Preferences the owner changed: " + " | ".join(f"was '{c['was']}' → now '{c['now']}' ({c['when']})" for c in changes))
    return "\n".join(lines)


def set_mapping(db: Session, memory_id: str, areas: list[str] | None = None, level: str | None = None) -> dict[str, Any]:
    """The owner's one-click fix of where a fact belongs (areas and/or level). Kept as an override."""
    m = db.get(OwnerMemory, uuid.UUID(str(memory_id)))
    if m is None:
        raise LookupError("memory not found")
    names = [a["name"] for a in _leaves(model())]
    codes = [lv["code"] for lv in model()["levels"]]
    o: dict[str, Any] = {}
    if areas is not None:
        fixed = [x for x in (_match(a, names) for a in areas) if x]
        if areas and not fixed:
            raise ValueError("unknown area; use a name from the coverage model")
        o["areas"] = list(dict.fromkeys(fixed))[:3]
    if level:
        if level.upper()[:2] not in codes:
            raise ValueError(f"level must be one of {codes}")
        o["level"] = level.upper()[:2]
    ov = state_get(db, "coverage_overrides", {}) or {}
    ov[str(m.id)] = {**ov.get(str(m.id), {}), **o}
    state_put(db, "coverage_overrides", ov)
    db.commit()
    return {"memory_id": str(m.id), **ov[str(m.id)]}
