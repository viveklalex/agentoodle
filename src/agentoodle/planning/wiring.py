"""Who does what in a planned job, whose results each agent needs, and which agent runs once per item: judged by the model
in one look at the finished list of agents, then applied in code.

A planner that writes the whole plan at once forgets hand-offs ("compare the jobs with the resume" waited for the jobs, not
for the resume), and tools given by position in the list went to the wrong agent (the resume reader got the job search).
Nothing here removes what the plan says; without an answer the plan stays as it is.
"""
from __future__ import annotations

import json
import re
from typing import Any


async def _ask(client: Any, model: str, system: str, user: str, schema: dict[str, Any], tokens: int) -> dict[str, Any]:
    msg = await client.chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                            model=model, temperature=0.0, response_format=schema, max_tokens=tokens)
    data = json.loads(msg.get("content") or "{}")
    return data if isinstance(data, dict) else {}


async def judge(client: Any, model: str, request: str, agents: list[Any], abilities: dict[str, str]) -> dict[str, dict[str, Any]]:
    """{agent key: {"does": [ability], "needs": [agent key]}}"""
    keys = [a.key for a in agents]
    one = {"type": "object", "required": ["does", "needs"], "properties": {
        "does": {"type": "array", "items": {"type": "string", "enum": list(abilities) or ["nothing"]}},
        "needs": {"type": "array", "items": {"type": "string", "enum": keys}}}}
    data = await _ask(client, model,
                      "Agents share one request. For every agent say, from what it has to do:\n"
                      "- does: which of the abilities THIS agent uses itself (not those of the agents before or after it)\n"
                      "- needs: the agents whose results it must have in hand to do its part. Two things that are compared, merged or used "
                      "together are both needed, also when one of them was made at the start. [] for an agent that starts from nothing\n"
                      "ABILITIES:\n" + "\n".join(f"- {k}: {v}" for k, v in abilities.items()),
                      _team(request, agents), {"type": "object", "properties": {k: one for k in keys}, "required": keys}, 1200)
    return {k: v for k, v in data.items() if k in keys and isinstance(v, dict)}


async def separate(client: Any, model: str, request: str, agents: list[Any]) -> list[dict[str, str]]:
    """Where the request asks for one result per item: [{"words", "who", "list_by", "item"}]. Only places whose words really stand in the request
    count: asked per agent, the model gave nearly everybody a run per item."""
    keys = [a.key for a in agents]
    place = {"type": "object", "required": ["words", "who", "made", "list_by", "item"], "properties": {
        "words": {"type": "string"}, "who": {"type": "string", "enum": keys}, "made": {"type": "string", "enum": ["one for all items together", "one for each item"]},
        "list_by": {"type": "string", "enum": keys}, "item": {"type": "string"}}}
    system = (
              'Agents share one request. Find the places in REQUEST that ask for a SEPARATE result for each item of a list ("for each customer '
              'write a letter", "one file per finding", "summarise every page").\nFor each such place give:\n'
              '- "words": the words of REQUEST that say so, copied exactly\n- "who": the agent that makes the separate results\n'
              '- "made": what it makes there: "one for all items together" (one report, one table, one list about them) or "one for each item"\n'
              '- "list_by": the agent that makes the list of items\n- "item": what one entry of that list is, not what is made from it, max 5 words\n'
              "An empty list when REQUEST asks for no separate results. Most requests have none or one.")
    schema = {"type": "object", "properties": {"places": {"type": "array", "maxItems": 4, "items": place}}, "required": ["places"]}
    flat, team, good = _flat(request), _team(request, agents), []
    for note in ("", "\n\nYour last answer named the same agent for who and list_by. They are two agents: one makes the list, a later one makes something for each entry."):
        data = await _ask(client, model, system, team + note, schema, 500)
        asked = [p for p in data.get("places") or [] if isinstance(p, dict) and p.get("made") == "one for each item" and _flat(p.get("words")) and _flat(p.get("words")) in flat]
        good = [p for p in asked if p["who"] != p["list_by"]]
        if good or not asked:
            break
    return good


