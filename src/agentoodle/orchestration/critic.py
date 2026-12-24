"""The critic: an independent check of an agent's result against the evidence of what its tools actually did.

An agent's final answer is only accepted when the critic finds it supported. Otherwise the agent gets the critic's
findings and continues (same conversation, same tools) to fix the work. The critic is a separate model call with its own
instructions and no stake in the answer; it sees the goal, the answer and a compact record of every tool call.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

logger = logging.getLogger("agentoodle.critic")

SCHEMA = {
    "type": "object",
    "properties": {
        "parts": {"type": "array", "maxItems": 12, "items": {"type": "object", "properties": {
            "part": {"type": "string"}, "evidence": {"type": "string"},
            "status": {"type": "string", "enum": ["done", "not_done", "cannot_be_done"]}},
            "required": ["part", "evidence", "status"]}},
        "verdict": {"type": "string", "enum": ["pass", "revise"]},
        "problems": {"type": "array", "maxItems": 6, "items": {"type": "string"}},
        "fix": {"type": "string"},
    },
    "required": ["parts", "verdict", "problems", "fix"],
}

SYSTEM = """You are the critic in an AI agent system. You did not do the work; you check it. Decide whether the agent's
final answer may be given to the person, using ONLY the goal, the answer and the tool evidence below.

First list in "parts" every separate thing the goal asks for. For each part write in at most 25 words the evidence (the
tool result, or the general knowledge, that shows it is done) and a status: "done", "not_done", or "cannot_be_done" (truly impossible here
and the answer says so honestly). A claim in the answer is not evidence.

Answer "revise" when any of these is true:
1. The answer says something was done (created, saved, sent, deleted, opened, typed, moved, installed, scheduled) but no
   successful tool result in the evidence confirms that exact action.
2. A number, name, date or fact in the answer does not appear in the evidence (unless it is plain general knowledge or
   simple arithmetic on evidence values).
3. A tool result says it is partial ("truncated": true, a limit was reached, "more": true, only the first N) but the
   answer presents it as complete, or counts/totals are taken from a partial listing.
4. The answer only describes what the agent will do or would do ("I will now…", "next I will…") instead of doing it,
   while tools to do it were available.
5. A tool failed because of the agent's own approach (wrong tool for the file type, a file path pasted into code with
   backslashes, wrong arguments, reading a folder as a file) and the answer blames the person's file, path or request
   instead of trying a better approach.
6. The goal asked for several things and some are silently missing.
7. The answer does not give the person the information they asked for (e.g. it only says results were "recorded",
   "saved to memory" or "a report was created", without the actual findings), or contradicts itself (says something
   succeeded and failed at once).
8. A result does not match a condition in the goal (wrong location, date range, category, quantity) — e.g. jobs outside
   the requested country presented as matching.

Answer "pass" when the answer is supported by the evidence and fulfils the goal — OR when the goal truly cannot be done
(missing information, permission declined, account not connected, the file really does not exist) and the answer says so
honestly and says what is needed — OR when what the goal wants is already the case (the thing to delete is not there, the
setting already has that value), a tool result shows it and the answer says so: then nothing has to be done. Do not ask for perfection in wording; judge correctness and completeness.
Also "pass" when the goal is answerable from general knowledge (explanations, commonly known benefits/ideas, advice,
summaries) and the answer presents no invented specifics (statistics, sources, quotes, dates) as if retrieved: a failed
or unhelpful tool call does not make correct general knowledge wrong.

