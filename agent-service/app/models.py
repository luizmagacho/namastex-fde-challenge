from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

from .quote_client import QuoteAttemptLog

REQUIRED_FIELDS: tuple[str, ...] = ("idade", "veiculo_ano", "cep", "plano_id")

ConversationState = Literal[
    "greeting", "qualifying", "quoting", "closing", "handed_off"
]


class HandoffReason(str, Enum):
    """Explicit, typed handoff triggers - see docs/SDD.md section 5."""

    QUOTE_SERVICE_UNAVAILABLE = "quote_service_unavailable"
    LEAD_REQUESTED_HUMAN = "lead_requested_human"
    QUALIFICATION_STALLED = "qualification_stalled"
    AMBIGUOUS_OR_CONFLICTING_DATA = "ambiguous_or_conflicting_data"
    DISPUTED_REFUSAL = "disputed_refusal"
    SENSITIVE_CONTENT = "sensitive_content"


class LeadProfile(BaseModel):
    idade: int | None = None
    veiculo_ano: int | None = None
    cep: str | None = None
    plano_id: Literal["essencial", "completo", "premium"] | None = None
    data_inicio: str | None = None

    def missing_fields(self) -> list[str]:
        return [f for f in REQUIRED_FIELDS if getattr(self, f) is None]


class ExtractionConflict(BaseModel):
    field: str
    previous: object
    new: object


class Message(BaseModel):
    id: str
    conversation_id: str
    index: int
    role: Literal["lead", "agent"]
    body: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class Decision(BaseModel):
    """One resolved-or-handed-off event (docs/SDD.md section 7), persisted
    to its own SQLite table by store.py."""

    id: str = Field(default_factory=lambda: f"dec_{uuid.uuid4().hex[:12]}")
    type: Literal["resolved", "handed_off"]
    reason: str | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class Conversation(BaseModel):
    id: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    state: ConversationState = "greeting"
    profile: LeadProfile = Field(default_factory=LeadProfile)
    messages: list[Message] = Field(default_factory=list)
    decisions: list[Decision] = Field(default_factory=list)
    quote_attempts: list[QuoteAttemptLog] = Field(default_factory=list)
    # qualification_stalled bookkeeping (docs/SDD.md section 5): consecutive
    # qualifying turns that added no new field and raised no conflict.
    stall_count: int = 0
    # ambiguous_or_conflicting_data bookkeeping: unresolved conflicts seen
    # per field; a 2nd conflict on the same field triggers handoff.
    field_conflict_counts: dict[str, int] = Field(default_factory=dict)
    # disputed_refusal bookkeeping: set right after a business refusal: any
    # further lead message in this state is treated as pushback.
    dispute_pending: bool = False
    handoff_reason: str | None = None


class CreateConversationResponse(BaseModel):
    conversation_id: str


class SendMessageRequest(BaseModel):
    body: str


class SendMessageResponse(BaseModel):
    reply: str
    state: ConversationState
    profile: LeadProfile
    missing_fields: list[str]
    handoff_reason: str | None = None


class ConversationView(BaseModel):
    id: str
    created_at: datetime
    state: ConversationState
    profile: LeadProfile
    missing_fields: list[str]
    handoff_reason: str | None
    messages: list[Message]
    decisions: list[Decision]


class EventItem(BaseModel):
    """One entry in the merged, timestamp-ordered trace returned by
    GET /conversations/{id}/events (docs/SDD.md section 7) - the artifact
    that answers "da pra rastrear o que aconteceu?"."""

    type: Literal["message", "quote_attempt", "decision"]
    timestamp: datetime
    data: dict


class EventsView(BaseModel):
    conversation_id: str
    events: list[EventItem]
