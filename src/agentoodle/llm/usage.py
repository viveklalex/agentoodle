"""Every question to a model, counted where it is asked: by the hour, the program and the model. The dashboards added up only the answers agents got while they worked;
what the second reader, the safety check, the learning and the Overseer asked was in no number (2026-12-26)."""
from __future__ import annotations

import logging
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import BigInteger, DateTime, Float, Integer, String, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from agentoodle.db import Base

logger = logging.getLogger("agentoodle.llm")


class ModelUse(Base):
    __tablename__ = "model_use"

    hour: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    program: Mapped[str] = mapped_column(String(40), primary_key=True)
    model: Mapped[str] = mapped_column(String(160), primary_key=True)
    calls: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    prompt_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    completion_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)


def _program() -> str:
    name = Path(sys.argv[0] or "python")
    return (name.parent.name if name.stem == "__main__" else name.stem)[:40]


def add(db: Session, model: str, told: dict[str, Any], failed: bool = False, program: str | None = None) -> None:
    row = {"hour": datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0), "program": program or _program(), "model": str(model)[:160]}
    more = {"calls": 1, "failed": int(failed), "prompt_tokens": int(told.get("prompt_tokens") or 0), "completion_tokens": int(told.get("completion_tokens") or 0),
            "latency_ms": float(told.get("latency_ms") or 0)}
    grow = update(ModelUse).where(*(getattr(ModelUse, k) == v for k, v in row.items())).values({k: getattr(ModelUse, k) + v for k, v in more.items()})
    if not db.execute(grow).rowcount:
        try:
            with db.begin_nested():
                db.add(ModelUse(**row, **more))
        except IntegrityError:                 # another program was first in this hour
            db.execute(grow)
    db.commit()


def note(model: str, told: dict[str, Any], failed: bool = False) -> None:
    """Counted beside the work: nobody waits for it, and an answer never fails because it could not be counted."""
    from agentoodle.db import SessionLocal, engine

    def write() -> None:
        try:
            with SessionLocal() as db:
                add(db, model, told, failed)
        except Exception as exc:  # noqa: BLE001
            logger.warning("a model call was not counted: %s", type(exc).__name__)

    if engine.dialect.name == "postgresql":
        threading.Thread(target=write, daemon=True).start()


def _cost(db: Session, since: datetime) -> float | None:
    """What it cost by the prices the person gave their models. None: none of them has a price."""
    from agentoodle.llm import registry

    prices = {m["name"]: (float(m.get("price_in") or 0), float(m.get("price_out") or 0)) for m in registry.load().get("models") or [] if m.get("price_in") or m.get("price_out")}
    if not prices:
        return None
    used = db.execute(select(ModelUse.model, func.sum(ModelUse.prompt_tokens), func.sum(ModelUse.completion_tokens)).where(ModelUse.hour > since, ModelUse.model.in_(prices)).group_by(ModelUse.model))
    return round(sum((read * prices[m][0] + wrote * prices[m][1]) / 1e6 for m, read, wrote in used), 4)


def lately(db: Session, hours: int = 24) -> dict[str, Any]:
    """What all programs together asked in these hours. `since`: when counting began, if that is later."""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    calls, failed, asked, said, took = db.execute(select(*(func.coalesce(func.sum(c), 0) for c in (
        ModelUse.calls, ModelUse.failed, ModelUse.prompt_tokens, ModelUse.completion_tokens, ModelUse.latency_ms))).where(ModelUse.hour > since)).one()
    began = db.scalar(select(func.min(ModelUse.hour)))
    began = began.replace(tzinfo=timezone.utc) if began and began.tzinfo is None else began
    answered = calls - failed
    return {"calls": int(calls), "failed": int(failed), "tokens": int(asked + said), "cost": _cost(db, since), "seconds_per_answer": round(took / answered / 1000, 2) if answered else None,
            "since": began.isoformat() if began and began > since else None}