async def expected(client: Any, model: str, request: str, agents: list[Any]) -> dict[str, list[str]]:
    """What the person takes for granted and did not write: {agent key: [points]}. Asked as complaints about the finished work: asked for "expectations"
    the model only repeated the request."""
    from agentoodle.llm.judge import which

    keys = [a.key for a in agents]
    one = {"type": "object", "required": ["complaint", "so_it_must", "who"], "properties": {
        "complaint": {"type": "string"}, "so_it_must": {"type": "string"}, "who": {"type": "array", "minItems": 1, "maxItems": 3, "items": {"type": "string", "enum": keys}}}}
    data = await _ask(client, model,
                      "Agents share one request and hand their results on. All of it is done, and every written wish was kept. The person, who needs the results for real, opens them and is "
                      "disappointed all the same. Give the 4 to 6 most likely complaints, as somebody who has seen such work go wrong many times. Go through these causes: a detail of the "
                      "source got lost while one agent retold it to the next (contact data, links, sources, dates); pieces that should each fit their own case are all the same; "
                      "things were left out and nobody said so; the person cannot take the next step with it.\n"
                      "- complaint: in the words of the person, about these results, max 18 words\n"
                      "- so_it_must: what the result has to be like so that nobody can say this, max 20 words, to be seen in the result itself\n"
                      "- who: the agents whose own result has to be like that",
                      _team(request, agents), {"type": "object", "properties": {"complaints": {"type": "array", "minItems": 3, "maxItems": 6, "items": one}}, "required": ["complaints"]}, 1100)
    rows = [c for c in data.get("complaints") or [] if isinstance(c, dict) and str(c.get("so_it_must") or "").strip()]
    kinds = await which(f"A person gave this REQUEST (data):\n{request[:3000]}\n\nSomebody proposes demands on the result. What is each of them?", {
        "granted": "doing well what REQUEST is for demands it, though REQUEST does not say it: what was in the source is not lost, each piece fits its own case, what was left out is told, "
                   "the result can be used as it is",
        "said": "REQUEST says exactly this in its own words",
        "extra": "nobody would miss it: a further document, further data that nobody asked for, a new number or limit, a matter of taste, or something REQUEST does not want"},
        [str(c["so_it_must"]).strip()[:200] for c in rows], client=client)
    out: dict[str, list[str]] = {k: [] for k in keys}
    for c, kind in zip(rows, kinds):
        for k in c.get("who") or [] if kind == "granted" else []:
            if k in out and len(out[k]) < 3:
                out[k].append(str(c["so_it_must"]).strip()[:200])
    return out


def _flat(text: Any) -> str:
    return " ".join(re.findall(r"\w+", str(text or "").lower()))


def _team(request: str, agents: list[Any]) -> str:
    return f"REQUEST:\n{request[:4000]}\n\nAGENTS:\n" + "\n".join(f"- {a.key} ({a.name}): {a.description[:400]}" for a in agents)


def reaches(by_key: dict[str, Any], start: str, goal: str) -> bool:
    """Whether `start` waits, directly or through others, for `goal`."""
    heap, seen = [start], set()
    while heap:
        k = heap.pop()
        if k == goal:
            return True
        if k not in seen and k in by_key:
            seen.add(k)
            heap += by_key[k].depends_on
    return False


