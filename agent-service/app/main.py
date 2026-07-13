"""AutoSeguro WhatsApp sales agent (FastAPI).

Full scope through Phase 7 (docs/PLAN.md): qualify -> quote -> decide via
state_machine.py, a resilient quote_client.py, an explicit handoff policy,
SQLite-backed traceability (store.py), and PII masking on everything that
gets persisted or sent to the LLM.

state_machine.py stays persistence-free - it only mutates the in-memory
`conv` object. This module is the only place that talks to the store,
persisting once per request: messages as they're appended (store already
does that), then whatever new decisions/quote_attempts state_machine added
during this turn, then the conversation's own mutable fields via store.save.
"""
from __future__ import annotations

from fastapi import FastAPI, HTTPException

from .llm_client import LlmClient
from .models import (
    ConversationView,
    CreateConversationResponse,
    EventItem,
    EventsView,
    SendMessageRequest,
    SendMessageResponse,
)
from .quote_client import QuoteClient
from .state_machine import handle_message
from .store import ConversationNotFound, ConversationStore

app = FastAPI(title="AutoSeguro Agent API", version="0.3.0")
store = ConversationStore()
llm_client = LlmClient()
quote_client = QuoteClient()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/conversations", response_model=CreateConversationResponse)
def create_conversation():
    conv = store.create()
    return CreateConversationResponse(conversation_id=conv.id)


@app.get("/conversations/{conversation_id}", response_model=ConversationView)
def get_conversation(conversation_id: str):
    conv = _get_or_404(conversation_id)
    return ConversationView(
        id=conv.id,
        created_at=conv.created_at,
        state=conv.state,
        profile=conv.profile,
        missing_fields=conv.profile.missing_fields(),
        handoff_reason=conv.handoff_reason,
        messages=conv.messages,
        decisions=conv.decisions,
    )


@app.get("/conversations/{conversation_id}/events", response_model=EventsView)
def get_conversation_events(conversation_id: str):
    conv = _get_or_404(conversation_id)
    events: list[EventItem] = []
    events += [
        EventItem(type="message", timestamp=m.timestamp, data=m.model_dump(mode="json"))
        for m in conv.messages
    ]
    events += [
        EventItem(type="decision", timestamp=d.timestamp, data=d.model_dump(mode="json"))
        for d in conv.decisions
    ]
    events += [
        EventItem(type="quote_attempt", timestamp=a.timestamp, data=a.model_dump(mode="json"))
        for a in conv.quote_attempts
    ]
    events.sort(key=lambda e: e.timestamp)
    return EventsView(conversation_id=conv.id, events=events)


@app.post("/conversations/{conversation_id}/messages", response_model=SendMessageResponse)
async def post_message(conversation_id: str, req: SendMessageRequest):
    conv = _get_or_404(conversation_id)

    store.append_message(conversation_id, "lead", req.body)

    decisions_before = len(conv.decisions)
    attempts_before = len(conv.quote_attempts)

    reply = await handle_message(conv, req.body, llm_client, quote_client)

    store.append_message(conversation_id, "agent", reply)
    for decision in conv.decisions[decisions_before:]:
        store.append_decision(conversation_id, decision)
    for attempt in conv.quote_attempts[attempts_before:]:
        store.append_quote_attempt(conversation_id, attempt)
    store.save(conv)

    return SendMessageResponse(
        reply=reply,
        state=conv.state,
        profile=conv.profile,
        missing_fields=conv.profile.missing_fields(),
        handoff_reason=conv.handoff_reason,
    )


def _get_or_404(conversation_id: str):
    try:
        return store.get(conversation_id)
    except ConversationNotFound:
        raise HTTPException(status_code=404, detail="conversation not found")
