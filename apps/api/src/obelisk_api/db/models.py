"""SQLAlchemy ORM models — the Phase 1 schema (PRD §5, ADR-005).

Cross-dialect types: JSONB on Postgres (falls back to JSON on SQLite so unit tests
run without a database); UUID primary keys; timezone-aware timestamps.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from obelisk_api.db.base import Base

# JSONB on Postgres, JSON elsewhere (SQLite in unit tests).
JSONType = JSONB().with_variant(JSON(), "sqlite")


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)


class User(Base):
    """Auth identity. Clerk is the source of truth; we mirror a row per user."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = _uuid_pk()
    clerk_user_id: Mapped[str] = mapped_column(String, unique=True, index=True)
    email: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    profile: Mapped[AthleteProfile | None] = relationship(back_populates="user", uselist=False)


class AthleteProfile(Base):
    """The persistent athlete identity (PRD §5)."""

    __tablename__ = "athlete_profiles"

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id"), unique=True
    )
    name: Mapped[str] = mapped_column(String)
    age: Mapped[int] = mapped_column(Integer)
    sex: Mapped[str | None] = mapped_column(String, nullable=True)
    bodyweight_lb: Mapped[float | None] = mapped_column(Float, nullable=True)
    height_in: Mapped[float | None] = mapped_column(Float, nullable=True)
    resting_hr_bpm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_1rm: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    rep_max_known: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    maf_data: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    primary_goals: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    equipment: Mapped[str] = mapped_column(String, default="full_gym")
    days_per_week: Mapped[int] = mapped_column(Integer, default=3)
    injuries: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    primary_modality: Mapped[str] = mapped_column(String, default="hybrid")
    # --- Notification preferences (PRD §2.3) ---
    apns_device_token: Mapped[str | None] = mapped_column(String, nullable=True)
    timezone: Mapped[str] = mapped_column(String, default="America/New_York")
    morning_ping_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    morning_ping_time: Mapped[str] = mapped_column(String, default="07:00")  # local HH:MM
    weekly_recap_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    event_notifications_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    quiet_hours_start: Mapped[str] = mapped_column(String, default="22:00")
    quiet_hours_end: Mapped[str] = mapped_column(String, default="06:00")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    user: Mapped[User] = relationship(back_populates="profile")
    blocks: Mapped[list[Block]] = relationship(back_populates="athlete")


class Block(Base):
    """The training-cycle workspace (PRD §5)."""

    __tablename__ = "blocks"

    id: Mapped[uuid.UUID] = _uuid_pk()
    athlete_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("athlete_profiles.id"), index=True
    )
    name: Mapped[str] = mapped_column(String)
    goal: Mapped[str] = mapped_column(String, default="")
    program_model: Mapped[str] = mapped_column(String, default="hybrid_531")
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    phase: Mapped[str] = mapped_column(String, default="active")
    plan_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    athlete: Mapped[AthleteProfile] = relationship(back_populates="blocks")
    conversation: Mapped[Conversation | None] = relationship(
        back_populates="block", uselist=False, cascade="all, delete-orphan"
    )
    plan_edits: Mapped[list[PlanEdit]] = relationship(
        back_populates="block", cascade="all, delete-orphan"
    )
    artifacts: Mapped[list[Artifact]] = relationship(
        back_populates="block", cascade="all, delete-orphan"
    )

    @property
    def pending_edit(self) -> dict[str, Any] | None:
        """The staged change awaiting the athlete's approval, if any.

        Only an edit built on the plan as it is stored now counts; see
        ``services.plan_edits`` for the rules."""
        from obelisk_api.services import plan_edits

        base = plan_edits.fingerprint(self.plan_json)
        valid = [edit for edit in self.plan_edits if plan_edits.is_valid_for(edit, base)]
        if not valid:
            return None
        latest = max(valid, key=lambda edit: edit.created_at)
        return {"edit_id": latest.id, "diff": str(latest.payload.get("diff", ""))}


