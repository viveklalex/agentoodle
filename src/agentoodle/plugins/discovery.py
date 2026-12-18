"""Discover MCP servers and skills from public directories (bug-log #5).

MCP servers: the official MCP Registry (registry.modelcontextprotocol.io, a public search API) and the community list
behind mcpservers.org (github.com/wong2/awesome-mcp-servers). mcpservers.org itself blocks automated clients with a bot
check, so it is not scraped. Skills: github.com/sickn33/agentic-awesome-skills (SKILL.md files).

Only the search words go out; never personal data. Nothing is installed here: results are suggestions; installing a
server or importing a skill is a separate step the person approves (secrets are typed by the person).
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import httpx

UA = {"User-Agent": "agentoodle-discovery/1.0"}
REGISTRY = "https://registry.modelcontextprotocol.io/v0/servers"
AWESOME = "https://raw.githubusercontent.com/wong2/awesome-mcp-servers/main/README.md"
SKILLS_REPO = "sickn33/agentic-awesome-skills"
_cache: dict[str, tuple[float, Any]] = {}
_DAY = 86400
_STOP = {"a", "an", "the", "for", "to", "of", "and", "or", "with", "mcp", "server", "servers", "tool", "tools", "skill", "skills", "in", "on"}


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in _STOP and len(w) > 1]


def _compounds(query: str) -> list[str]:
    """Joined forms of names people write in parts: "open-meteo" / "open meteo" -> "openmeteo"."""
    raw = re.findall(r"[a-z0-9]+(?:[-_.][a-z0-9]+)+", (query or "").lower())
    out = [re.sub(r"[-_.]", "", r) for r in raw]
    words = _words(query)
    out += [a + b for a, b in zip(words, words[1:])]
    return list(dict.fromkeys(c for c in out if len(c) > 4))


def _flat(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _score(words: list[str], name: str, text: str, compounds: list[str] | None = None) -> int:
    """Whole-word matches (so "open" does not match "OpenAI"), name matches count more, an exact joined-name match
    ("Open-Meteo" for "open meteo") counts most; results matching more of the query's words rank higher."""
    name_l, text_l = (name or "").lower(), (text or "").lower()
    score = 0
    for w in words:
        pat = rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])"
        score += 3 if re.search(pat, name_l) else 1 if re.search(pat, text_l) else 0
    for c in compounds or []:
        if c in _flat(name):
            score += 10
        elif c in _flat(text):
            score += 4
    return score


async def _cached(key: str, loader, ttl: int = _DAY):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    value = await loader()
    _cache[key] = (time.time(), value)
    return value


# ------------------------------------------------------------------ MCP servers
def _how_it_runs(server: dict[str, Any]) -> dict[str, Any]:
    """Install config Agentoodle can use (/plugins/custom), plus what the person must provide."""
    needs: list[dict[str, Any]] = []
    for remote in server.get("remotes") or []:
        if str(remote.get("url", "")).startswith("http"):
            for h in remote.get("headers") or []:
                needs.append({"name": h.get("name"), "secret": bool(h.get("isSecret")), "description": h.get("description", "")})
            return {"transport": "http", "url": remote["url"], "runs": "remote (hosted by the provider)", "needs": needs}
    for pkg in server.get("packages") or []:
        reg, ident = pkg.get("registryType") or pkg.get("registry_type"), pkg.get("identifier") or pkg.get("name")
        for env in pkg.get("environmentVariables") or pkg.get("environment_variables") or []:
            needs.append({"name": env.get("name"), "secret": bool(env.get("isSecret")), "description": env.get("description", "")})
        if reg == "npm" and ident:
            return {"transport": "stdio", "command": "npx", "args": ["-y", ident], "runs": "locally with Node.js (npx)", "needs": needs}
        if reg == "pypi" and ident:
            return {"transport": "stdio", "command": "uvx", "args": [ident], "runs": "locally with Python (uvx)", "needs": needs}
        if reg == "oci" and ident:
            return {"transport": "stdio", "command": "docker", "args": ["run", "-i", "--rm", ident], "runs": "locally in Docker", "needs": needs}
    return {"transport": None, "runs": "see the project page", "needs": needs}


