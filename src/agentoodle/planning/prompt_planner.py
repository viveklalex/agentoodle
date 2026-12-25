"""The model plans a job: who does what, with which tools, after whom, and when. One decision, thought through.

There were 600 lines here that changed the plan after the model had made it: tools added and taken away by policies, agents put in an order by their label, a schedule
dropped when a second question did not agree. All of that is gone (the owner, 2026-12-25: "remove all these old code rules permanently"). The code says whether a plan
can be run at all. If it cannot, the model is told why and plans again.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from pydantic import BaseModel, Field

from agentoodle.config import get_settings
from agentoodle.llm.ollama import OllamaClient
from agentoodle.llm.roles import role_model
from agentoodle.permission_manager import BASELINE_TOOLS
from agentoodle.scheduling.natural_language import ONCE, natural_language_scheduler
from agentoodle.tools import replaced
from agentoodle.tools.gateway import tool_gateway
from agentoodle.whereabouts import zone

# Open to every agent, but shown to one only when the plan asks for it: looking up what was found and done before.
LOOKS_BACK = {"work_memory_search", "world_recall", "history_search", "skill_search", "skill_run"}
BY_ITSELF = BASELINE_TOOLS - LOOKS_BACK


class PlannedAgent(BaseModel):
    key: str = Field(min_length=2, max_length=60)
    name: str = Field(min_length=2, max_length=120)
    role: str = Field(default="worker", max_length=80)
    description: str = ""
    system_prompt: str = Field(min_length=10)
    lifecycle_type: str = "task"
    parent_key: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    requested_tools: list[str] = Field(default_factory=list)
    memory_policy: dict[str, Any] = Field(default_factory=dict)
    # Agent Execution Manager policy (all optional; see orchestration/execution_manager.py).
    dependency_mode: str | None = None  # all_success | any_success | all_complete
    optional_dependencies: list[str] = Field(default_factory=list)
    required_outputs: list[str] = Field(default_factory=list)
    condition: dict[str, Any] | None = None
    max_attempts: int | None = Field(default=None, ge=1, le=5)
    timeout_seconds: int | None = Field(default=None, ge=10, le=7200)
    fallback_model: str | None = Field(default=None, max_length=120)
    critical: bool | None = None
    model_name: str | None = Field(default=None, max_length=120)  # per-agent Ollama model (blank = default)
    hitl: dict[str, Any] | None = None        # Human-in-the-Loop policy for this agent (see hitl/controller.py)
    evaluation: dict[str, Any] | None = None  # Output Evaluation policy for this agent
    refine: dict[str, Any] | None = None      # {"until","reviewer","max_rounds"}: judge + improve (orchestration/patterns.py)
    route_to: list[str] = Field(default_factory=list)   # router: branches chosen after this agent
    map: dict[str, Any] | None = None         # {"over","from","max_items","concurrency"}: one run per item


class PromptPlan(BaseModel):
    summary: str
    execution_mode: str = "dag"
    run_now: bool = True
    capabilities: dict[str, Any] = Field(default_factory=dict)  # what the decision model chose from the catalog
    schedule: dict[str, Any] | None = None
    agents: list[PlannedAgent] = Field(min_length=1)
    final_output: str = "Synthesize the agent outputs into a useful response."
    unmet_requirements: list[str] = Field(default_factory=list)


_SAYS = """You are the planner of Agentoodle, a personal assistant that works through AI agents on the person's computer. Make the plan for REQUEST: which agents, what each one does, with which
tools, after whom, and when. Think it through as somebody would who has to live with the result; nobody corrects the plan after you.

HOW THE PLATFORM WORKS
- An agent is a capable model with the tools you give it. It works in steps, sees what comes back, and decides for itself how to go on. It knows REQUEST, its own task and the results of the agents
  in its depends_on, whole; nothing else of the job. It can ask for a further tool, message its colleagues and start helpers of its own.