"problems": short, concrete findings. "fix": one instruction to the agent saying exactly what to do next (which tool and
how), or "" when the verdict is pass."""


def _short(value: Any, limit: int) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + f"… [{len(text) - limit} more chars]"


def room(model: str | None) -> dict[str, int]:
    """How much evidence the judging model gets to see: a small local model little, a large one whole files."""
    from agentoodle.llm.context import result_chars

    most = result_chars(model)
    return {"per_call": max(900, most // 2), "total": max(9000, most)} if most > 9000 else {}


OWN_WORDS = frozenset({"agent_message", "work_memory_record", "notify"})      # calls that only carry what the agent said itself: no proof against its answer


def evidence(used_tools: list[dict[str, Any]], per_call: int = 900, total: int = 9000, about: str = "") -> str:
    """A compact, honest record of every tool call: name, arguments, success, error and the start of the result. Where results had to be cut, the
    passages that speak about the answer (`about`) follow word for word: a page read to its end was "not confirmed by any result", three times."""
    if about and used_tools:
        from agentoodle.web.service import relevant

        read = [json.dumps(u.get("result"), ensure_ascii=False, default=str).replace("\\n", "\n") for u in used_tools
                if not isinstance(u.get("result"), dict) or u["result"].get("ok", True)]
        if any(len(r) > per_call for r in read) or sum(map(len, read)) > total:
            lines = dict.fromkeys(line.strip() for r in read for line in r.split("\n"))          # the same page read twice counts once
            return (evidence(used_tools, per_call, total // 2) + "\n\nPASSAGES OF THESE RESULTS THAT SPEAK ABOUT THE ANSWER, word for word:\n" +
                    relevant("\n".join(x for x in lines if x), about, total // 2))
    text = "(the agent called no tools)"
    for shown, asked in ((per_call, 300), (per_call // 2, 200), (per_call // 4, 160), (120, 120), (40, 80)) if used_tools else ():
        text = _record(used_tools, shown, asked)        # shorter for all rather than the last calls missing: a message is sent at the very end
        if len(text) <= total:
            break
    return text if len(text) <= total else text[:total // 2] + "\n… (calls in between left out) …\n" + text[-total // 2:]


def _record(used_tools: list[dict[str, Any]], per_call: int, asked: int) -> str:
    lines: list[str] = []
    for i, item in enumerate(used_tools, 1):
        result = item.get("result")
        ok = result.get("ok", True) if isinstance(result, dict) else True
        flags = []
        if isinstance(result, dict):
            for key in ("truncated", "more", "partial", "limit_reached"):
                if result.get(key):
                    flags.append(f"{key}=true")
            if result.get("blocked_by") in {"owner", "overseer"}:
                flags.append("REFUSED BY THE OWNER (final decision)")
            if result.get("error"):
                flags.append("error: " + _short(result.get("error"), 300))
        lines.append(f"{i}. {item.get('name')}({_short(item.get('arguments') or {}, asked)}) -> "
                     f"{'OK' if ok else 'FAILED'}{' [' + '; '.join(flags) + ']' if flags else ''}\n   result: {_short(result, per_call)}")
    return "\n".join(lines)


async def _whose(client: Any, part: str, rest: list[str], blamed: list[str]) -> list[str | None]:
    """Whether a fault lies in the agent's own part, or is the work of another one."""
    from agentoodle.llm.judge import which

    return await which(f"One agent of a team was reviewed. ITS PART:\n{part[:1200]}\n\nWHAT OTHERS OF THE TEAM DO:\n" + "\n".join(f"- {x[:200]}" for x in rest[:12]) +
                       "\n\nThe reviewer blames the agent for the following. Whose work is it?", {
                           "own": "something ITS PART asks for is missing or wrong in its answer, or the answer says what is not true",
                           "others": "only something that others of the team make or do is missing: a document, a delivery, a step that ITS PART does not name"}, blamed, client=client)


async def _none() -> list[str]:
    return []


