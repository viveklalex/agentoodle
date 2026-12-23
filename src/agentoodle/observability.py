"""Observability: structured logging, OpenTelemetry tracing and host metrics.

Every piece is optional at import time so a minimal install still runs:
- structlog  → JSON (or console) structured logs for API and worker
- opentelemetry-sdk + opentelemetry-instrumentation-fastapi → request spans,
  plus manual spans around tool / MCP calls (exported via OTLP when
  OTEL_EXPORTER_OTLP_ENDPOINT is set, or to the console when OTEL_CONSOLE=true)
- psutil → CPU / memory / disk / process metrics for the ops dashboard
Execution events are persisted in PostgreSQL (execution_events) and streamed to
the UI over Server-Sent Events (see api/routes/events.py).
"""
from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from typing import Any, Iterator

_TRACER = None
_LOGGING_READY = False


def configure_logging(service: str = "api") -> None:
    global _LOGGING_READY
    if _LOGGING_READY:
        return
    level = getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO)
    json_logs = os.getenv("LOG_FORMAT", "console").lower() == "json"
    try:
        import structlog

        renderer = structlog.processors.JSONRenderer() if json_logs else structlog.dev.ConsoleRenderer(colors=False)
        shared = [
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
        ]
        structlog.configure(
            processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
            logger_factory=structlog.stdlib.LoggerFactory(),
            cache_logger_on_first_use=True,
        )
        handler = logging.StreamHandler()
        handler.setFormatter(structlog.stdlib.ProcessorFormatter(
            processor=renderer, foreign_pre_chain=[*shared, structlog.stdlib.add_logger_name]))
        root = logging.getLogger()
        root.handlers[:] = [handler]
        root.setLevel(level)
        structlog.contextvars.bind_contextvars(service=service)
    except ImportError:
        logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    _LOGGING_READY = True


def get_logger(name: str):
    try:
        import structlog

        return structlog.get_logger(name)
    except ImportError:
        return logging.getLogger(name)


def configure_tracing(app=None, service: str = "agentoodle-api") -> bool:
    """Set up OpenTelemetry. Returns True when tracing is active."""
    global _TRACER
    if os.getenv("OTEL_SDK_DISABLED", "").lower() == "true":
        return False
    try:
        from opentelemetry import trace
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
    except ImportError:
        return False
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        provider = TracerProvider(resource=Resource.create({"service.name": os.getenv("OTEL_SERVICE_NAME", service)}))
        endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
        if endpoint:
            try:
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

                provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
            except ImportError:
                logging.getLogger(__name__).warning("OTEL_EXPORTER_OTLP_ENDPOINT set but opentelemetry-exporter-otlp is not installed")
        if os.getenv("OTEL_CONSOLE", "").lower() == "true":
            provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
        trace.set_tracer_provider(provider)
    _TRACER = trace.get_tracer("agentoodle")
    if app is not None:
        try:
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

            FastAPIInstrumentor.instrument_app(app, excluded_urls="/static/.*,/api/v1/events/stream")
        except ImportError:
            pass
    return True


@contextmanager
def span(name: str, **attributes: Any) -> Iterator[Any]:
    """Manual span; a no-op when OpenTelemetry is not configured."""
    if _TRACER is None:
        yield None
        return
    with _TRACER.start_as_current_span(name) as current:
        for key, value in attributes.items():
            if value is not None:
                current.set_attribute(key, value if isinstance(value, (str, int, float, bool)) else str(value))
        yield current


def tracing_status() -> dict[str, Any]:
    return {
        "enabled": _TRACER is not None,
        "otlp_endpoint": os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT") or None,
        "console": os.getenv("OTEL_CONSOLE", "").lower() == "true",
    }


def system_metrics() -> dict[str, Any]:
    try:
        import psutil
    except ImportError:
        return {"available": False}
    proc = psutil.Process()
    vm = psutil.virtual_memory()
    from agentoodle.config import get_settings

    try:                                        # in Docker the program's own folder lies on a virtual disk; the files are saved on the computer's drive
        saved = get_settings().workspace_dir / "outputs"
        disk = psutil.disk_usage(str(saved if saved.exists() else os.getcwd()))
        disk_info = {"percent": disk.percent, "free_gb": round(disk.free / 2**30, 1)}
    except OSError:
        disk_info = {}
    return {
        "available": True,
        "cpu_percent": psutil.cpu_percent(interval=None),
        "cpu_count": psutil.cpu_count(),
        "memory_percent": vm.percent,
        "memory_used_gb": round(vm.used / 2**30, 1),
        "memory_total_gb": round(vm.total / 2**30, 1),
        "disk": disk_info,
        "process": {"rss_mb": round(proc.memory_info().rss / 2**20, 1), "threads": proc.num_threads(),
                    "cpu_percent": proc.cpu_percent(interval=None)},
    }
