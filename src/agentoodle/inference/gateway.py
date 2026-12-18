"""Inference gateway: one OpenAI-compatible endpoint for every agent, in front of llama-server.

    agents (api, worker, overseer…) ──> gateway :18081 /v1/chat/completions ──> llama-server :18080 (N slots)

It admits at most INFER_MAX_ACTIVE requests at once (match llama-server -np), queues up to INFER_MAX_WAITING by
priority (header X-Priority: high | normal | low), answers 429 when full and 503 when a request waited too long.
Prompt and output sizes are capped (INFER_MAX_PROMPT_CHARS, INFER_MAX_TOKENS). Streaming (SSE) is passed through.
GET /metrics (Prometheus text) and GET /status (JSON) show the queue.

Run on the host, next to llama-server:
    python -m agentoodle.inference.gateway          (env: LLAMA_SERVER_URL, INFER_PORT, INFER_API_KEY, …)
"""
from __future__ import annotations

import json
import os
import time

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from agentoodle.inference.scheduler import AdmissionScheduler, QueueFull, QueueTimeout

UPSTREAM = os.getenv("LLAMA_SERVER_URL", "http://127.0.0.1:18080").rstrip("/")
API_KEY = os.getenv("INFER_API_KEY", "")
MAX_TOKENS = int(os.getenv("INFER_MAX_TOKENS", "2048"))
MAX_PROMPT_CHARS = int(os.getenv("INFER_MAX_PROMPT_CHARS", "60000"))
REQUEST_TIMEOUT = float(os.getenv("INFER_REQUEST_TIMEOUT", "600"))

scheduler = AdmissionScheduler(
    max_active=int(os.getenv("INFER_MAX_ACTIVE", "4")),
    max_waiting=int(os.getenv("INFER_MAX_WAITING", "50")),
    wait_timeout=float(os.getenv("INFER_WAIT_TIMEOUT", "120")),
    aging_seconds=float(os.getenv("INFER_AGING_SECONDS", "30")),
)
_tokens = {"prompt": 0, "completion": 0, "requests_failed": 0, "latency_seconds_total": 0.0}
app = FastAPI(title="Agentoodle inference gateway")


def _check(request: Request) -> JSONResponse | None:
    if API_KEY and request.headers.get("authorization", "") != f"Bearer {API_KEY}":
        return JSONResponse({"error": {"message": "unauthorized"}}, status_code=401)
    return None


def _prompt_chars(body: dict) -> int:
    return sum(len(json.dumps(m.get("content") or "")) for m in body.get("messages") or [])


@app.get("/status")
async def status():
    up = False
    try:
        async with httpx.AsyncClient(timeout=3) as c:
            up = (await c.get(f"{UPSTREAM}/health")).status_code == 200
    except httpx.HTTPError:
        pass
    return {"upstream": UPSTREAM, "upstream_ok": up, "queue": scheduler.snapshot(), "tokens": _tokens}


@app.get("/metrics")
async def metrics():
    s = scheduler.snapshot()
    lines = [f"agentoodle_infer_active {s['active']}", f"agentoodle_infer_waiting {s['waiting']}"]
    lines += [f'agentoodle_infer_waiting_priority{{priority="{k}"}} {v}' for k, v in s["waiting_by_priority"].items()]
    lines += [f"agentoodle_infer_{k}_total {s[k]}" for k in ("admitted", "rejected_full", "timed_out", "completed")]
    lines += [f"agentoodle_infer_wait_seconds_total {s['wait_seconds_total']:.3f}",
              f"agentoodle_infer_prompt_tokens_total {_tokens['prompt']}",
              f"agentoodle_infer_completion_tokens_total {_tokens['completion']}",
              f"agentoodle_infer_failed_total {_tokens['requests_failed']}",
              f"agentoodle_infer_latency_seconds_total {_tokens['latency_seconds_total']:.3f}"]
    return PlainTextResponse("\n".join(lines) + "\n")


@app.get("/v1/models")
async def models(request: Request):
    if (denied := _check(request)):
        return denied
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{UPSTREAM}/v1/models")
    return JSONResponse(r.json(), status_code=r.status_code)


@app.post("/v1/chat/completions")
async def chat(request: Request):
    if (denied := _check(request)):
        return denied
    body = await request.json()
    if _prompt_chars(body) > MAX_PROMPT_CHARS:
        return JSONResponse({"error": {"message": f"prompt larger than {MAX_PROMPT_CHARS} characters"}}, status_code=413)
    body["max_tokens"] = min(int(body.get("max_tokens") or MAX_TOKENS), MAX_TOKENS)
    priority = request.headers.get("x-priority", "normal").lower()
    try:
        waited = await scheduler.acquire(priority)
    except QueueFull as exc:
        return JSONResponse({"error": {"message": f"model queue full: {exc}"}}, status_code=429,
                            headers={"Retry-After": "5"})
    except QueueTimeout as exc:
        return JSONResponse({"error": {"message": str(exc)}}, status_code=503, headers={"Retry-After": "10"})
    started = time.monotonic()
    headers = {"X-Queue-Wait": f"{waited:.3f}"}
    if not body.get("stream"):
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as c:
                r = await c.post(f"{UPSTREAM}/v1/chat/completions", json=body)
            data = r.json()
            usage = data.get("usage") or {}
            _tokens["prompt"] += int(usage.get("prompt_tokens") or 0)
            _tokens["completion"] += int(usage.get("completion_tokens") or 0)
            if r.status_code >= 400:
                _tokens["requests_failed"] += 1
            return JSONResponse(data, status_code=r.status_code, headers=headers)
        except httpx.HTTPError as exc:
            _tokens["requests_failed"] += 1
            return JSONResponse({"error": {"message": f"llama-server: {type(exc).__name__}: {exc}"}}, status_code=502)
        finally:
            _tokens["latency_seconds_total"] += time.monotonic() - started
            scheduler.release()

    async def relay():
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as c:
                async with c.stream("POST", f"{UPSTREAM}/v1/chat/completions", json=body) as r:
                    async for line in r.aiter_lines():
                        if line.startswith("data:") and '"usage"' in line:
                            try:
                                usage = json.loads(line[5:]).get("usage") or {}
                                _tokens["prompt"] += int(usage.get("prompt_tokens") or 0)
                                _tokens["completion"] += int(usage.get("completion_tokens") or 0)
                            except ValueError:
                                pass
                        yield line + "\n"
        except httpx.HTTPError:
            _tokens["requests_failed"] += 1
        finally:
            _tokens["latency_seconds_total"] += time.monotonic() - started
            scheduler.release()

    return StreamingResponse(relay(), media_type="text/event-stream", headers=headers)


def main() -> None:
    import uvicorn

    uvicorn.run(app, host=os.getenv("INFER_HOST", "127.0.0.1"), port=int(os.getenv("INFER_PORT", "18081")))


if __name__ == "__main__":
    main()