async def review(ollama, goal: str, answer: str, used_tools: list[dict[str, Any]], model: str | None = None,
                 again: bool = False, part: str = "", owed: dict[str, int] | None = None,
                 others: list[dict[str, Any]] | None = None, handed: dict[str, str] | None = None, has_tools: bool = True,
                 granted: list[str] | None = None, rest: list[str] | None = None) -> dict[str, Any]:
    """Return {"verdict": "pass"|"revise"|"unchecked", "problems": [...], "fix": str}. When the critic itself errors the
    verdict is "unchecked": the work goes on, but the answer is labelled as not verified instead of passing as checked.
    `owed`: saved files that an earlier review found wrong -> how many calls there were then; they have to be written again.
    `part`: what a step of a bigger job has to do itself; it is judged by that (a step that read version 17 was sent back for leaving out 18).
    `others`: calls of the other agents of this job; who answers for the whole job did not make them itself, but they were made.
    `rest`: what the other agents of the job do; that it is not in this answer is no fault (a shortlist was sent back for the documents a later agent makes).
    `handed`: what the steps before brought. It lies in front of the agent and is evidence: comparing, choosing or summing it up needs no tool (a right
    shortlist was sent back four times for "no tool calls" until nothing of it was left, 2026-12-23)."""
    refused = [str(item.get("name")) for item in used_tools
               if isinstance(item.get("result"), dict) and item["result"].get("blocked_by") in {"owner", "overseer"}]
    from agentoodle.jobs.service import PREVIOUS_RUN
    from agentoodle.orchestration import proof

    whole, goal = goal, goal.partition(PREVIOUS_RUN)[0].strip() or goal      # last run's report is no part of what is asked, and its numbers were taken for facts
    given = goal                                                        # everything the step was told: names in there are not made up
    if part:
        goal = part
    prompt = ((f"GOAL (this agent's own part; other agents do the rest of the job):\n{part[:3000]}\n\nWHAT IT WAS TOLD BESIDES (background, not its goal):\n{given[:2000]}"
               if part else f"GOAL (what the person asked):\n{goal[:3000]}") + f"\n\nAGENT'S FINAL ANSWER:\n{answer[:4000]}\n\n"
              f"TOOL EVIDENCE (what really happened, in order):\n{evidence(used_tools, **room(model), about=answer)}")
    if others:
        prompt += "\n\nDONE BY OTHER AGENTS OF THIS JOB (these calls ended well and count as evidence):\n" + "\n".join(
            f"- {o.get('name')}({json.dumps(o.get('arguments') or {}, ensure_ascii=False, default=str)[:160]})" for o in others[-40:])
    if handed and any(handed.values()):
        size = max(2500, room(model).get("total", 9000) // 2)
        prompt += ("\n\nHANDED TO IT BY EARLIER STEPS (it has all of this in front of it, and it is EVIDENCE like a tool result. Comparing, choosing, sorting or summing it up "
                   "is done in the answer itself and needs no tool call; never ask it to fetch or verify this again. Judge whether the answer does its part and fits this):\n" +
                   "\n\n".join(f"[{k}]\n{_short(v, max(1200, size // len(handed)))}" for k, v in handed.items() if v))
        from agentoodle.orchestration import handoff

        # Four of six right findings were taken for invented, because the list that lay before the reviewer was cut (2026-12-23).
        rows = {str(r["url"]): r for v in handed.values() for r in handoff.laid_out(v or "")}
        if there := handoff.named_in(answer, list(rows.values()))[:60]:
            prompt += "\n\nOF WHAT WAS HANDED TO IT, THE ANSWER NAMES THESE. They are really there:\n" + "\n".join(f"- {str(r.get('title') or '')[:120]} | {r['url']}" for r in there)
        prompt += "\nWhere it says [... more chars] something is cut off for you, not for the agent: that you do not see a thing there does not show that it is missing or invented."
    if files := proof.record_of_files(used_tools):
        prompt += ("\n\nWHAT IT SAVED, taken from the calls themselves (the file as it is now). An answer that says such a file is missing or could not be made is wrong, and so is one that "
                   f"calls a file finished that holds only a stand-in or something else than what was asked for:\n{files}")
    if part and rest:
        prompt += "\n\nTHE OTHER AGENTS OF THE JOB DO THIS, before or after it. None of it is a part of GOAL, and that it is not in the answer is never a fault:\n" + "\n".join(f"- {x[:200]}" for x in rest[:12])
    if not has_tools:
        prompt += ("\n\nIT WAS GIVEN NO TOOLS: its whole work is the answer it writes. What can be done by thinking and writing is done when it stands in the answer. Only a claim "
                   "that something outside was changed, looked up or saved is false. \"fix\" must not name a tool.")
    if refused:
        prompt += ("\n\nTHE OWNER REFUSED: " + ", ".join(dict.fromkeys(refused)) + ". Every part of the goal that needs a "
                   "refused action is \"cannot_be_done\" — the owner's decision, not the agent's failure. Never ask the agent "
                   "to retry it or reach it another way. If the answer reports the refusal honestly, those parts pass.")
    # Also reviewed: who was given no tool. It did nothing, but it can still claim that it did.
    import os
    think = os.environ.get("CRITIC_THINK", "false").lower() in {"1", "true", "yes"}
    try:
        # Thinking mode made each review take minutes on a local model (it ran after every agent); a structured
        # verdict without thinking takes seconds. CRITIC_THINK=true turns deep thinking back on (e.g. a GPU box).
        for short in ("", "\n\nKeep it short: at most 8 parts, at most 10 words of evidence each."):
            response = await ollama.chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt + short}],
                                         model=model, temperature=0.0, response_format=SCHEMA, think=think, max_tokens=1600)
            try:
                data = json.loads(response.get("content") or "{}")
                break
            except ValueError:          # it wrote on until the room was used up (3 of 14 reviews on 2026-12-23): once more, shorter
                if short:
                    raise
    except Exception as exc:  # noqa: BLE001 — a broken critic must not block the work, but must not vouch for it either
        return {"verdict": "unchecked", "problems": ["The independent check could not run"],         # why is in "error": as text here it was taken for a fault in the owner's code
                "fix": "", "error": str(exc)[:300], "parts": []}
    parts = [p for p in (data.get("parts") or []) if isinstance(p, dict)][:12]
    undone = [str(p.get("part") or "")[:200] for p in parts if str(p.get("status")) == "not_done"]
    if part and rest and str(data.get("verdict")).lower() == "revise" or undone and part and rest:
        blamed = [*undone, *(str(p)[:300] for p in data.get("problems") or [])]
        whose = dict(zip(blamed, await _whose(ollama, part, rest, blamed)))
        undone, data["problems"] = [u for u in undone if whose[u] != "others"], [p for p in data.get("problems") or [] if whose[str(p)[:300]] != "others"]
        if not undone and not data["problems"]:
            data["verdict"], data["fix"] = "pass", ""
    if refused and not await _claims_done(ollama, model, answer):
        # The owner said no: undone parts are the owner's decision. Sending the agent back would only push it to
        # look for another route, which the policy forbids. Revise only if the answer pretends the work was done.
        undone, data["verdict"] = [], "pass"
        data["problems"], data["fix"] = [], ""
    if not refused and not undone and str(data.get("verdict")).lower() != "revise":
        # Its "pass" is only believed when the parts are really there and no value differs from what the tools returned.
        from agentoodle.orchestration import handoff
        rows = {str(r["url"]): r for v in (handed or {}).values() for r in handoff.laid_out(v or "")}         # what it found itself is added by code: proof.all_found
        told = [u for u in used_tools if u.get("name") not in OWN_WORDS]
        try:
            gone, idle, wrong, over, short_of = await asyncio.gather(proof.left_out(ollama, model, goal, answer),
                                               proof.not_carried_out(ollama, model, goal, [*(others or []), *used_tools]),
                                               proof.contradicted(ollama, model, answer, evidence(told, **room(model), about=answer), "\n".join([given, *(handed or {}).values()])) if told else _none(),
                                               proof.passed_over(ollama, model, goal, answer, list(rows.values())) if rows else _none(),
                                               proof.falls_short(ollama, goal, granted, answer, [t for _, t in proof.saved_texts(used_tools).values()], handed or {}) if granted else _none())
        except Exception as exc:  # noqa: BLE001 - the verdict above stands
            logger.warning("proof of an answer not done: %s", type(exc).__name__)
            gone, idle, wrong, over, short_of = [], [], [], [], []
        over = [f"{str(r.get('title') or '')[:100]} ({r['url']})" for r in over]
        gone = await proof.not_only_read(ollama, gone, used_tools) if gone else gone
        idle = await proof.outside_the_answer(ollama, idle) if idle else idle
        if gone or idle or wrong or over or short_of:
            data["verdict"], data["problems"] = "revise", [*(f"No tool call did this: {i}" for i in idle), *(f"The answer leaves out: {g}" for g in gone),
                                                           *(f"Wrong value: {w}" for w in wrong), *(f"The person takes this for granted, and it is not so: {x}" for x in short_of),
                                                           *([f"{len(over)} things that were found and fit are neither in the answer nor is it said why not: {'; '.join(over)[:6000]}"] if over else [])]
            data["fix"] = (("Do what no tool call did yet, now, with the tool for it; when you have none, say plainly that it was not done. " if idle else "") +
                           ("Go through every one of the things named above: put it into the answer with its link, or say in a few words why it is left out. What was found about them stands in "
                            "your results or in what you were handed; they need no second look. " if over else "") +
                           "Write the whole answer again with this put right. Read again only what you need for it, and do not repeat actions that "
                           "are already done. If something cannot be found, say so and why.")
    from agentoodle.orchestration.proof import from_earlier, handed_on, other_page, outdated, real_places, rest_of_pages, saved_texts, strange_links, unseen, unshown_code, wants_earlier

    # What was saved is what the person keeps: it is checked like the answer (seen live: the answer was put right, and the file kept the module
    # that does not exist).
    saved = saved_texts(used_tools)
    texts = [real_places(answer, given, used_tools), *(t for _, t in saved.values())]      # a wrong folder is put right by code, nobody has to look it up

    def doubtful(looked: list[dict[str, Any]]) -> tuple[list[str], list[str], list[str]]:
        return (list(dict.fromkeys(x for t in texts for x in unseen(t, given, looked)))[:8],
                list(dict.fromkeys(x for t in texts for x in other_page(t, looked)))[:6],
                list(dict.fromkeys(x for t in texts for x in unshown_code(t, given, looked)))[:4])

    looked = used_tools
    made_up, elsewhere, examples = doubtful(looked)
    if (made_up or elsewhere or examples) and (more := await rest_of_pages(used_tools)):
        looked = [*used_tools, *more]
        made_up, elsewhere, examples = doubtful(looked)
    wrong_in = {p: len(used_tools) for p, (_, t) in saved.items() if unseen(t, given, looked) or other_page(t, looked)}
    late = [p for p, n in (owed or {}).items() if p in wrong_in and saved[p][0] <= n]        # what was looked up meanwhile and stands needs no new text
    denied = refused_files(used_tools)                      # the person said no to the new text: said with the answer, not asked for again
    left_as_is, late = [p for p in late if _tail(p) in denied], [p for p in late if _tail(p) not in denied]
    if (made_up or elsewhere or examples) and not again:                # asked about once; what then still stands is marked as remembered (from_memory_note)
        data["verdict"] = "revise"
        data["problems"] = [*(f"\"{x}\" stands on nothing you looked up" for x in made_up), *elsewhere,
                            *(f"The code example that begins \"{x}\" stands on no page you read, and you did not run it" for x in examples), *(data.get("problems") or [])]
        by_example = ("Code examples: put the one from the page in its place, copied as it stands there (the web tool with find: a word of it); when you wrote it yourself, run it if "
                      "you have a tool for that, or write above it that it is your own and was not run. ") if examples else ""
        data["fix"] = by_example + (("Look these up: give the web tool the page and these words (find: it searches the whole page at once), and correct what you wrote about them. Leave out what you "
                       "cannot find, and tell each finding under the page it stands on. A name you propose yourself needs no search: say that it is your proposal. ") if made_up or elsewhere else "") + str(data.get("fix") or "Then give the whole answer again.")
        if wrong_in:
            data["fix"] = f"It also stands in what you saved: {', '.join(wrong_in)}. Look it up first, then save the corrected text there again (same path, overwrite: true). " + data["fix"]
    if late:
        data["verdict"] = "revise"
        data["fix"] = "Save the corrected text at the same path now (overwrite: true): the file still has what you corrected in your answer. Then give the whole answer again."
    old = [f"\"{x}\" is from the previous run, not from what was looked up in this run" for x in outdated(answer, whole, [*handed_on(handed), *used_tools])]
    stale, nowhere = from_earlier(texts[0], whole, [*(others or []), *handed_on(handed), *used_tools])
    if stale and not await wants_earlier(ollama, given):
        old += [f"{x} is from an earlier job, not from this one" for x in stale]
    if nowhere and not again:
        data["verdict"] = "revise"
        data["problems"] = [*(f"No call of this job made or read the file {p}: say where it really is, or that there is none" for p in nowhere), *(data.get("problems") or [])]
    if handed and any(handed.values()) and (strange := strange_links(answer, [given, *handed.values(), *(json.dumps(u.get("result"), ensure_ascii=False, default=str) for u in used_tools)])):
        data["verdict"] = "revise"
        data["problems"] = [*(f"The link {u} stands in nothing you were handed or found" for u in strange), *(data.get("problems") or [])]
        data["fix"] = (str(data.get("fix") or "") + " Take out what these links stand for, or give the right link from what you were handed.").strip()
    if old:
        data["fix"] = "Put what this job itself was given or found in place of what is old. " + str(data.get("fix") or "Then give the whole answer again.")
    verdict = "revise" if (str(data.get("verdict")).lower() == "revise" or undone or old) else "pass"
    kept = [f"The saved file {p} still has the text from before the correction" for p in late]
    problems = [*old, *kept, *(str(p)[:400] for p in (data.get("problems") or []) if str(p).strip())][:8]
    problems += [f"Not done yet: {u}" for u in undone if not any(u[:40].lower() in p.lower() for p in problems)]
    return {"verdict": verdict, "problems": problems[:10], "old_values": [*old, *kept], "wrong_in": wrong_in if not again else {}, "left_as_is": left_as_is, "from_memory": made_up, "elsewhere": elsewhere, "own_examples": examples, "fix": str(data.get("fix") or "")[:800],
            "parts": [{k: str(p.get(k) or "")[:200] for k in ("part", "evidence", "status")} for p in parts]}