- Every agent more is another run of the model and another hand-over in which something can get lost. One agent does a whole job well when one kind of skill is enough. Several are worth it when parts
  can go on at the same time, when parts need different skills, or when the person asks for a team: then plan the team that was asked for.
- Whoever finds something out also writes it down and hands it over finished: they have seen it. A colleague who only puts it together, writes it up or checks it knows it second-hand, and what they leave out is gone.
- Agents without a path between them in depends_on run at the same time. The one the others lead to finishes the job: its result, word for word, is what the person gets, so it is the one that has the whole answer. There is exactly one such agent.
- "map" lets an agent run once for each entry of a list that an agent before it makes ("over": what one entry is, "from": that agent's key), many at the same time, and gathers the results.
- "refine" sends an agent's work through rounds of review until it meets "until"; the platform does the reviewing itself ("reviewer" says in a few words who should judge), so it needs no agent for it.
  It costs a lot of time and is for a request that asks for such rounds. Every result gets one look before the person has it anyway.
- "route_to" names agents after this one of which only the fitting ones will run.
- What was looked up for the request already stands under KNOWN BEFORE THE JOB, and every agent reads it too: nobody has to find it again. The rest of the files, pages and data nobody has seen yet. So an agent gets the goal, what it needs to know, what a very good result is and what must not happen. The way there, its steps and how it sorts,
  groups or builds up what it finds are its own decisions, made when it sees what is there; a choice made here in advance would only bind it.
- What still has to be found out (names, places, prices, the newest of something) the agents find out. Do not fill it in from memory.
- Sending, deleting and other risky steps are checked, and asked about where that is needed, at the moment they are done. That needs no agent and no step in the plan.

TOOLS (give an agent what its task may need, also the second way when the first may fail; none when it only thinks or writes from what it is handed)
{tools}
{missing}
WHEN
- "schedule" is null when the work is to be done now, once.
- {{"kind": "work", "cron_expression": "0 9 * * *"}} runs the agents again at each of those times; {{"kind": "work", "run_at": "YYYY-MM-DDTHH:MM"}} runs them once, later (local time).
- {{"kind": "reminder", "message": "..."}} with one of the two only shows the message at that time: no agent works then. Give one agent all the same.
- "description" says the times in words. "run_now": whether the agents begin right away; with a schedule only when the person wants a first run now as well.

"unmet_requirements" stops the job until the person has done something. It is only for something without which nothing of the request can be done in any way: say what is missing. Mostly [].
"briefing" is what every agent reads first beside REQUEST: what the person really wants in the end and what a very good result is like; knowledge that helps to do it; what REQUEST leaves open,
with the sensible reading you suggest, called an assumption. In plain sentences, no longer than it helps; "" when REQUEST is clear as it stands. Never change, narrow or add a wish, and never state an
answer to what REQUEST asks to find out. A job that repeats gets nothing that is true only today.
"look_up" is what you must know about the world to plan well and do not know for certain (what a name means, how something is done today): each a search in a few words or the address of a page. You get
what is found and plan again with it. Mostly []. It goes to the internet: nothing private of the person in it.

Give JSON only: briefing, look_up, summary (the job in a few words), agents (key in snake_case; name; role; description: its task, complete, with every wish of REQUEST that concerns it; system_prompt: who it is, what a very good
result is like here and what must not happen; tools; depends_on), schedule, run_now, final_output (what the person gets in the end), unmet_requirements."""


def choices(catalog: list[dict[str, Any]]) -> dict[str, tuple[str, list[str]]]:
    """What an agent can be given: name -> (what it is, its small tools). The ten tools the agents see, with every connected app and every tool an agent wrote by its own name."""
    from agentoodle.orchestration.desktop_loop import CUA
    from agentoodle.tools import ten

    found: dict[str, list[dict[str, Any]]] = {}
    for item in catalog:
        name, kind = item["name"], ten.of(item["name"])
        if name.startswith("custom__"):
            kind = name
        elif kind == "apps":
            kind = (item.get("server") or name.split("__")[1]) if name.startswith(("mcp__", "int__")) else "records"
        elif name.startswith(CUA) and name[len(CUA):].startswith(("get_", "list_")):
            kind = "screen_look"
        if kind != "team":                                     # everybody has these
            found.setdefault(kind, []).append(item)
    told = {**ten.TEN, "screen_look": "Take a picture of the person's screen, kept as a file that can be sent on, and see which programs and windows are open, beside other tools",
            "screen": ten.TEN["screen"] + ". An agent that has it does its whole task with windows, mouse and keyboard and uses no other tool: what needs others (reading web pages, files, sending) is for another agent",
            "records": "The person's own boards, lists and records in Agentoodle, and the data connected to them"}
    out = {}
    for kind, items in found.items():
        what = told.get(kind) or (items[0].get("description") if kind.startswith("custom__") else "Connected: " + ", ".join(i["name"].rsplit("__", 1)[-1] for i in items))
        out[kind] = (" ".join(str(what).split()), [i["name"] for i in items])
    if "screen" in out:
        out["screen"] = (out["screen"][0], [*out["screen"][1], *out.get("screen_look", ("", []))[1]])
    return out


def _form(tools: list[str]) -> dict[str, Any]:
    text, words = {"type": "string"}, {"type": "array", "items": {"type": "string"}}
    may = lambda shape: {"anyOf": [{"type": "null"}, shape]}  # noqa: E731
    agent = {"type": "object", "required": ["key", "name", "role", "description", "system_prompt", "tools", "depends_on"], "properties": {
        "key": text, "name": text, "role": {"type": "string", "enum": list(PromptPlanner.ROLES)}, "description": text, "system_prompt": text,
        "tools": {"type": "array", "items": {"type": "string", **({"enum": tools} if tools else {})}}, "depends_on": words,
        "map": may({"type": "object", "properties": {"over": text, "from": text}, "required": ["over", "from"]}),
        "refine": may({"type": "object", "properties": {"until": text, "reviewer": text, "max_rounds": {"type": "integer"}}, "required": ["until"]}),
        "route_to": words}}
    return {"type": "object", "required": ["briefing", "look_up", "summary", "agents", "schedule", "run_now", "final_output", "unmet_requirements"], "properties": {
        "briefing": text, "look_up": words, "summary": text, "agents": {"type": "array", "minItems": 1, "items": agent},
        "schedule": may({"type": "object", "required": ["kind"], "properties": {"kind": {"type": "string", "enum": ["work", "reminder"]}, "message": text, "cron_expression": text,
                                                                               "run_at": text, "timezone": text, "description": text}}),
        "run_now": {"type": "boolean"}, "final_output": text, "unmet_requirements": words}}


class PromptPlanner:
    """Turns a person's words into agents that can be run."""

    ROLES = ("researcher", "analyst", "validator", "reporter", "coordinator", "specialist", "worker")
    LIFECYCLES = ("permanent", "persistent", "session", "task", "ephemeral", "scheduled", "event_driven")

    def __init__(self) -> None:
        self.settings = get_settings()
        self.ollama = OllamaClient()

    def _tool_catalog(self) -> list[dict[str, str]]:
        return tool_gateway.catalog()

    async def plan(self, prompt: str, timezone_name: str | None = None, run_now: bool | None = None,
                   resource_context: list[dict[str, Any]] | None = None, brief: str = "", may_look: Any = None) -> dict[str, Any]:
        """The person's words thought through once: the plan, and the briefing its agents read first ("brief" in it). `brief`: what is known before (the
        conversation); `may_look` is awaited before the first look at the web, without it there is none."""
        from agentoodle.integrations.mcp_bridge import mcp_bridge
        from agentoodle.agents.fundamentals import their_folder
        from agentoodle.agents.owner_model import owner_text
        from agentoodle.db import SessionLocal
        from agentoodle.llm.facts import clock_line
        from agentoodle.planning.brief import look_up
        from agentoodle.tools import ten

        timezone_name = timezone_name or zone()
        await mcp_bridge.reconnect_failed()          # a server that is still reconnecting is not "switched off"
        catalog = self._tool_catalog()
        offer = choices(catalog)
        off = [k for k in ten.TEN if k not in offer and k not in {"team", "apps"}]
        system = _SAYS.format(tools="\n".join(f"- {k}: {what}" for k, (what, _) in offer.items()) or "(none)",
                              missing=(f"Switched off or not connected now: {', '.join(off)}. The person switches them on under MCP & tools.\n" if off else ""))
        model = role_model("plan")
        with SessionLocal() as db:                   # a planner that did not know the person wrote "[Your Name]" under their own letter
            person = owner_text(db).strip()
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": f"NOW: {clock_line(timezone_name)} ({timezone_name})\nTHEIR FOLDER, where what agents make for them is kept: {their_folder()}\n\n"
                                                + (f"THE PERSON (known to every agent as well):\n{person}\n\n" if person else "")
                                                + (f"DATA THAT BELONGS TO THE REQUEST (use these ids):\n{json.dumps(resource_context, ensure_ascii=False, default=str)}\n\n" if resource_context else "")
                                                + (f"KNOWN BEFORE THE JOB (help, no new wishes):\n{brief}\n\n" if brief else "") + f"REQUEST:\n{prompt}"}]
        wrong: list[str] = []
        looked: list[str] = []
        said: dict[str, Any] = {}
        while True:
            response = await self.ollama.chat(messages=messages, model=model, response_format=_form(list(offer)), think=self.ollama.thinks(model))
            raw = response.get("content") or ""
            try:
                said = self._parse_json(raw)
                new = [w for w in dict.fromkeys(str(x).strip() for x in said.get("look_up") or []) if w and w not in looked]
                if new and may_look and await may_look():
                    looked += new
                    messages += [{"role": "assistant", "content": raw}, {"role": "user", "content": await look_up(new) + "\n\nGive the whole plan now, and in the briefing the address where a fact comes from."}]
                    continue
                plan = self._read(said, offer, timezone_name)
                break
            except ValueError as exc:                # also what pydantic says
                why = str(exc)
            if why in wrong:                         # told once already: the person's request still gets done, by one agent that has everything it can work with
                plan = self._one_for_all(prompt, offer)
                break
            wrong.append(why)
            messages += [{"role": "assistant", "content": raw or "(nothing)"}, {"role": "user", "content": f"This plan cannot be run: {why}\nGive the whole plan again with this put right."}]
        if run_now is not None:
            plan.run_now = run_now
        dumped = plan.model_dump()
        await self._choose_skills(prompt, dumped["agents"])
        briefing = str(said.get("briefing") or "").strip() if isinstance(said, dict) else ""
        return {**dumped, **({"brief": {"text": briefing, "looked_up": looked}} if briefing else {}), "job": {"title": plan.summary[:160], "leader_key": next(a.key for a in plan.agents if not a.parent_key)}, "timezone": timezone_name,
                "tools_catalog_version": 1, "planner_model": model, "planner_telemetry": {**(response.get("_telemetry") or {}), **({"told_again": wrong} if wrong else {})},
                "tool_descriptions": {item["name"]: item.get("description", "") for item in catalog}}

    def _read(self, said: dict[str, Any], offer: dict[str, tuple[str, list[str]]], timezone_name: str) -> "PromptPlan":
        """The plan as the model gave it, or a ValueError that says why it cannot be run."""
        for a in said.get("agents") or []:
            if not isinstance(a, dict):
                raise ValueError("every agent is an object")
            a["key"] = _norm_key(a.get("key") or a.get("name") or "")
            a["depends_on"] = list(dict.fromkeys(_norm_key(k) for k in a.get("depends_on") or []))
            a["route_to"] = [_norm_key(k) for k in a.get("route_to") or []]
            if isinstance(a.get("map"), dict):
                a["map"] = {**a["map"], "from": _norm_key(a["map"].get("from") or "")}
            named = list(dict.fromkeys(str(t) for t in a.pop("tools", None) or []))
            if unknown := [t for t in named if t not in offer]:
                raise ValueError(f"agent {a['key']}: there is no tool {', '.join(unknown)}. There are: {', '.join(offer) or 'none'}. What cannot be done in any way without a missing one belongs in unmet_requirements.")
            a["requested_tools"] = list(dict.fromkeys(t for k in named for t in offer[k][1]))
        plan = PromptPlan.model_validate({k: v for k, v in said.items() if v is not None or k == "schedule"})
        end = one_end(plan.agents)
        for a in plan.agents:                        # who belongs to whom, for the pages that show the team
            a.parent_key = None if a is end else end.key
            a.role = self._normalize_choice(a.role, self.ROLES, "specialist")
            a.lifecycle_type = "scheduled" if plan.schedule else "task"
            a.memory_policy = dict(MEMORY)
        plan.schedule = _times(plan.schedule, timezone_name)
        if not plan.schedule:
            plan.run_now = True                      # work without a time that does not begin now would never begin
        plan.execution_mode = "dag"
        return plan

    def _one_for_all(self, prompt: str, offer: dict[str, tuple[str, list[str]]]) -> "PromptPlan":
        return PromptPlan(summary=prompt[:160], agents=[PlannedAgent(
            key="agent", name="Agentoodle", role="specialist", description="Do everything the request asks for.", memory_policy=dict(MEMORY),
            system_prompt="You carry out the person's whole request yourself and give them the result.",
            requested_tools=list(dict.fromkeys(t for k, (_, tools) in offer.items() if k != "screen" for t in tools)))])

    @staticmethod
    def _normalize_choice(value: str | None, allowed: tuple[str, ...], default: str) -> str:
        cleaned = str(value or "").strip().lower()
        if cleaned in allowed:
            return cleaned
        # A template echo such as "researcher|analyst|..." carries no real choice: use the default.
        # Free text such as "Senior Researcher" maps to the allowed value it contains.
        candidates = [part.strip() for part in re.split(r"[|,/]", cleaned)]
        if len(candidates) > 1:
            return default
        return next((item for item in allowed if item in cleaned), default)

    @staticmethod
    def _parse_json(content: str) -> dict[str, Any]:
        content = content.strip()
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.I)
        start, end = content.find("{"), content.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("Planner response did not contain a JSON object")
        parsed = json.loads(content[start : end + 1])
        if not isinstance(parsed, dict):
            raise ValueError("Planner response must be a JSON object")
        return parsed

    async def _choose_skills(self, prompt: str, agents: list[dict[str, Any]]) -> None:
        """Each agent's playbooks, chosen by meaning (embedding shortlist + the model's pick); recorded in the plan."""
        from agentoodle.llm.decider import configured_decision_model
        from agentoodle.skills_library.select import choose

        async def chat(messages, schema):
            return await self.ollama.chat(messages, model=configured_decision_model(), temperature=0.0, response_format=schema)

        async def one(agent: dict[str, Any]) -> None:
            text = " ".join([prompt, str(agent.get("name") or ""), str(agent.get("description") or ""),
                             str(agent.get("system_prompt") or "")])
            try:
                agent["skills"], agent["skills_reason"] = await choose(chat, text)
            except Exception:  # noqa: BLE001 — skills are guidance, never a blocker; the factory falls back
                pass

        await asyncio.gather(*(one(a) for a in agents))

    def _enforce_job_structure(self, plan: "PromptPlan", max_agents: int | None = None) -> None:
        """Every plan is a job: one root (a single worker, or a Job Leader with assistants), depth-bounded."""
        # A leader with a single assistant adds a whole model run that only repeats the assistant's answer.
        leaders = [a for a in plan.agents if not a.parent_key and a.role == "coordinator"]
        if len(plan.agents) == 2 and len(leaders) == 1:
            child = next(a for a in plan.agents if a.key != leaders[0].key)
            if child.parent_key == leaders[0].key or not child.parent_key:
                child.parent_key, child.depends_on = None, [d for d in child.depends_on if d != leaders[0].key]
                child.requested_tools = list(dict.fromkeys([*child.requested_tools, *leaders[0].requested_tools]))
                plan.agents = [child]
        roots = [agent for agent in plan.agents if not agent.parent_key]
        # A root that has its own tools AND sub-agents is a worker, whatever its label: a parent runs after its
        # children, so its own step (often the FIRST step of the request) would run last. It becomes an assistant.
        single_worker_root = (len(roots) == 1 and roots[0].requested_tools
                              and any(agent.parent_key == roots[0].key for agent in plan.agents))
        if single_worker_root:
            former_children = {a.key for a in plan.agents if a.parent_key == roots[0].key}
            roots[0].depends_on = [d for d in roots[0].depends_on if d not in former_children]
            if roots[0].role == "coordinator":
                roots[0].role = "specialist"
            for agent in plan.agents:
                if agent.parent_key == roots[0].key:
                    agent.parent_key = None
            roots = [agent for agent in plan.agents if not agent.parent_key]
            single_worker_root = False
        if len(roots) > 1 or single_worker_root:
            # Only a coordinator with no tools of its own can lead: one with tools has its own step to do first.
            leader = None if single_worker_root else next((agent for agent in roots if agent.role == "coordinator"
                                                            and not agent.requested_tools), None)
            if leader is None:
                key = "job_leader"
                while key in {agent.key for agent in plan.agents}:
                    key += "_x"
                leader = PlannedAgent(
                    key=key, name="Job Leader", role="coordinator", lifecycle_type="task",
                    description=f"Leads the job: {plan.summary[:300]}",
                    system_prompt=("You are the Job Leader for this job: " + plan.summary +
                                   "\nYour assistants have completed their subtasks. Review their hand-offs, check them "
                                   "against the objective, resolve conflicts and produce the final deliverable for the user. "
                                   "Do not claim actions that no assistant or tool performed."),
                )
                plan.agents.insert(0, leader)
            for agent in roots:
                if agent.key != leader.key:
                    agent.parent_key = leader.key
        # Keep the hierarchy within the configured delegation depth by re-attaching deep nodes upward.
        max_depth = self.settings.max_agent_delegation_depth
        by_key = {agent.key: agent for agent in plan.agents}

        def chain(agent: PlannedAgent) -> list[str]:
            path, current, seen = [], agent, set()
            while current.parent_key and current.parent_key in by_key and current.parent_key not in seen:
                seen.add(current.parent_key)
                path.append(current.parent_key)
                current = by_key[current.parent_key]
            return path

        for agent in plan.agents:
            ancestors = chain(agent)
            if len(ancestors) + 1 > max_depth:
                # ancestors[-1] is the root; keep the deepest allowed ancestor as the new parent.
                agent.parent_key = ancestors[len(ancestors) - (max_depth - 1)]
        limit = max_agents or self.settings.max_planned_agents
        if len(plan.agents) > limit:
            raise ValueError(f"The plan exceeds the agent limit ({limit})")

    @staticmethod
    def _break_cycles(plan: "PromptPlan") -> None:
        """Drop dependency edges that would close a cycle so the job is always a DAG."""
        by_key = {a.key: a for a in plan.agents}
        state: dict[str, int] = {}

        def visit(key: str) -> None:
            state[key] = 1
            agent = by_key[key]
            kept = []
            for dep in agent.depends_on:
                if dep not in by_key or state.get(dep) == 1:
                    continue
                if state.get(dep) is None:
                    visit(dep)
                kept.append(dep)
            agent.depends_on = kept
            state[key] = 2

        for agent in plan.agents:
            if state.get(agent.key) is None:
                visit(agent.key)