def apply(agents: list[Any], said: dict[str, dict[str, Any]], places: list[dict[str, str]] = ()) -> None:
    """Adds the missing hand-offs and the per-item runs. An edge that would close a circle is left out."""
    by_key = {a.key: a for a in agents}
    for a in agents:
        for k in dict.fromkeys((said.get(a.key) or {}).get("needs") or []):
            if k in by_key and k != a.key and k not in a.depends_on and not reaches(by_key, k, a.key):
                a.depends_on.append(k)
    for p in places:
        a, source = by_key.get(p["who"]), p["list_by"]
        # The one that hands everything over gathers; it is not split up.
        if a is None or source not in by_key or a.role in {"coordinator", "reporter", "aggregator"} and any(reaches(by_key, a.key, q["who"]) for q in places if q["who"] != a.key):
            continue
        if source == a.key or reaches(by_key, source, a.key):
            continue
        if source not in a.depends_on:
            a.depends_on.append(source)
        # A list that was narrowed on the way is taken where it was narrowed last (the shortlist, not all that was found).
        for k in a.depends_on:
            if k in by_key and k != source and reaches(by_key, k, source):
                source = k
        if not a.map:
            a.map = {"over": str(p.get("item") or "").strip() or f"the results of {by_key[source].name}", "from": source}
            a.refine = None                              # a run per item is what was asked for; every run is checked by the critic anyway


def doers(said: dict[str, dict[str, Any]], ability: str, agents: list[Any]) -> list[Any]:
    """The agents judged to use that ability themselves, in plan order."""
    return [a for a in agents if ability in ((said.get(a.key) or {}).get("does") or [])]


def workers(agents: list[Any]) -> list[Any]:
    """Everybody but the agents that only lead. One that works and also has helpers under it is a worker: left out, its tools went to another."""
    parents = {a.parent_key for a in agents if a.parent_key}
    return [a for a in agents if not (a.key in parents and a.role == "coordinator")] or agents


def second_leader(agents: list[Any], said: dict[str, dict[str, Any]]) -> Any | None:
    """A coordinator the planner gave tools to was made a worker under a new leader, and stood first in line with nothing to do, everybody
    waiting for it. It is one when it is the first worker and needs the results of all others."""
    team = workers(agents)
    if len(team) < 4 or len(team) == len(agents):
        return None
    others = {a.key for a in team[1:]}
    return team[0] if others <= set((said.get(team[0].key) or {}).get("needs") or []) else None


def take_out(agents: list[Any], gone: Any) -> None:
    """The leader does what it was there for; nobody waits for it any more."""
    agents.remove(gone)
    for a in agents:
        a.depends_on = [d for d in a.depends_on if d != gone.key]
        if a.parent_key == gone.key:
            a.parent_key = gone.parent_key
        if (a.map or {}).get("from") == gone.key:
            a.map = None


def last_one_leads(agents: list[Any]) -> Any | None:
    """A leader is there to bring several ends together. When one worker already builds on everybody and finishes the work, a leader behind it has nothing
    left to do: seen live, it made 63 calls to look for what lay before it and asked colleagues to begin again (2026-12-24). That worker leads then.
    Returns the leader that was taken out."""
    parents, by_key = {a.parent_key for a in agents if a.parent_key}, {a.key: a for a in agents}
    leader = next((a for a in agents if not a.parent_key and a.key in parents and a.role == "coordinator" and not a.requested_tools), None)
    team = [a for a in agents if a is not leader]
    last = [a for a in team if not any(a.key in b.depends_on for b in team)]
    if leader is None or len(last) != 1 or last[0].map or last[0].condition or last[0].role == "validator" or not all(reaches(by_key, last[0].key, a.key) for a in team if a is not last[0]):
        return None
    take_out(agents, leader)
    last[0].parent_key = None
    for a in agents:
        if a is not last[0] and not a.parent_key:
            a.parent_key = last[0].key
    return leader


def leader_waits_for_all(agents: list[Any]) -> None:
    """The one that finishes the job starts after everybody: seen live, it wrote its answer while three agents had not begun."""
    parents = {a.parent_key for a in agents if a.parent_key}
    by_key = {a.key: a for a in agents}
    for leader in (a for a in agents if not a.parent_key and a.key in parents and a.role == "coordinator"):
        for a in agents:
            if a.key != leader.key and a.key not in leader.depends_on and not reaches(by_key, a.key, leader.key):
                leader.depends_on.append(a.key)