def _tail(path: str) -> str:
    return re.split(r"[\\/]", str(path))[-1].lower()


def refused_files(used_tools: list[dict[str, Any]]) -> set[str]:
    """Names of the files a person did not let the agent write."""
    from agentoodle.tools.gateway import what_is_written

    return {_tail(what_is_written(str(u["name"]), u.get("arguments") or {})[0]) for u in used_tools
            if u.get("name") in {"document_write", "workspace_write"} and isinstance(u.get("result"), dict) and u["result"].get("blocked_by")}


_CLAIMS = """ANSWER was written by an assistant that was not allowed to change anything. JSON "said_done": the exact words of ANSWER, copied, that say a
change WAS made: something saved, written, sent, deleted, installed, opened, typed or changed. What ANSWER says was refused, not done, only planned or only read is not listed. Usually []."""


async def _claims_done(ollama: Any, model: str, answer: str) -> bool:
    """The answer says it changed something, although nothing could be changed. Only words that really stand in it count."""
    from agentoodle.llm.judge import ask

    said = await ask(_CLAIMS, f"ANSWER:\n{(answer or '')[:4000]}", {"type": "object", "required": ["said_done"], "properties": {
        "said_done": {"type": "array", "maxItems": 5, "items": {"type": "string"}}}}, client=ollama, model=model)
    if said is None:                    # not judged: the verdict that was given stands
        return True
    text = " ".join((answer or "").split())
    return any(len(q := " ".join(str(x).split())) > 5 and q in text for x in said.get("said_done") or [])


