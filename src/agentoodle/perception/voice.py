"""What was said, written down by Whisper in the platform's own Python: no sound goes to anybody else, and it is deleted as soon as it was read."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

MODEL = os.environ.get("AGENTOODLE_WHISPER", "base")
_READ = """import sys
from faster_whisper import WhisperModel
parts, _ = WhisperModel(sys.argv[2], device="cpu", compute_type="int8", download_root=sys.argv[3], local_files_only=True).transcribe(sys.argv[1], vad_filter=True)
sys.stdout.buffer.write(" ".join(p.text.strip() for p in parts).encode("utf-8"))
"""
_FETCH = "import sys; from faster_whisper import download_model; download_model(sys.argv[1], cache_dir=sys.argv[2])"
_fetching = threading.Lock()


def _place() -> tuple[str, Path]:
    root = Path(os.environ.get("PYTHON_SANDBOX_DIR", ".python-sandbox")).resolve()
    return str(root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")), root / "share" / "whisper"


def missing() -> str:
    """What is not there yet; "" when it can write down."""
    from agentoodle.capabilities.installer import python_modules_present

    python, models = _place()
    if not Path(python).exists() or not python_modules_present(python, ["faster_whisper"]).get("faster_whisper"):
        return "Whisper is not installed: add it under Plugins & tools."
    if not any(models.glob("*/snapshots/*/model.bin")):
        return "Its language model (about 145 MB) is being fetched." if _fetching.locked() else "Its language model (about 145 MB) is not here yet: switch Voice off and on again to fetch it."
    return ""


def fetch(done) -> None:
    """The person switched it on: the language model is fetched once, beside everything else. `done(error)` when it is over."""
    python, models = _place()

    def run() -> None:
        with _fetching:
            models.mkdir(parents=True, exist_ok=True)
            got = subprocess.run([python, "-c", _FETCH, MODEL, str(models)], capture_output=True, timeout=1800, env={**os.environ, "HF_HOME": str(models)})
        done("" if got.returncode == 0 else (got.stderr.decode("utf-8", "replace").strip().splitlines() or ["it could not be fetched"])[-1][:300])

    if not _fetching.locked():
        threading.Thread(target=run, name="whisper-model", daemon=True).start()


def written(sound: bytes, suffix: str = ".ogg") -> str:
    if why := missing():
        raise RuntimeError(why)
    python, models = _place()
    with tempfile.TemporaryDirectory(prefix="heard-") as tmp:
        file = Path(tmp) / f"sound{suffix if suffix.isascii() and suffix[1:].isalnum() else '.ogg'}"
        file.write_bytes(sound)
        run = subprocess.run([python, "-c", _READ, str(file), MODEL, str(models)], capture_output=True, timeout=600, creationflags=0x08000000 if sys.platform == "win32" else 0)
    if run.returncode:
        raise RuntimeError(f"Whisper could not read it: {(run.stderr.decode('utf-8', 'replace').strip().splitlines() or ['no reason was given'])[-1][:200]}")
    return run.stdout.decode("utf-8", "replace").strip()