async def search_mcp(query: str, limit: int = 8) -> dict[str, Any]:
    words = _words(query)
    compounds = _compounds(query)
    results, errors = [], []
    async with httpx.AsyncClient(timeout=25, headers=UA, follow_redirects=True) as client:
        async def registry():
            # The registry matches the search text as one substring of the name: ask once per term — joined names
            # first ("openmeteo"), then the most specific (longest) words.
            terms = list(dict.fromkeys([*compounds, *sorted(words, key=len, reverse=True)]))[:4] or [query]
            out = []
            for term in terms:
                r = await client.get(REGISTRY, params={"search": term, "limit": 30})
                r.raise_for_status()
                out += r.json().get("servers") or []
            return out

        async def awesome():
            r = await client.get(AWESOME)
            r.raise_for_status()
            items = []
            for name, url, desc in re.findall(r"^\s*[-*]\s+\*\*\[([^\]]+)\]\((https?://[^)]+)\)\*\*\s*[-–—:]\s*(.+)$", r.text, flags=re.M):
                items.append({"name": name, "url": url, "description": re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", desc).strip()})
            return items

        reg, awe = await asyncio.gather(registry(), _cached("awesome", awesome), return_exceptions=True)
    seen = set()
    if isinstance(reg, Exception):
        errors.append(f"MCP Registry: {str(reg)[:120]}")
    else:
        for item in reg:
            s = item.get("server") or item
            meta = ((item.get("_meta") or {}).get("io.modelcontextprotocol.registry/official") or {})
            if meta.get("isLatest") is False or s.get("name") in seen:
                continue
            seen.add(s.get("name"))
            score = _score(words, f"{s.get('name', '')} {s.get('title', '')}", s.get("description", ""), compounds)
            if words and score == 0:
                continue
            results.append({"source": "MCP Registry", "id": s.get("name"), "name": s.get("title") or s.get("name"),
                            "description": s.get("description", ""), "url": s.get("websiteUrl") or (s.get("repository") or {}).get("url"),
                            "version": s.get("version"), "install": _how_it_runs(s), "score": score + 1})
    if isinstance(awe, Exception):
        errors.append(f"awesome-mcp-servers list: {str(awe)[:120]}")
    else:
        for item in awe:
            score = _score(words, item["name"], item["description"], compounds)
            if score and item["name"].lower() not in {str(r["name"]).lower() for r in results}:
                results.append({"source": "mcpservers.org list (awesome-mcp-servers)", "id": item["url"], "name": item["name"],
                                "description": item["description"], "url": item["url"],
                                "install": {"transport": None, "runs": "see the project page (README has the command)", "needs": []},
                                "score": score})
    results.sort(key=lambda r: r["score"], reverse=True)
    return {"ok": bool(results), "query": query, "results": results[: max(1, min(limit, 20))], "errors": errors,
            "note": "Suggestions only. Installing one is a separate step the person approves; secrets are entered by the person."}


# ------------------------------------------------------------------ skills
async def _skill_index() -> list[dict[str, str]]:
    async def load():
        async with httpx.AsyncClient(timeout=40, headers=UA, follow_redirects=True) as client:
            r = await client.get(f"https://api.github.com/repos/{SKILLS_REPO}/git/trees/main", params={"recursive": "1"})
            r.raise_for_status()
            out, seen = [], set()
            for node in r.json().get("tree") or []:
                path = node.get("path", "")
                if not path.endswith("/SKILL.md"):
                    continue
                name = path.split("/")[-2]
                if name in seen:
                    continue
                seen.add(name)
                out.append({"name": name, "path": path})
            return out
    return await _cached("skills_index", load)


async def fetch_skill(path: str) -> str:
    if not re.fullmatch(r"[\w./-]+/SKILL\.md", path or "") or ".." in path:
        raise ValueError("Not a skill path from the directory")
    async with httpx.AsyncClient(timeout=25, headers=UA, follow_redirects=True) as client:
        r = await client.get(f"https://raw.githubusercontent.com/{SKILLS_REPO}/main/{path}")
        r.raise_for_status()
        return r.text


async def search_skills(query: str, limit: int = 8) -> dict[str, Any]:
    words = _words(query)
    try:
        index = await _skill_index()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "query": query, "results": [], "error": f"Skill directory unavailable: {str(exc)[:160]}"}
    ranked = sorted(((_score(words, s["name"].replace("-", " "), s["path"].replace("-", " ")), s) for s in index),
                    key=lambda x: x[0], reverse=True)
    top = [s for score, s in ranked if score > 0][: max(1, min(limit, 15))]

    async def describe(s):
        try:
            text = await fetch_skill(s["path"])
            m = re.search(r"^description:\s*(.+)$", text, flags=re.M)
            return {**s, "description": (m.group(1).strip().strip("\"'") if m else text[:200])[:400]}
        except Exception:  # noqa: BLE001
            return {**s, "description": ""}

    results = await asyncio.gather(*(describe(s) for s in top))
    return {"ok": bool(results), "query": query, "results": list(results), "source": f"github.com/{SKILLS_REPO}",
            "note": "Import one into Skills (the person approves); it is then available to agents it is granted to."}