def refused_parts(verdict: dict[str, Any] | None) -> list[str]:
    """When EVERY part of the goal could not be done (the owner refused it), those parts; else []. Such a step reported
    honestly (so it passes the check) but did none of its work: it is blocked, not succeeded."""
    parts = [p for p in ((verdict or {}).get("parts") or []) if isinstance(p, dict)]
    if not parts or any(str(p.get("status")) != "cannot_be_done" for p in parts):
        return []
    return [str(p.get("part") or "")[:200] for p in parts]


def unverified_items(result: dict[str, Any]) -> list[str]:
    """The parts of an answer the check could not confirm (or why it could not check at all)."""
    items = [*(result.get("old_values") or []), *(p.get("part") for p in result.get("parts") or [] if p.get("status") == "not_done")] or result.get("problems") or []
    return [str(i) for i in items if str(i).strip()][:6]


def unverified_note(result: dict[str, Any]) -> str:
    """Shown with an answer the check could not confirm after every retry: the person sees what is unproven."""
    items = unverified_items(result)
    if result.get("verdict") == "unchecked":
        return ("\n\n---\n**Not verified:** the independent check could not run, so nothing in this answer has been "
                "confirmed against the tool results.") if items else ""
    return ("\n\n---\n**Not confirmed by the independent check:** " + "; ".join(items)
            + ". Treat these parts as not done.") if items else ""