def one_end(agents: list[Any]) -> Any:
    """The agent everybody's work leads to. A ValueError says what stands against it."""
    by_key = {a.key: a for a in agents}
    if len(by_key) != len(agents):
        raise ValueError("two agents have the same key")
    for a in agents:
        named = [*a.depends_on, *a.route_to, *([a.map["from"]] if a.map else [])]
        if unknown := [k for k in named if k not in by_key]:
            raise ValueError(f"agent {a.key} names {', '.join(unknown)}, which is no agent of this plan")
        if a.map and a.map["from"] not in a.depends_on:
            a.depends_on.append(a.map["from"])       # a list is there only when the agent that makes it is done
    done: set[str] = set()
    while more := [a.key for a in agents if a.key not in done and set(a.depends_on) <= done]:
        done.update(more)
    if left := [a.key for a in agents if a.key not in done]:
        raise ValueError(f"these agents wait for each other in a circle: {', '.join(left)}")
    waited = {k for a in agents for k in a.depends_on}
    ends = [a for a in agents if a.key not in waited]
    if len(ends) > 1:
        raise ValueError(f"the job has several ends ({', '.join(a.key for a in ends)}): exactly one agent finishes it, with the results of the others in its depends_on")
    return ends[0]


def _times(spec: dict[str, Any] | None, timezone_name: str) -> dict[str, Any] | None:
    if not spec:
        return None
    spec = {k: v for k, v in spec.items() if v not in (None, "")}
    spec["timezone"] = spec.get("timezone") or timezone_name
    if spec.get("run_at"):
        spec["cron_expression"] = ONCE
    try:
        natural_language_scheduler.next_run(spec["cron_expression"], spec["timezone"], spec.get("run_at"))
    except Exception as exc:  # noqa: BLE001 - whatever the time reader says, the model has to give another one
        raise ValueError(f"the schedule has no time that can be read ({type(exc).__name__}: {exc}): give a cron_expression with five fields or run_at as YYYY-MM-DDTHH:MM, or schedule null for work that is done now") from exc
    if spec.get("kind") == "reminder" and not spec.get("message"):
        raise ValueError("a reminder needs the message the person is shown")
    return spec


