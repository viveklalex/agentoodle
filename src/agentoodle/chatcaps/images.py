"""Pictures: made or edited by the image model chosen on the Models page (any OpenAI-compatible images endpoint).
Without one, the main model draws a simple vector illustration (SVG) and the reply says so."""
from __future__ import annotations

import base64
import re
import time
import uuid
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote
from xml.etree import ElementTree

import httpx

from agentoodle.chatcaps.understand import Request
from agentoodle.llm.ollama import OllamaClient

_PICTURE = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
_SVG = "http://www.w3.org/2000/svg"
_DRAWN = {"svg", "g", "defs", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text", "tspan", "linearGradient", "radialGradient",
          "stop", "clipPath", "mask", "pattern", "filter", "feGaussianBlur", "feOffset", "feMerge", "feMergeNode", "feBlend", "feColorMatrix", "title", "desc", "use"}


def _save(data: bytes, suffix: str, title: str) -> dict[str, Any]:
    from agentoodle.api.routes.chat import _workspace_root

    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48] or "picture"
    folder = _workspace_root() / "outputs" / "images"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{date.today().isoformat()}-{slug}-{uuid.uuid4().hex[:6]}{suffix}"
    (folder / name).write_bytes(data)
    rel = f"outputs/images/{name}"
    return {"name": name, "path": rel, "url": "/api/v1/deliveries/files?path=" + quote(rel)}


def clean_svg(text: str) -> str | None:
    """The drawing with only shapes, colours and text in it (no scripts, no links, no outside files), or None."""
    found = re.search(r"<svg\b.*?</svg>", text or "", re.S | re.I)
    if not found or re.search(r"<!DOCTYPE|<!ENTITY", text, re.I):
        return None
    raw = found.group(0)
    if "xmlns=" not in raw.split(">", 1)[0]:
        raw = raw.replace("<svg", f'<svg xmlns="{_SVG}"', 1)
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError:
        return None
    tag = lambda e: str(e.tag).rsplit("}", 1)[-1]  # noqa: E731
    for parent in list(root.iter()):
        for child in list(parent):
            if tag(child) not in _DRAWN:
                parent.remove(child)
        for key, value in list(parent.attrib.items()):
            name = key.rsplit("}", 1)[-1].lower()
            if name.startswith("on") or (name == "href" and not value.startswith("#")) or re.search(r"url\(\s*['\"]?(?!#)|javascript:|@import", value, re.I):
                del parent.attrib[key]
    if not root.get("viewBox"):
        size = [re.match(r"[\d.]+", root.get(k) or "") for k in ("width", "height")]
        root.set("viewBox", f"0 0 {size[0].group(0)} {size[1].group(0)}" if all(size) else "0 0 800 600")
    root.attrib.pop("width", None)
    root.attrib.pop("height", None)
    if sum(1 for e in root.iter() if tag(e) in {"path", "rect", "circle", "ellipse", "polygon", "polyline", "line", "text"}) < 3:
        return None
    ElementTree.register_namespace("", _SVG)
    return ElementTree.tostring(root, encoding="unicode")


async def _from_model(target, prompt: str, source: Path | None) -> bytes:
    """One picture from the registry's image model (OpenAI images API: generations, or edits when there is a source picture)."""
    from agentoodle.llm import registry

    await registry.take(target)
    async with httpx.AsyncClient(timeout=httpx.Timeout(180, connect=15)) as c:
        if source is None:
            r = await c.post(target.url("images/generations"), headers=target.headers(), json={"model": target.model, "prompt": prompt, "n": 1, **target.extra})
        else:
            r = await c.post(target.url("images/edits"), headers=target.headers(), data={"model": target.model, "prompt": prompt, "n": "1"},
                             files={"image": (source.name, source.read_bytes(), _PICTURE[source.suffix.lower()])})
        r.raise_for_status()
        item = (r.json().get("data") or [{}])[0]
        if item.get("b64_json"):
            return base64.b64decode(item["b64_json"])
        got = await c.get(item["url"])
        got.raise_for_status()
        return got.content


async def show(db, r: Request) -> dict[str, Any] | None:
    from agentoodle.api.routes.chat import _workspace_root
    from agentoodle.llm import progress, registry

    started = time.perf_counter()
    source = next((Path(_workspace_root()) / a.rel_path for a in r.attachments if Path(a.rel_path).suffix.lower() in _PICTURE), None)
    target = registry.role_target("image")
    title = " ".join(re.findall(r"\w+", r.text)[:9])
    if target is not None:
        progress.phase("Editing the picture" if source else "Making the picture")
        try:
            data = await _from_model(target, r.text, source)
        except Exception as exc:  # noqa: BLE001
            why = exc.response.text[:200] if isinstance(exc, httpx.HTTPStatusError) else str(exc)[:200]
            return {"kind": "answer", "message": f"The image model **{target.model}** ({target.provider}) did not deliver a picture: {why or type(exc).__name__}. "
                                                 "You can choose another one on the Models page (role “image”)."}
        file = _save(data, ".png" if data[:4] == b"\x89PNG" else ".webp" if data[8:12] == b"WEBP" else ".jpg", title)
        return {"kind": "image", "message": f"Here is the {'edited ' if source else ''}picture, made by {target.model}.",
                "image": {**file, "by": f"{target.provider} · {target.model}", "latency_ms": round((time.perf_counter() - started) * 1000)}}
    if source is not None:
        return None                                           # cropping, resizing, colours...: a job does that with its image tools
    progress.phase("Drawing it")
    system = ("You are an illustrator who draws in SVG. Draw what the person asks for as one complete <svg viewBox=\"0 0 800 600\"> of 25 to 60 well placed "
              "shapes: background first, then the main subject large and recognisable from its typical parts, then light, shadow and small details. "
              "Harmonious colours, gradients for sky, water and light. Only shapes, gradients and text; no scripts, no images, no links. Reply with the SVG only.")
    note = ""
    for _ in range(2):
        reply = await OllamaClient().chat([{"role": "system", "content": system + note}, *r.history[-2:], {"role": "user", "content": r.text}],
                                          model=r.model, temperature=0.4, max_tokens=6000)
        svg = clean_svg(reply.get("content") or "")
        if svg:
            file = _save(svg.encode("utf-8"), ".svg", title)
            return {"kind": "image", "message": "No image model is connected, so I **drew this as a simple vector illustration** myself. For photo-like or "
                                                "detailed pictures, add an image model on the Models page (role “image”); chat then uses it by itself.",
                    "image": {**file, "by": "vector drawing by the main model", "latency_ms": round((time.perf_counter() - started) * 1000)}}
        note = "\nThe first try was not a complete, valid <svg>. Keep it shorter and close every tag."
    return {"kind": "answer", "message": "No image model is connected and my own drawing did not work out. Add an image model on the Models page (role “image”)."}