def from_memory_note(result: dict[str, Any] | None) -> str:
    """Names and addresses that stayed in the answer although nothing that was looked up shows them."""
    names, moved = (result or {}).get("from_memory") or [], (result or {}).get("elsewhere") or []
    return (("\n\n---\n*Not found in anything that was looked up, so from the model's memory: " + ", ".join(n if n.startswith("http") else f"`{n}`" for n in names) + ".*") if names else "") + (
        "\n\n---\n*Credited to the wrong page: " + "; ".join(moved) + ".*" if moved else "") + (
        "\n\n---\n*Code examples that stand on no page that was read and were not run: " + "; ".join(f"`{x}`" for x in own) + ".*" if (own := (result or {}).get("own_examples")) else "") + (
        "\n\n---\n*Still with the text from before the last correction (you did not allow the new one): " + ", ".join(kept) + ".*" if (kept := (result or {}).get("left_as_is")) else "")


_RESULT = """Several versions of one agent's answer to TASK follow. For each say "gives_result": true when it contains the result of the work itself, complete or in part (the list,
the comparison, the text, the finding, or what was done with its outcome, or a reasoned word that it cannot be done). False when it holds nothing but what the agent is about to do,
an announcement, or a tool call written out as text."""


async def best_of(ollama: Any, model: str | None, goal: str, versions: list[tuple[str, dict[str, Any]]]) -> tuple[int, bool]:
    """(which version to hand on when none was confirmed, whether it holds any result). The last one, unless it lost what an earlier one had."""
    from agentoodle.llm.judge import ask

    names = [f"v{i}" for i in range(len(versions))]
    said = await ask(_RESULT, f"TASK:\n{goal[:2000]}\n\n" + "\n\n".join(f"{n}:\n{_short(a, 3000)}" for n, (a, _) in zip(names, versions)), {
        "type": "object", "required": names, "properties": {n: {"type": "object", "required": ["gives_result"], "properties": {"gives_result": {"type": "boolean"}}} for n in names}},
        client=ollama, model=model, max_tokens=40 * len(names) + 60)
    holds = [isinstance((said or {}).get(n), dict) and said[n].get("gives_result") for n in names]
    if said is None or holds[-1] is not False:          # not judged: the last one, as it always was
        return len(versions) - 1, True
    return next(((i, True) for i in range(len(versions) - 1, -1, -1) if holds[i] is True), (len(versions) - 1, False))


def feedback(result: dict[str, Any], attempt: int, limit: int, has_tools: bool = True) -> str:
    items = "\n".join(f"- {p}" for p in result.get("problems") or [])
    if not has_tools:
        return (f"Independent review of your answer (attempt {attempt} of {limit}) found problems:\n{items}\n\n"
                f"What to do: {result.get('fix') or 'put the problems above right'}\n"
                "You have no tools in this step and need none: everything there is stands above. Write the whole answer again now, complete, with this put right. "
                "Do not announce anything and do not write a tool call. What cannot be known from what you were given, say so.")
    return (f"Independent review of your answer (attempt {attempt} of {limit}) found problems:\n{items}\n\n"
            f"What to do: {result.get('fix') or 'fix the problems above using your tools'}\n"
            "Continue the work with your tools now. Then give the final answer again, stating only what the tool results "
            "confirm. If something truly cannot be done, say exactly why and what is needed.")
