"""Voices that are kept, and what was said between the person and the leader of a job. Words, not sound."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from agentoodle.db import Base
from agentoodle.timeutil import now


class VoiceProfile(Base):
    __tablename__ = "voice_profiles"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), index=True)
    kind: Mapped[str] = mapped_column(String(24), default="mixed")          # mixed by hand, random, described
    engine: Mapped[str] = mapped_column(String(40), default="kokoro")
    recipe: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    about: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    versions: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)          # the earlier ones, whole
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class LeaderWord(Base):
    __tablename__ = "leader_words"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    who: Mapped[str] = mapped_column(String(16))                            # person, leader
    name: Mapped[str] = mapped_column(String(120), default="")
    text: Mapped[str] = mapped_column(Text, default="")
    spoken: Mapped[bool] = mapped_column(Boolean, default=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)


class Meeting(Base):
    """The person and their agents at one table (overseer/meeting.py)."""
    __tablename__ = "meetings"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    topic: Mapped[str] = mapped_column(Text, default="")
    title: Mapped[str] = mapped_column(String(200), default="")
    people: Mapped[list[str]] = mapped_column(JSON, default=list)           # agents, by number
    sent_away: Mapped[list[str]] = mapped_column(JSON, default=list)
    page: Mapped[str] = mapped_column(String(64), default="")               # the window it goes on in
    minutes: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MeetingWord(Base):
    __tablename__ = "meeting_words"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    number: Mapped[int] = mapped_column(Integer, default=0)
    who: Mapped[str] = mapped_column(String(64))                            # person, overseer, or the number of an agent
    name: Mapped[str] = mapped_column(String(120), default="")
    text: Mapped[str] = mapped_column(Text, default="")
    how: Mapped[str] = mapped_column(String(16), default="planned")         # planned, heard, interrupted, dropped; said: by the person
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
