"""A new tool from a description in the chat: written, checked, shown with its code, and after the person's yes tried once in the
sandbox. Only a tool whose trial works is registered. Agents propose tools the same way (tools/gateway.py tool_create)."""
from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from agentoodle.chatcaps.understand import Request
from agentoodle.llm.ollama import OllamaClient

_WRITE = """Write one small reusable tool in Python for what the person describes. JSON:
"name": lowercase_with_underscores, says what it does
"description": one sentence: what it does and what it returns
"code": complete source that defines run(...) with one named parameter per input, with type hints, and returns a number, text, list or dict. It calculates its
result; it raises ValueError with a clear message for input it cannot use. Only the standard library, pandas, numpy and openpyxl exist. Files only inside the working folder.
No sample calls, no printing.
"example": arguments for one trial run, as JSON text: the values the person named when there are any, else realistic ones
"already": which of TOOLS does exactly this, else "none\""""


def _orchestrator(db):
    from agentoodle.models import Agent

    return db.scalar(select(Agent).where(Agent.is_system.is_(True), Agent.status == "active").order_by(Agent.created_at))


async def create(db, r: Request) -> dict[str, Any] | None:
    from agentoodle.llm import progress
    from agentoodle.models import CustomTool
    from agentoodle.tools.custom import PREFIX, risk_notes
    from agentoodle.tools.gateway import tool_gateway

    owner = _orchestrator(db)
    if owner is None:
        return None
    progress.phase("Writing the tool")
    have = {t.name: t for t in db.scalars(select(CustomTool).where(CustomTool.status == "active"))}
    text = {"type": "string"}
    schema = {"type": "object", "properties": {"name": text, "description": text, "code": text, "example": text, "already": {"type": "string", "enum": ["none", *have]}},
              "required": ["name", "description", "code", "example", "already"], "additionalProperties": False}
    system = _WRITE + "\nTOOLS:\n" + ("\n".join(f"- {n}: {t.description[:160]}" for n, t in have.items()) or "- none") + "\nJSON only."
    note = ""
    for _ in range(3):
        reply = await OllamaClient().chat([{"role": "system", "content": system + note}, *r.history[-4:], {"role": "user", "content": r.text}],
                                          model=r.model, temperature=0.1, response_format=schema, max_tokens=2500)
        got = json.loads(reply.get("content") or "{}")
        known = have.get(str(got.get("already") or ""))
        if known is not None:
            return {"kind": "answer", "message": f"There is already a tool for this: **{PREFIX + known.name}** ({known.description}) It is ready to use."}
        try:
            example = json.loads(got.get("example") or "{}")
            made = await tool_gateway._tool_create({"name": got.get("name"), "description": got.get("description"), "code": got.get("code"), "example": example,
                                                    "_caller_agent_id": str(owner.id)})
        except ValueError as exc:
            made = {"ok": False, "error": f"example is not JSON: {exc}"}
        if made.get("ok"):
            break
        note = f"\nA first version was refused: {made.get('error')}"
    else:
        return {"kind": "answer", "message": f"I could not write this tool: {made.get('error')}. Nothing was added."}
    name = made["tool"]
    tool = db.scalar(select(CustomTool).where(CustomTool.name == name[len(PREFIX):]))
    risks = risk_notes(tool.code)
    given = ", ".join(f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in example.items()) or "no arguments"
    question = f"Add the tool {name}? It is first tried once in the sandbox with {given[:300]}."
    return {"kind": "confirm", "message": f"I wrote the tool **{name}**: {tool.description}\n\n```python\n{tool.code.strip()}\n```\n\n"
                                          + (f"Please note: this code {', '.join(risks)}.\n\n" if risks else "") + f"Nothing has run yet. {question}",
            "confirm": {"question": question, "action": "add_tool", "tool_id": str(tool.id), "example": example, "name": name, "yes": "Add the tool", "no": "Do not add it"}}


async def confirmed(db, r: Request) -> dict[str, Any] | None:
    from agentoodle.models import CustomTool
    from agentoodle.plugins.service import grant_tools
    from agentoodle.services.audit import record_audit
    from agentoodle.services.execution_events import add_execution_event
    from agentoodle.tools.custom import PREFIX, execute
    from agentoodle.tools.gateway import tool_gateway

    ask = r.asked or {}
    tool = db.get(CustomTool, uuid.UUID(str(ask["tool_id"])))
    if tool is None or tool.status != "pending_review":
        return {"kind": "answer", "message": f"**{ask.get('name')}** is no longer waiting for a decision" + (f"; it is {tool.status}." if tool else ".")}
    name = PREFIX + tool.name

    def decided(status: str, event: str, said: str) -> None:
        tool.status, tool.reviewed_by, tool.reviewed_at = status, "local-user", datetime.now(timezone.utc)
        record_audit(db, f"custom_tool.{event}", "custom_tool", str(tool.id), {"name": name, "via": "chat"}, actor_type="user", actor_id="local-user")
        add_execution_event(db, f"tool.{event}", said, details={"tool": name})
        db.commit()

    if not r.confirms:
        decided("rejected", "rejected", f"New tool {name} was not added")
        return {"kind": "answer", "message": f"Fine, **{name}** is not added."}
    trial = await asyncio.to_thread(execute, tool.code, ask.get("example") or {}, min(int(tool.timeout_seconds or 60), 60))
    if not trial.get("ok"):
        why = str(trial.get("error") or ((trial.get("stderr") or "").strip().splitlines() or ["no result"])[-1])[:400]
        decided("disabled", "trial_failed", f"New tool {name} failed its trial run, so it stays off: {why}")
        return {"kind": "answer", "message": f"**{name}** did not pass its trial run, so it stays off: {why}\n\nTell me what to change and I write it again."}
    decided("active", "approved", f"New tool {name} passed its trial run and is ready")
    owner = _orchestrator(db)
    if owner is not None:
        grant_tools(db, owner, [name], "local-user", {"custom_tool_id": str(tool.id), "via": "chat"})
        db.commit()
    tool_gateway.refresh_custom_tools(db)
    result = trial.get("result")
    shown = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
    given = ", ".join(f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in (ask.get("example") or {}).items())
    return {"kind": "answer", "message": f"**{name}** is ready for you and your agents.\n\nTrial run" + (f" with {given}" if given else "") + f": **{shown[:1500]}**"}
