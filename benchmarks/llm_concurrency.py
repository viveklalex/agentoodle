"""Concurrency benchmark for the local inference stack (gateway -> llama-server), or any OpenAI-compatible URL.

    python benchmarks/llm_concurrency.py --clients 1 2 4 8 --requests 16
    python benchmarks/llm_concurrency.py --url http://127.0.0.1:8080 --clients 4    # llama-server directly

Each client sends realistic, mixed agent-style prompts (short decision, JSON plan, longer answer) with streaming,
and records time to first token, total latency and tokens. Per concurrency level it prints:
  throughput (all generated tokens / wall seconds), per-request tok/s, TTFT p50/p95, latency p50/p95,
  failures (429/503/errors) and, from the gateway, queue wait and peak queue.
RAM/VRAM peaks: run `nvidia-smi --query-gpu=memory.used --format=csv -l 1` alongside, or pass --nvidia.
Repeat for each server setting (slots, -ngl) and compare. Results are appended to benchmarks/results/llm-concurrency.jsonl.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import subprocess
import time
from pathlib import Path

import os

import httpx

AUTH = {"Authorization": f"Bearer {os.environ['INFER_API_KEY']}"} if os.getenv("INFER_API_KEY") else {}

PROMPTS = [
    ("high", 64, "Decide: should this request be answered directly or planned as a job? 'Summarise my last three "
                 "emails about invoices.' Reply with one word: answer or job."),
    ("normal", 256, "Return a JSON plan with keys agents (list of {name, role, tools}) for: research three local "
                    "competitors of a bakery and compare their prices."),
    ("normal", 256, "Explain in about 150 words how continuous batching lets several requests share one model."),
    ("low", 200, "Summarise this note in three bullet points: The team met on Monday, agreed to move the release to "
                 "Friday, asked QA to rerun the payment tests, and decided to drop the dark-mode feature for now."),
]


def pct(values, p):
    if not values:
        return None
    values = sorted(values)
    return round(values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))], 3)


async def one(client: httpx.AsyncClient, url: str, idx: int) -> dict:
    prio, max_tokens, prompt = PROMPTS[idx % len(PROMPTS)]
    body = {"model": "default", "stream": True, "max_tokens": max_tokens, "temperature": 0.2,
            "stream_options": {"include_usage": True}, "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "user", "content": prompt}]}
    started = time.perf_counter()
    first, tokens, chunks = None, 0, 0
    try:
        async with client.stream("POST", url + "/v1/chat/completions", json=body, headers={"X-Priority": prio, **AUTH}) as r:
            if r.status_code >= 400:
                await r.aread()
                return {"ok": False, "status": r.status_code, "latency": time.perf_counter() - started}
            async for line in r.aiter_lines():
                if not line.startswith("data:") or line.strip() == "data: [DONE]":
                    continue
                chunk = json.loads(line[5:])
                if chunk.get("usage"):
                    tokens = chunk["usage"].get("completion_tokens") or tokens
                for ch in chunk.get("choices") or []:
                    if (ch.get("delta") or {}).get("content"):
                        chunks += 1
                        first = first or time.perf_counter()
    except httpx.HTTPError as exc:
        return {"ok": False, "status": type(exc).__name__, "latency": time.perf_counter() - started}
    end = time.perf_counter()
    tokens = tokens or chunks
    gen = max(end - (first or end), 1e-6)
    return {"ok": True, "latency": end - started, "ttft": (first or end) - started, "tokens": tokens, "tps": tokens / gen}


def vram() -> int | None:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5).stdout
        return int(out.split()[0])
    except Exception:  # noqa: BLE001
        return None


async def level(url: str, clients: int, requests: int, timeout: float, watch_gpu: bool) -> dict:
    sem = asyncio.Semaphore(clients)
    peak = {"vram_mb": None}
    done = asyncio.Event()

    async def gpu_watch():
        while not done.is_set():
            v = vram()
            if v is not None:
                peak["vram_mb"] = max(peak["vram_mb"] or 0, v)
            await asyncio.sleep(1)

    async with httpx.AsyncClient(timeout=timeout) as client:
        async def bounded(i):
            async with sem:
                return await one(client, url, i)
        watcher = asyncio.create_task(gpu_watch()) if watch_gpu else None
        started = time.perf_counter()
        results = await asyncio.gather(*(bounded(i) for i in range(requests)))
        wall = time.perf_counter() - started
        done.set()
        if watcher:
            await watcher
        status = None
        try:
            status = (await client.get(url + "/status")).json()
        except Exception:  # noqa: BLE001 — plain llama-server has no /status
            pass
    ok = [r for r in results if r["ok"]]
    total_tokens = sum(r["tokens"] for r in ok)
    return {
        "clients": clients, "requests": requests, "ok": len(ok), "failed": len(results) - len(ok),
        "failures": sorted({str(r.get("status")) for r in results if not r["ok"]}),
        "throughput_tok_s": round(total_tokens / wall, 2), "wall_s": round(wall, 2),
        "per_request_tok_s_p50": pct([r["tps"] for r in ok], 50),
        "ttft_p50": pct([r["ttft"] for r in ok], 50), "ttft_p95": pct([r["ttft"] for r in ok], 95),
        "latency_p50": pct([r["latency"] for r in ok], 50), "latency_p95": pct([r["latency"] for r in ok], 95),
        "mean_tokens": round(statistics.mean([r["tokens"] for r in ok]), 1) if ok else 0,
        "vram_peak_mb": peak["vram_mb"],
        "gateway_queue": (status or {}).get("queue"),
    }


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8081")
    ap.add_argument("--clients", type=int, nargs="+", default=[1, 2, 4, 8])
    ap.add_argument("--requests", type=int, default=16)
    ap.add_argument("--timeout", type=float, default=600)
    ap.add_argument("--label", default="", help="server setting being tested, e.g. 'np4 ngl8'")
    ap.add_argument("--nvidia", action="store_true", help="sample VRAM with nvidia-smi")
    a = ap.parse_args()
    out = Path(__file__).parent / "results" / "llm-concurrency.jsonl"
    out.parent.mkdir(exist_ok=True)
    for c in a.clients:
        row = await level(a.url.rstrip("/"), c, max(a.requests, c), a.timeout, a.nvidia)
        row.update(label=a.label, at=time.strftime("%Y-%m-%d %H:%M:%S"))
        print(json.dumps(row))
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
