"""The speech models of this computer: which there are, which one reads what is said, and fetching and deleting them.
Runs in the desktop helper, because that is where they lie. They come from Hugging Face, each file is compared with the checksum given there, and a folder gets its name only when it is whole."""
from __future__ import annotations

import fnmatch
import hashlib
import json
import logging
import os
import re
import shutil
import threading
from pathlib import Path
from typing import Any

from agentoodle.voice.host import DATA, MODELS, NEEDS, _note

logger = logging.getLogger("agentoodle.voice.store")
HUB, ROOM = "https://huggingface.co", 1_000_000_000                 # bytes that stay free on the disk beside a model
WHISPER = ["*.json", "vocabulary.*", "model.bin", "README.md", "LICENSE*"]
# What Agentoodle was built and measured with. `hearing`: reads the whole sentence, one of them is chosen; of the other jobs there is one each, and nothing works without it.
KNOWN: dict[str, dict[str, Any]] = {
    "whisper-turbo": {"name": "Whisper large v3 turbo", "job": "hearing", "about": "Most accurate, also with Indian English and Hindi. Needs an NVIDIA card with about 1 GB free.", "languages": "99 languages", "license": "MIT",
                      "repo": "Zoont/faster-whisper-large-v3-turbo-int8-ct2", "sha": "846f74797293e5f605d509a6ab5395a1f2f2874e", "files": WHISPER, "bytes": 817_889_000},
    "whisper-base.en": {"name": "Whisper base", "job": "hearing", "about": "Small, runs on any processor. Steps in when the larger one cannot run.", "languages": "English", "license": "MIT",
                        "repo": "Systran/faster-whisper-base.en", "sha": "3d3d5dee26484f91867d81cb899cfcf72b96be6c", "files": WHISPER, "bytes": 147_771_000, "needed": True},
    "zipformer-en": {"name": "Zipformer", "job": "writing along", "about": "Writes while you speak, hears the name, notices when you break in.", "languages": "English", "license": "Apache 2.0",
                     "repo": "csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26", "sha": "672fbf1b30579d6585301139bb363f42a0ad4a24", "files": ["*-chunk-16-left-128.int8.onnx", "tokens.txt", "README.md"], "bytes": 72_655_000, "needed": True},
    "silero": {"name": "Silero", "job": "noticing speech", "about": "Tells speech from noise.", "languages": "any", "license": "MIT",
               "repo": "onnx-community/silero-vad", "sha": "e71cae966052b992a7eca6b17738916ce0eca4ec", "files": ["onnx/model.onnx", "LICENSE", "README.md"], "bytes": 2_244_000, "needed": True},
    "kokoro": {"name": "Kokoro", "job": "speaking", "about": "All voices, 54 of them, and every mix. Who sounds how is chosen in Profile and at each agent.", "languages": "English, Hindi", "license": "Apache 2.0",
               "repo": "csukuangfj/kokoro-int8-multi-lang-v1_0", "sha": "d384ef19c482b7ada4a247f3441a652c9c3a7c87",
               "files": ["model.int8.onnx", "voices.bin", "tokens.txt", "lexicon-gb-en.txt", "lexicon-us-en.txt", "espeak-ng-data/*", "LICENSE", "README.md"], "bytes": 160_000_000, "needed": True},
}
HEART = {"hearing": "model.bin", **{k: NEEDS[w].split("/", 1)[1] for k, w in (("writing along", "hearing along"), ("noticing speech", "noticing speech"), ("speaking", "speaking"))}}     # without this file a folder is no model
_doing: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()


def _key(repo: str) -> str:
    return next((k for k, m in KNOWN.items() if m["repo"].lower() == repo.lower()), repo.replace("/", "--"))


def chosen() -> str:
    """Which one reads the sentences. Nobody chose: the most accurate one that is here."""
    want = str(_note().get("hears_with") or "")
    return want if want and (MODELS / want / "model.bin").is_file() else next((k for k, m in KNOWN.items() if m["job"] == "hearing" and (MODELS / k / "model.bin").is_file()), "")


