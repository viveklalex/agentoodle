"""Pictures: made or edited by the image model chosen on the Models page (any OpenAI-compatible images endpoint). There is no such tool while none is chosen."""
from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Any

import httpx

_PICTURE = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


SPEC = {"type": "function", "function": {
    "name": "picture",
    "description": ("A photo-like or painted picture, made or changed by the image model the person chose. Say in `what` all that is to be seen in it. For a picture that is to be changed name it in `source`; "
                    "it has to lie in the folder for the person's things. Charts, diagrams and simple drawings are made with show or code."),
    "parameters": {"type": "object", "properties": {"what": {"type": "string"}, "name": {"type": "string", "description": "file name without ending"}, "source": {"type": "string"}}, "required": ["what", "name"]}}}


def there() -> bool:
    from agentoodle.llm import registry

    return registry.role_target("image") is not None


async def make(args: dict[str, Any], folder: Path, theirs: str) -> dict[str, Any]:
    """`folder` is where the person's own folder `theirs` lies for the platform."""
    from agentoodle.llm import registry

    target, source = registry.role_target("image"), None
    if target is None:
        return {"ok": False, "error": "No image model is chosen on the Models page."}
    if said := str(args.get("source") or "").strip():
        inside, home = said.replace("\\", "/"), theirs.replace("\\", "/").rstrip("/") + "/"
        source = (folder / inside[len(home):]).resolve() if inside.lower().startswith(home.lower()) else None
        if source is None or folder.resolve() not in source.parents or not source.is_file() or source.suffix.lower() not in _PICTURE:
            return {"ok": False, "error": f"{said} is not a png, jpg or webp picture in {theirs}. Copy it there first."}
    try:
        data = await _from_model(target, str(args.get("what") or ""), source)
    except httpx.HTTPStatusError as exc:
        return {"ok": False, "error": f"The image model {target.model} refused: {exc.response.text}"}
    ending = ".png" if data[:4] == b"\x89PNG" else ".webp" if data[8:12] == b"WEBP" else ".jpg"
    name = re.sub(r'[\\/:*?"<>|]+', " ", str(args.get("name") or "picture")).strip() or "picture"
    place, n = folder / f"{name}{ending}", 2
    while place.exists():                                      # nothing of the person's is written over
        place, n = folder / f"{name} {n}{ending}", n + 1
    folder.mkdir(parents=True, exist_ok=True)
    place.write_bytes(data)
    sep = "\\" if "\\" in theirs else "/"
    return {"ok": True, "path_on_computer": theirs.rstrip("\\/") + sep + place.name, "made_by": target.model}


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
