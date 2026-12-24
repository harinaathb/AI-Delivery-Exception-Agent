"""Database models.

Table names and columns follow docs/architecture.md section 6. Portable column types
are used so the same models run on PostgreSQL (production) and SQLite (tests/dev).
Tenant ownership is a 16-char hash of the TMS API key; raw keys are never stored.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return uuid.uuid4().hex


# States in which a shipment already has a live conversation.
ACTIVE_STATES = (
    "NEW",
    "AWAITING_REPLY",
    "COLLECTING",
    "AWAITING_CONFIRMATION",
    "EXECUTING",
    "REMINDER_SENT",
    "HUMAN",
)
TERMINAL_STATES = (
    "RESOLVED",
    "RTO_CONFIRMED",
    "OPTED_OUT",
    "CLOSED_POLITELY",
    "HANDED_TO_OPS",
    "PENDING_OPS",
)
ACTIVE_SQL = "(" + ", ".join(f"'{s}'" for s in ACTIVE_STATES) + ")"


class Brand(Base):
    __tablename__ = "brands"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    tone: Mapped[str] = mapped_column(String(40), default="friendly", nullable=False)
    allowed_actions: Mapped[list] = mapped_column(
        JSON, default=lambda: ["reattempt", "address", "payment_mode", "rto", "opt_out"], nullable=False
    )
    languages: Mapped[list] = mapped_column(JSON, default=lambda: ["en", "hi", "hinglish", "ta"], nullable=False)
    reminder_delay_minutes: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Shipment(Base):
    __tablename__ = "shipments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "awb", name="uq_shipments_tenant_awb"),
        Index("ix_shipments_tenant_status", "tenant_id", "tms_status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    awb: Mapped[str] = mapped_column(String(64), nullable=False)
    brand_id: Mapped[str | None] = mapped_column(ForeignKey("brands.id"), nullable=True)
    brand_name: Mapped[str | None] = mapped_column(String(120), nullable=True)

    # TMS mirror
    tms_status: Mapped[str] = mapped_column(String(40), default="NDR", nullable=False)
    payment_mode: Mapped[str] = mapped_column(String(40), default="COD", nullable=False)
    cod_amount: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Customer (PII; never put these values in logs)
    customer_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    customer_phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    preferred_language: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # Address
    address_line1: Mapped[str | None] = mapped_column(String(300), nullable=True)
    landmark: Mapped[str | None] = mapped_column(String(200), nullable=True)
    city: Mapped[str | None] = mapped_column(String(120), nullable=True)
    pincode: Mapped[str | None] = mapped_column(String(12), nullable=True)

    # Latest NDR summary
    last_reason_code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    last_courier_remark: Mapped[str | None] = mapped_column(String(300), nullable=True)
    attempt_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_ndr_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Outcome fields
    next_attempt_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    next_attempt_slot: Mapped[str | None] = mapped_column(String(16), nullable=True)
    opted_out: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    raw: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class NdrEvent(Base):
    __tablename__ = "ndr_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "tms_ndr_id", name="uq_ndr_events_tenant_tms_id"),
        Index("ix_ndr_events_tenant_awb", "tenant_id", "awb"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(32), nullable=False)
    tms_ndr_id: Mapped[str] = mapped_column(String(64), nullable=False)
    awb: Mapped[str] = mapped_column(String(64), nullable=False)
    brand_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    reason_code: Mapped[str] = mapped_column(String(60), nullable=False)
    courier_remark: Mapped[str | None] = mapped_column(String(300), nullable=True)
    attempt_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    payment_mode: Mapped[str | None] = mapped_column(String(40), nullable=True)
    cod_amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    customer_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    customer_phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    preferred_language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    address_line1: Mapped[str | None] = mapped_column(String(300), nullable=True)
    city: Mapped[str | None] = mapped_column(String(120), nullable=True)
    pincode: Mapped[str | None] = mapped_column(String(12), nullable=True)
    items: Mapped[list | None] = mapped_column(JSON, nullable=True)
    tms_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    source: Mapped[str] = mapped_column(String(16), default="poll", nullable=False)
    raw: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_shipment_state", "shipment_id", "state"),
        Index("ix_conversations_tenant_state", "tenant_id", "state"),
        Index(
            "uq_conversations_active_shipment",
            "shipment_id",
            unique=True,
            sqlite_where=text(f"state IN {ACTIVE_SQL}"),
            postgresql_where=text(f"state IN {ACTIVE_SQL}"),
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(32), nullable=False)
    shipment_id: Mapped[str] = mapped_column(ForeignKey("shipments.id"), nullable=False)
    awb: Mapped[str] = mapped_column(String(64), nullable=False)
    brand_id: Mapped[str | None] = mapped_column(ForeignKey("brands.id"), nullable=True)

    state: Mapped[str] = mapped_column(String(32), default="NEW", nullable=False)
    language: Mapped[str] = mapped_column(String(16), default="en", nullable=False)

    # Tokenised customer link: only the hash is stored
    link_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    link_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Per-conversation TMS API key for the grader hooks (Fernet-encrypted, never logged)
    tms_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Agent working memory (pending address, pending outcome, counters, operator notes)
    meta: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Structured outcome
    outcome_action: Mapped[str | None] = mapped_column(String(40), nullable=True)
    outcome_payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    outcome_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Reminder (at most one)
    reminder_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reminder_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    needs_attention: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    attention_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    assigned_operator_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    closed_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    messages: Mapped[list[Message]] = relationship(back_populates="conversation", lazy="noload")


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (Index("ix_messages_conversation_created", "conversation_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), nullable=False, index=True)
    direction: Mapped[str] = mapped_column(String(8), nullable=False)  # in | out
    sender: Mapped[str] = mapped_column(String(16), nullable=False)  # customer | agent | operator | system
    text: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    meta: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class WriteOperation(Base):
    """Persisted write ledger: one row per logical TMS write, saved before the request."""

    __tablename__ = "write_operations"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_write_operations_idempotency_key"),
        Index("ix_write_operations_tenant_awb", "tenant_id", "awb"),
        Index("ix_write_operations_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(32), nullable=False)
    awb: Mapped[str] = mapped_column(String(64), nullable=False)
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False)  # reattempt|address|payment_mode|rto|opt_out
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    # pending | in_flight | succeeded | failed | unknown
    verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    reconciled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class TimelineEvent(Base):
    """Append-only per-shipment history. Rows are never updated or deleted by the app."""

    __tablename__ = "timeline_events"
    __table_args__ = (Index("ix_timeline_tenant_awb_id", "tenant_id", "awb", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(32), nullable=False)
    awb: Mapped[str] = mapped_column(String(64), nullable=False)
    conversation_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    kind: Mapped[str] = mapped_column(String(48), nullable=False)
    actor: Mapped[str] = mapped_column(String(32), default="system", nullable=False)
    summary: Mapped[str] = mapped_column(String(400), default="", nullable=False)
    data: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class OptOut(Base):
    """Customer-level opt-out, keyed by a keyed hash of the phone number."""

    __tablename__ = "opt_outs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(32), nullable=False)
    phone_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    phone_masked: Mapped[str] = mapped_column(String(24), default="", nullable=False)
    reason: Mapped[str] = mapped_column(String(120), default="STOP", nullable=False)
    source: Mapped[str] = mapped_column(String(32), default="chat", nullable=False)
    awb: Mapped[str | None] = mapped_column(String(64), nullable=True)
    conversation_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), default="ops_agent", nullable=False)  # admin | ops_agent
    brand_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
