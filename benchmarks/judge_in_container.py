"""Runs inside the agentoodle-api container (run_1000.py passes this text to `python -c`): the platform's own main model grades one reply, with the web pages
the reply names opened next to it. A figure that stands word for word on its page had been called invented (2026-12-25)."""
import asyncio
import html
import json
import re
import sys

import httpx

from agentoodle.llm.judge import ask
from agentoodle.web.service import relevant


async def page(client, url, reply):
    try:
        r = await client.get(url)
        raw = r.text if "text" in r.headers.get("content-type", "") else ""
        text = html.unescape(re.sub(r"[ \t]+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"(?s)<(script|style).*?</\1>", " ", raw))))
        said = f" Passages that speak about the reply:\n{relevant(text, reply, 6000)}" if r.status_code == 200 and text else ""
        return f"[{url}] opens with {r.status_code}.{said}"
    except Exception as exc:  # noqa: BLE001
        return f"[{url}] did not open for the grader ({type(exc).__name__})"


def record(job, reply):
    """What the platform wrote down while the agent worked: each call and what really came back. Right answers had been called invented because the grader saw only the words of the agent."""
    from sqlalchemy import select

    from agentoodle.db import SessionLocal
    from agentoodle.models import ExecutionEvent
    from agentoodle.orchestration import shelf

    with SessionLocal() as db:
        rows = list(db.execute(select(ExecutionEvent.event_type, ExecutionEvent.message, ExecutionEvent.details).where(
            ExecutionEvent.task_id == job, ExecutionEvent.event_type.in_(("tool.completed", "tool.failed", "agent.started", "agent.completed", "agent.failed", "llm.response"))).order_by(ExecutionEvent.created_at)))
    room = max(1200, 120000 // max(1, sum(kind != "llm.response" for kind, _, _ in rows)))

    def whole_or_part(text, ref):
        whole = (shelf.whole(job, ref) if ref else "") or text
        return whole if len(whole) <= room else f"({len(whole)} characters; the passages that speak about the reply)\n{relevant(whole, reply, room)}"

    out, said = [], {}
    for kind, message, d in rows:
        who = f"[{d['by']}] " if d.get("by") else ""
        if kind == "llm.response":                      # what a helper said last is its report
            said[d.get("by")] = (str(d.get("assistant_text_preview") or ""), d.get("said_ref"))
        elif kind == "agent.started":                   # helpers that had really worked were called invented: the grader had never seen them (2026-12-26)
            out.append(f"{who}started a helper: {message}. Its task:\n{d.get('task')}")
        elif kind.startswith("agent."):
            text, ref = said.get(message.rsplit(" is done", 1)[0].rsplit(" failed", 1)[0], ("", None))
            out.append(f"A helper ended: {message}. Its report:\n{whole_or_part(text or str(d.get('output_preview') or ''), ref)}")
        else:
            out.append(f"{who}{d.get('tool')} {json.dumps(d.get('arguments'), ensure_ascii=False, default=str)[:1500]}\n=> {whole_or_part(str(d.get('result_preview') or ''), d.get('result_ref'))}")
    return "\n\n".join(out)


async def grade(system, user, schema, reply, job=None):
    urls = dict.fromkeys(u.rstrip(".,;:*") for u in re.findall(r"""https?://[^\s)>\]"'`]+""", reply))
    async with httpx.AsyncClient(timeout=25, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as client:
        pages = await asyncio.gather(*[page(client, u, reply) for u in urls if "localhost" not in u and "127.0.0.1" not in u])
    user += "\n\nTHE WEB PAGES THE REPLY NAMES, OPENED JUST NOW FOR YOU:\n" + ("\n\n".join(pages) or "(none named)")
    if job:
        user += "\n\nTHE PLATFORM'S OWN RECORD OF THE WORK (each call of a tool and what it really brought back, the helpers it started and what they reported):\n" + (record(job, reply) or "(no tool was used)")
    return await ask(system, user, schema, max_tokens=4000, think=True)


print("VERDICT" + json.dumps(asyncio.run(grade(*json.load(sys.stdin)))))
