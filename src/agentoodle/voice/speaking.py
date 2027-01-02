"""Text to sound on the person's computer: Kokoro (82 million parameters), run directly. Through the library around it a sentence took as long as it lasts; directly a fifth of that (2027-01-01).

A voice is a place in a space: the model comes with 54, and any mixture of them is a voice too. So each agent gets one of its own (`identity.py`); what stands for it is only its recipe:
{"mix": {"af_heart": 0.7, "bf_emma": 0.3}, "speed": 1.0, "pitch": -1.5, "pause": 1.0, "accent": "american"}. Pitch is in semitones. Feelings cannot be set here; that needs a model this computer has no room for."""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import numpy as np

from agentoodle.voice import indic, sounds

RATE = 24000
STYLES = (510, 256)
REST = {".": 0.32, "!": 0.32, "?": 0.36, ":": 0.26, ";": 0.24, ",": 0.14, "…": 0.45, "।": 0.32}         # seconds of silence after a breath


class Speaker:
    def __init__(self, folder: Path, threads: int = 6) -> None:
        import onnxruntime as ort

        o = ort.SessionOptions()
        o.intra_op_num_threads, o.log_severity_level = threads, 3
        self.model = ort.InferenceSession(str(folder / "model.int8.onnx"), o, providers=["CPUExecutionProvider"])
        self.gives_back = ort.RunOptions()                      # without this it keeps the most it ever needed: 1.3 GB after seven sentences, more the longer it runs; so 0.8 GB, as fast
        self.gives_back.add_run_config_entry("memory.enable_memory_arena_shrinkage", "cpu:0")
        meta = self.model.get_modelmeta().custom_metadata_map
        self.names = [n.strip() for n in meta["speaker_names"].split(",")]
        self.styles = np.fromfile(folder / "voices.bin", dtype=np.float32).reshape(len(self.names), *STYLES)
        self.number = {}
        for line in (folder / "tokens.txt").read_text(encoding="utf-8").split("\n"):
            sign, _, n = line.rpartition(" ")
            if n.strip().isdigit():
                self.number[sign or " "] = int(n)
        self.folder, self.lock = folder, threading.Lock()
        self.by_accent = {"american": sounds.Sounds(folder)}
        self.say("Ready.", {})                                  # the first sentence takes longer than all others

    def sounds(self, accent: str) -> sounds.Sounds:
        accent = accent if accent == "british" else "american"
        if accent not in self.by_accent:
            self.by_accent[accent] = sounds.Sounds(self.folder, british=True)
            self.by_accent[accent].say_it(self.by_accent["american"].own)
        return self.by_accent[accent]

    def say_names(self, own: dict[str, str]) -> None:
        for s in self.by_accent.values():
            s.say_it({k.lower(): v for k, v in own.items() if v})

    def style(self, mix: dict[str, float] | None) -> np.ndarray:
        parts = [(self.names.index(n), float(w)) for n, w in (mix or {}).items() if n in self.names and float(w) > 0] or [(self.names.index("af_heart"), 1.0)]
        whole = sum(w for _, w in parts)
        return sum(self.styles[i] * (w / whole) for i, w in parts)

    @staticmethod
    def _at_home(mix: dict[str, float] | None) -> dict[str, float]:
        """Hindi spoken by a voice that only learned English is not understood; with a voice of Hindi in it, it is, and still sounds like the same person."""
        own = mix or {"af_heart": 1.0}
        man = sum(w for n, w in own.items() if n[1:2] == "m") * 2 > sum(own.values())
        return {"hm_psi" if man else "hf_alpha": 0.6, **{n: 0.4 * w / sum(own.values()) for n, w in own.items()}}

    def say(self, sentence: str, voice: dict[str, Any]) -> np.ndarray:
        """One breath, as whole numbers of 16 bits at 24 kHz. Nothing when there is nothing to pronounce in it."""
        signs = [s for s in sounds.signs(self.sounds(str(voice.get("accent") or "")), sentence) if s in self.number][:508]
        if not any(s.isalpha() for s in signs):
            return np.zeros(0, dtype=np.int16)
        mix = self._at_home(voice.get("mix")) if indic.LETTERS.search(sentence) else voice.get("mix")
        higher = 2.0 ** (max(-6.0, min(6.0, float(voice.get("pitch") or 0))) / 12)
        speed = max(0.6, min(1.6, float(voice.get("speed") or 1.0)))
        ids = [0, *(self.number[s] for s in signs), 0]
        with self.lock:
            made = self.model.run(["audio"], {"tokens": [ids], "style": self.style(mix)[min(len(signs), STYLES[0] - 1)][None].astype(np.float32),
                                              "speed": np.array([speed / higher], dtype=np.float32)}, self.gives_back)[0].reshape(-1)
        if higher != 1.0:                                       # played faster it is higher; made slower before, it lasts as long as it should
            made = np.interp(np.arange(0, len(made) - 1, higher), np.arange(len(made)), made)
        loud = np.flatnonzero(np.abs(made) > 0.01)
        if not len(loud):
            return np.zeros(0, dtype=np.int16)
        made = made[max(0, loud[0] - 480):loud[-1] + 1200]
        rest = REST.get(sentence.rstrip("\"') ")[-1:], 0.1) * float(voice.get("pause") or 1.0)
        return (np.concatenate([np.clip(made, -1, 1), np.zeros(int(rest * RATE))]) * 32000).astype(np.int16)