MEMORY = {"allow_shared_memory": False, "allow_ltm": True, "share_global_memory": False, "stm_ttl_hours": 6, "wm_ttl_hours": 24}     # each agent has its own; the orchestrator hands on what a job needs


def _norm_key(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", str(value)).lower()


class WorkflowDefinition(PromptPlan):
    """A workflow written by a person (JSON file, UI or CLI) instead of the LLM planner."""

    agents: list[PlannedAgent] = Field(min_length=1, max_length=1000)


def definition_to_plan(definition: dict[str, Any], timezone_name: str, run_now: bool | None = None) -> dict[str, Any]:
    """Validate an imported workflow definition with the same rules as planner output (catalog-only tools,
    one Job Leader, bounded nesting, DAG) and return the plan dict the submission service expects.

    A parent with children waits for them (depends_on) so its hand-off includes their outputs.
    """
    from agentoodle.config import get_settings

    settings = get_settings()
    plan = WorkflowDefinition.model_validate(definition)
    if len(plan.agents) > settings.max_imported_agents:
        raise ValueError(f"The workflow has {len(plan.agents)} agents; MAX_IMPORTED_AGENTS is {settings.max_imported_agents}")
    planner = prompt_planner
    catalog = planner._tool_catalog()
    catalog_names = {item["name"] for item in catalog}
    keys = [_norm_key(agent.key) for agent in plan.agents]
    if len(keys) != len(set(keys)):
        raise ValueError("Workflow agent keys must be unique")
    for agent, key in zip(plan.agents, keys):
        agent.key = key
    unavailable: list[str] = []
    for agent in plan.agents:
        if agent.parent_key:
            agent.parent_key = _norm_key(agent.parent_key)
        agent.depends_on = [_norm_key(k) for k in agent.depends_on]
        agent.optional_dependencies = [_norm_key(k) for k in agent.optional_dependencies]
        agent.required_outputs = [_norm_key(k) for k in agent.required_outputs]
        if agent.condition:
            if not agent.condition.get("node"):
                raise ValueError(f"Agent {agent.key}: condition needs a 'node'")
            agent.condition = {**agent.condition, "node": _norm_key(str(agent.condition["node"]))}
            if agent.condition.get("op", "succeeded") not in {"contains", "not_contains", "equals", "matches", "succeeded", "failed"}:
                raise ValueError(f"Agent {agent.key}: unsupported condition op {agent.condition.get('op')}")
        if agent.dependency_mode and agent.dependency_mode not in {"all_success", "any_success", "all_complete"}:
            raise ValueError(f"Agent {agent.key}: dependency_mode must be all_success, any_success or all_complete")
        agent.requested_tools = replaced.names(agent.requested_tools)
        unavailable.extend(t for t in agent.requested_tools if t not in catalog_names)
        agent.requested_tools = [t for t in dict.fromkeys(agent.requested_tools) if t in catalog_names
                                 and t not in BY_ITSELF]
        agent.role = planner._normalize_choice(agent.role, planner.ROLES, "specialist")
        agent.lifecycle_type = planner._normalize_choice(agent.lifecycle_type, planner.LIFECYCLES, "task")
    key_set = {a.key for a in plan.agents}
    for agent in plan.agents:
        if agent.parent_key and agent.parent_key not in key_set:
            raise ValueError(f"Agent {agent.key} references unknown parent {agent.parent_key}")
        children = [c.key for c in plan.agents if c.parent_key == agent.key]
        agent.depends_on = list(dict.fromkeys([k for k in agent.depends_on if k in key_set and k != agent.key] + children))
        for ref in [*agent.optional_dependencies, *agent.required_outputs, *([agent.condition["node"]] if agent.condition else [])]:
            if ref not in key_set:
                raise ValueError(f"Agent {agent.key} references unknown agent {ref}")
        # A data dependency is also a hard dependency.
        agent.depends_on = list(dict.fromkeys(agent.depends_on + agent.required_outputs))
        agent.optional_dependencies = [k for k in agent.optional_dependencies if k not in agent.depends_on and k != agent.key]
    if unavailable:
        plan.unmet_requirements = list(dict.fromkeys([*plan.unmet_requirements,
                                                      *[f"Tool is not configured or discovered: {n}" for n in unavailable]]))
    planner._enforce_job_structure(plan, max_agents=settings.max_imported_agents)
    planner._break_cycles(plan)
    from agentoodle.orchestration.execution_manager import validate_graph

    validate_graph([agent.model_dump() for agent in plan.agents])  # optional and condition edges must be acyclic too
    if run_now is not None:
        plan.run_now = run_now
    elif not plan.schedule:
        plan.run_now = True
    if plan.schedule:
        plan.schedule["timezone"] = plan.schedule.get("timezone") or timezone_name
    plan.execution_mode = "dag"
    leader = next(agent for agent in plan.agents if not agent.parent_key)
    return {**plan.model_dump(), "job": {"title": plan.summary[:160], "leader_key": leader.key}, "timezone": timezone_name,
            "tools_catalog_version": 1, "planner_model": "imported-definition", "source": "definition",
            "tool_descriptions": {item["name"]: item.get("description", "") for item in catalog}}


prompt_planner = PromptPlanner()
