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


async def grade(system, user, schema, reply):
    urls = dict.fromkeys(u.rstrip(".,;:*") for u in re.findall(r"""https?://[^\s)>\]"'`]+""", reply))
    async with httpx.AsyncClient(timeout=25, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as client:
        pages = await asyncio.gather(*[page(client, u, reply) for u in urls if "localhost" not in u and "127.0.0.1" not in u])
    user += "\n\nTHE WEB PAGES THE REPLY NAMES, OPENED JUST NOW FOR YOU:\n" + ("\n\n".join(pages) or "(none named)")
    return await ask(system, user, schema, max_tokens=4000, think=True)


print("VERDICT" + json.dumps(asyncio.run(grade(*json.load(sys.stdin)))))