def _about(key: str) -> dict[str, Any]:
    if key in KNOWN:
        return KNOWN[key]
    try:
        return json.loads((MODELS / key / "source.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"name": key, "job": "hearing", "about": "Put here by hand.", "languages": "", "license": "", "repo": ""}


def _hub(path: str, **asked: Any) -> Any:
    import httpx

    got = httpx.get(f"{HUB}/api/{path}", params=asked, timeout=20, follow_redirects=True)
    got.raise_for_status()
    return got.json()


def every() -> dict[str, Any]:
    """What the page shows."""
    found = [p.name for p in MODELS.iterdir() if p.is_dir() and not p.name.endswith(".part") and (p / "model.bin").is_file()] if MODELS.is_dir() else []
    uses, out = chosen(), []
    for key in dict.fromkeys([*KNOWN, *sorted(found), *_doing]):
        m, folder, doing = _about(key) if key in KNOWN or key in found else _doing[key]["about"], MODELS / key, _doing.get(key)
        here = (folder / HEART[m["job"]]).is_file()
        if key not in KNOWN and not here and doing and doing.get("over"):
            continue
        out.append({**{k: m.get(k, "") for k in ("name", "job", "about", "languages", "license", "repo")}, "key": key, "here": here, "needed": bool(m.get("needed")), "uses": here and (m["job"] != "hearing" or key == uses),
                    "bytes": sum(f.stat().st_size for f in folder.rglob("*") if f.is_file()) if here else int(m.get("bytes") or 0), "doing": {k: doing[k] for k in ("done", "of", "error", "over")} if doing else None})
    try:
        runs = json.loads((DATA / "voice-hearing.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        runs = {}
    return {"ok": True, "models": out, "runs": runs, "free": shutil.disk_usage(DATA if DATA.is_dir() else Path.home()).free}


def _files(repo: str, sha: str, wanted: list[str]) -> list[dict[str, Any]]:
    out = []
    for f in _hub(f"models/{repo}/tree/{sha}", recursive="true"):
        path = str(f.get("path") or "")
        if f.get("type") != "file" or not any(fnmatch.fnmatch(path, w) for w in wanted):
            continue
        if path.startswith("/") or "\\" in path or ":" in path or ".." in path.split("/"):
            raise ValueError(f"The file name {path} leads out of the folder.")
        out.append({"path": path, "size": int(f.get("size") or 0), "sha256": (f.get("lfs") or {}).get("oid") or ""})
    return out


def find(words: str) -> dict[str, Any]:
    """Other recognizers on Hugging Face that run here as they are: Whisper in the form of CTranslate2."""
    from concurrent.futures import ThreadPoolExecutor

    words = words.strip()
    given = re.fullmatch(r"(?:https://huggingface\.co/)?([\w.-]+/[\w.-]+)/?", words)
    some = [_hub(f"models/{given[1]}")] if given else _hub("models", search=words or "whisper", filter="ctranslate2", sort="downloads", limit=12)

    def size(m: dict[str, Any]) -> dict[str, Any] | None:
        try:
            sha = m.get("sha") or _hub(f"models/{m['id']}")["sha"]
            files = _files(m["id"], sha, WHISPER)
        except Exception:  # noqa: BLE001 - closed to us, or gone
            return None
        tags, kind = [str(t) for t in m.get("tags") or []], {f["path"] for f in files}
        if not {"model.bin", "config.json"} <= kind:
            return None
        spoken = [t for t in tags if re.fullmatch(r"[a-z]{2}", t)]
        return {"repo": m["id"], "sha": sha, "bytes": sum(f["size"] for f in files), "license": next((t[8:] for t in tags if t.startswith("license:")), "not stated"), "downloads": int(m.get("downloads") or 0),
                "languages": f"{len(spoken)} languages" if len(spoken) > 6 else ", ".join(spoken), "here": (MODELS / _key(m["id"]) / "model.bin").is_file()}
    with ThreadPoolExecutor(6) as many:
        found = [m for m in many.map(size, some) if m]
    return {"ok": True, "found": found, **({} if found or not given else {"error": "That is no Whisper model in the form of CTranslate2 (model.bin with config.json), so it cannot run here."})}


def fetch(key: str = "", repo: str = "") -> dict[str, Any]:
    """Begins to fetch one; `every` tells how far it is."""
    if repo and not key:
        key = _key(repo)
    if key in KNOWN:
        about = KNOWN[key]
    else:
        got = find(repo)
        if not got["found"]:
            return {"ok": False, "error": got.get("error") or "There is no such model."}
        m = got["found"][0]
        about = {"name": m["repo"].split("/")[1], "job": "hearing", "about": f"By {m['repo'].split('/')[0]}.", "languages": m["languages"], "license": m["license"], "repo": m["repo"], "sha": m["sha"], "files": WHISPER, "bytes": m["bytes"]}
    if (MODELS / key / HEART[about["job"]]).is_file():
        return {"ok": False, "error": f"{about['name']} is here already."}
    with _lock:
        if (now := _doing.get(key)) and not now["over"]:
            return {"ok": True, "key": key}
        _doing[key] = {"done": 0, "of": about["bytes"], "error": "", "over": False, "stop": False, "about": about}
    threading.Thread(target=_fetch, args=(key, about), daemon=True, name=f"fetch-{key}").start()
    return {"ok": True, "key": key}


def _fetch(key: str, about: dict[str, Any]) -> None:
    import httpx

    now, part = _doing[key], MODELS / f"{key}.part"
    try:
        files = _files(about["repo"], about["sha"], about["files"])
        now["of"] = sum(f["size"] for f in files)
        part.mkdir(parents=True, exist_ok=True)
        if (free := shutil.disk_usage(part).free) < now["of"] + ROOM:
            raise OSError(f"The disk has {free / 1e9:.1f} GB free; {now['of'] / 1e9:.1f} GB are needed, and 1 GB stays free for Windows.")
        with httpx.Client(timeout=60, follow_redirects=True) as web:
            for f in files:
                to, sum_ = part / f["path"], hashlib.sha256()
                to.parent.mkdir(parents=True, exist_ok=True)
                have = to.stat().st_size if to.is_file() else 0             # broken off earlier: goes on from there
                if have > f["size"]:
                    have = 0
                if have:
                    with to.open("rb") as old:
                        while block := old.read(1 << 20):
                            sum_.update(block)
                    now["done"] += have
                if have < f["size"] or not f["size"]:
                    with web.stream("GET", f"{HUB}/{about['repo']}/resolve/{about['sha']}/{f['path']}", headers={"Range": f"bytes={have}-"} if have else {}) as r:
                        r.raise_for_status()
                        if have and r.status_code != 206:
                            now["done"], have, sum_ = now["done"] - have, 0, hashlib.sha256()
                        with to.open("ab" if have else "wb") as new:
                            for block in r.iter_bytes(1 << 18):
                                if now["stop"]:
                                    raise InterruptedError
                                new.write(block)
                                sum_.update(block)
                                now["done"] += len(block)
                if to.stat().st_size != f["size"] or f["sha256"] and sum_.hexdigest() != f["sha256"]:
                    to.unlink()
                    raise OSError(f"{f['path']} did not arrive as it stands on Hugging Face. Try it again.")
        (part / "source.json").write_text(json.dumps({k: v for k, v in about.items() if k != "files"}), encoding="utf-8")
        if (MODELS / key).is_dir():
            shutil.copytree(part, MODELS / key, dirs_exist_ok=True)          # something else of it was still there, or what was made out of it
            shutil.rmtree(part)
        else:
            os.replace(part, MODELS / key)
        logger.info("fetched %s", key)
    except InterruptedError:
        shutil.rmtree(part, ignore_errors=True)
        now["error"] = "Stopped."
    except Exception as exc:  # noqa: BLE001 - the page says it
        logger.warning("fetching %s: %s", key, str(exc)[:300])
        now["error"] = str(exc)[:300] or type(exc).__name__
    now["over"] = True


def stop(key: str) -> dict[str, Any]:
    if now := _doing.get(key):
        now["stop"] = True
    return {"ok": True}


def choose(key: str) -> dict[str, Any]:
    """This one reads the sentences from now on; the speech service begins anew with it."""
    from agentoodle.voice import host

    if key and not (_about(key)["job"] == "hearing" and key in {m["key"] for m in every()["models"] if m["here"]}):
        return {"ok": False, "error": "That one is not on this computer, or does not read sentences."}
    _note(hears_with=key)
    host.stop()
    return {"ok": True, "hears_with": chosen()}


def remove(key: str) -> dict[str, Any]:
    m = next((m for m in every()["models"] if m["key"] == key and m["here"]), None)
    if m is None:
        return {"ok": False, "error": "That one is not on this computer."}
    if m["needed"] or m["uses"]:
        return {"ok": False, "error": f"{m['name']} is needed for {m['job']}." if m["needed"] else f"{m['name']} is in use. Choose another one first."}
    shutil.rmtree(MODELS / key)
    _doing.pop(key, None)
    return {"ok": True, "freed": m["bytes"]}


def run(body: dict[str, Any]) -> dict[str, Any]:
    what, key = str(body.get("what") or "list"), str(body.get("key") or "")
    try:
        return {"list": every, "find": lambda: find(str(body.get("words") or "")), "fetch": lambda: fetch(key, str(body.get("repo") or "")), "stop": lambda: stop(key), "choose": lambda: choose(key), "remove": lambda: remove(key)}[what]()
    except Exception as exc:  # noqa: BLE001 - said on the page
        return {"ok": False, "error": f"Hugging Face: {exc}"[:300] if what in ("find", "fetch") else f"{type(exc).__name__}: {exc}"[:300]}