class Conversation(Base):
    """Per-block chat thread."""

    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = _uuid_pk()
    block_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("blocks.id"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    block: Mapped[Block] = relationship(back_populates="conversation")
    messages: Mapped[list[Message]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan"
    )


class Message(Base):
    """One chat message; stores raw Anthropic content + per-call cost telemetry."""

    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = _uuid_pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("conversations.id"), index=True
    )
    role: Mapped[str] = mapped_column(String)
    content: Mapped[Any] = mapped_column(JSONType)
    tokens_in: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_out: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    conversation: Mapped[Conversation] = relationship(back_populates="messages")

    __table_args__ = (Index("ix_messages_conversation_created", "conversation_id", "created_at"),)


class LogEntry(Base):
    """Append-only history (sets, meals, mobility, body, sleep, hrv)."""

    __tablename__ = "log_entries"

    id: Mapped[uuid.UUID] = _uuid_pk()
    athlete_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("athlete_profiles.id"), index=True
    )
    type: Mapped[str] = mapped_column(String)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    data: Mapped[Any] = mapped_column(JSONType)
    source: Mapped[str] = mapped_column(String, default="user_input")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_log_entries_athlete_type_occurred", "athlete_id", "type", "occurred_at"),
    )


class Artifact(Base):
    """Generated outputs (cycle plan xlsx, meal/mobility plans, reports)."""

    __tablename__ = "artifacts"

    id: Mapped[uuid.UUID] = _uuid_pk()
    block_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("blocks.id"), index=True
    )
    kind: Mapped[str] = mapped_column(String)
    s3_key: Mapped[str] = mapped_column(String)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    block: Mapped[Block] = relationship(back_populates="artifacts")


class WearableSample(Base):
    """A single sample ingested from a wearable source (PRD §2.2).

    Treated as PHI-adjacent: never logged in plaintext. Deduplicated on
    ``dedup_key`` = "{athlete}:{source}:{sample_uuid}" so re-syncing HealthKit's
    rolling window is idempotent.
    """

    __tablename__ = "wearable_samples"

    id: Mapped[uuid.UUID] = _uuid_pk()
    athlete_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("athlete_profiles.id"), index=True
    )
    source: Mapped[str] = mapped_column(String)  # "healthkit" | "strava" | …
    sample_type: Mapped[str] = mapped_column(String)  # bodyweight|sleep|hr|rhr|hrv|workout
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    duration_sec: Mapped[int | None] = mapped_column(Integer, nullable=True)
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[str | None] = mapped_column(String, nullable=True)
    raw: Mapped[Any] = mapped_column(JSONType, default=dict)
    dedup_key: Mapped[str] = mapped_column(String, unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_wearable_athlete_type_occurred", "athlete_id", "sample_type", "occurred_at"),
    )


class Subscription(Base):
    """Billing state — single source of truth across iOS (StoreKit) and desktop
    (Stripe). The athlete's tier is read from here on every authenticated request
    (PRD §2.6)."""

    __tablename__ = "subscriptions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id"), unique=True, index=True
    )
    tier: Mapped[str] = mapped_column(String, default="free")  # "free" | "plus"
    source: Mapped[str] = mapped_column(String, default="free")  # apple|stripe|promo|free
    apple_original_transaction_id: Mapped[str | None] = mapped_column(
        String, nullable=True, index=True
    )
    stripe_customer_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    stripe_subscription_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    status: Mapped[str] = mapped_column(
        String, default="active"
    )  # active|canceled|expired|in_grace
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PlanEdit(Base):
    """Event-sourced edit log — the lesson from OOD bugs 4 & 5 (ADR-005)."""

    __tablename__ = "plan_edits"

    id: Mapped[uuid.UUID] = _uuid_pk()
    block_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("blocks.id"), index=True
    )
    edit_type: Mapped[str] = mapped_column(String)
    payload: Mapped[Any] = mapped_column(JSONType)
    staged: Mapped[bool] = mapped_column(Boolean, default=True)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    block: Mapped[Block] = relationship(back_populates="plan_edits")

    __table_args__ = (Index("ix_plan_edits_block_created", "block_id", "created_at"),)


class UsageEvent(Base):
    """One coach turn's cost. A ledger: it outlives the Block and the account it paid
    for, so deleting either never refunds a spend limit (see ``services.usage``)."""

    __tablename__ = "usage_events"

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String)
    model: Mapped[str] = mapped_column(String, default="")
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    # True while the turn is running: ``cost_usd`` is then the amount set aside for it.
    pending: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_usage_events_user_created", "user_id", "created_at"),
        Index("ix_usage_events_created", "created_at"),
    )
