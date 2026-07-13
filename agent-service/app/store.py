"""SQLite-backed conversation store (docs/SDD.md section 7).

Four tables, each row id'd and timestamped, so every message/quote
attempt/decision in a conversation can be traced: conversations, messages,
decisions, quote_attempts. state_machine.py stays persistence-free - it only
mutates the in-memory Conversation object handed to it; main.py is the sole
place responsible for reading/writing the store, once per request.

A single sqlite3 connection is reused across requests (check_same_thread=
False): fine for this take-home's single-process demo scale, not meant to
survive real concurrent write load - see docs/SDD.md section 10.
"""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import datetime

from .models import Conversation, Decision, LeadProfile, Message
from .pii import mask as mask_pii
from .quote_client import QuoteAttemptLog

DB_PATH = os.getenv("AGENT_DB_PATH", "agent.db")
# Local-debugging-only override (docs/SDD.md section 8): when unset/false
# (the default, and the only mode wired into docker-compose.yml), inbound
# message text is masked BEFORE it is ever written to disk - the raw body
# never touches the database.
PERSIST_RAW_PII = os.getenv("PERSIST_RAW_PII", "false").lower() == "true"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    state TEXT NOT NULL,
    profile_json TEXT NOT NULL,
    stall_count INTEGER NOT NULL DEFAULT 0,
    field_conflict_counts_json TEXT NOT NULL DEFAULT '{}',
    dispute_pending INTEGER NOT NULL DEFAULT 0,
    handoff_reason TEXT
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    idx INTEGER NOT NULL,
    role TEXT NOT NULL,
    body TEXT NOT NULL,
    timestamp TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, idx);

CREATE TABLE IF NOT EXISTS decisions (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    type TEXT NOT NULL,
    reason TEXT,
    timestamp TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_decisions_conv ON decisions(conversation_id, timestamp);

CREATE TABLE IF NOT EXISTS quote_attempts (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    attempt_number INTEGER NOT NULL,
    http_status INTEGER,
    outcome TEXT NOT NULL,
    latency_ms REAL NOT NULL,
    error TEXT,
    timestamp TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_quote_attempts_conv ON quote_attempts(conversation_id, timestamp);
"""


class ConversationNotFound(Exception):
    pass


class ConversationStore:
    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path if db_path is not None else DB_PATH
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # --- conversations -----------------------------------------------

    def create(self) -> Conversation:
        conv = Conversation(id=f"conv_{uuid.uuid4().hex[:12]}")
        self._conn.execute(
            "INSERT INTO conversations "
            "(id, created_at, state, profile_json, stall_count, field_conflict_counts_json, "
            "dispute_pending, handoff_reason) VALUES (?,?,?,?,?,?,?,?)",
            (
                conv.id,
                conv.created_at.isoformat(),
                conv.state,
                conv.profile.model_dump_json(),
                conv.stall_count,
                json.dumps(conv.field_conflict_counts),
                int(conv.dispute_pending),
                conv.handoff_reason,
            ),
        )
        self._conn.commit()
        return conv

    def get(self, conversation_id: str) -> Conversation:
        row = self._conn.execute(
            "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        if row is None:
            raise ConversationNotFound(conversation_id)

        conv = Conversation(
            id=row["id"],
            created_at=datetime.fromisoformat(row["created_at"]),
            state=row["state"],
            profile=LeadProfile.model_validate_json(row["profile_json"]),
            stall_count=row["stall_count"],
            field_conflict_counts=json.loads(row["field_conflict_counts_json"]),
            dispute_pending=bool(row["dispute_pending"]),
            handoff_reason=row["handoff_reason"],
        )
        conv.messages = self._load_messages(conversation_id)
        conv.decisions = self._load_decisions(conversation_id)
        conv.quote_attempts = self._load_quote_attempts(conversation_id)
        return conv

    def save(self, conv: Conversation) -> None:
        """Persists the mutable top-level fields (state/profile/handoff
        bookkeeping). Messages/decisions/quote attempts are appended
        immediately via their own methods, not re-written here."""
        cur = self._conn.execute(
            "UPDATE conversations SET state=?, profile_json=?, stall_count=?, "
            "field_conflict_counts_json=?, dispute_pending=?, handoff_reason=? WHERE id=?",
            (
                conv.state,
                conv.profile.model_dump_json(),
                conv.stall_count,
                json.dumps(conv.field_conflict_counts),
                int(conv.dispute_pending),
                conv.handoff_reason,
                conv.id,
            ),
        )
        if cur.rowcount == 0:
            raise ConversationNotFound(conv.id)
        self._conn.commit()

    # --- messages -------------------------------------------------------

    def append_message(self, conversation_id: str, role: str, body: str) -> Message:
        index = self.get_message_count(conversation_id)
        if index is None:
            raise ConversationNotFound(conversation_id)
        redacted = mask_pii(body)
        stored_body = body if PERSIST_RAW_PII else redacted
        msg = Message(
            id=f"msg_{uuid.uuid4().hex[:12]}",
            conversation_id=conversation_id,
            index=index,
            role=role,
            body=stored_body,
        )
        self._conn.execute(
            "INSERT INTO messages (id, conversation_id, idx, role, body, timestamp) VALUES (?,?,?,?,?,?)",
            (msg.id, conversation_id, index, role, stored_body, msg.timestamp.isoformat()),
        )
        self._conn.commit()
        return msg

    def get_message_count(self, conversation_id: str) -> int | None:
        exists = self._conn.execute(
            "SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        if exists is None:
            return None
        (count,) = self._conn.execute(
            "SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (conversation_id,)
        ).fetchone()
        return count

    def _load_messages(self, conversation_id: str) -> list[Message]:
        rows = self._conn.execute(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY idx", (conversation_id,)
        ).fetchall()
        return [
            Message(
                id=r["id"],
                conversation_id=r["conversation_id"],
                index=r["idx"],
                role=r["role"],
                body=r["body"],
                timestamp=datetime.fromisoformat(r["timestamp"]),
            )
            for r in rows
        ]

    # --- decisions --------------------------------------------------

    def append_decision(self, conversation_id: str, decision: Decision) -> None:
        self._conn.execute(
            "INSERT INTO decisions (id, conversation_id, type, reason, timestamp) VALUES (?,?,?,?,?)",
            (decision.id, conversation_id, decision.type, decision.reason, decision.timestamp.isoformat()),
        )
        self._conn.commit()

    def _load_decisions(self, conversation_id: str) -> list[Decision]:
        rows = self._conn.execute(
            "SELECT * FROM decisions WHERE conversation_id = ? ORDER BY timestamp", (conversation_id,)
        ).fetchall()
        return [
            Decision(
                id=r["id"],
                type=r["type"],
                reason=r["reason"],
                timestamp=datetime.fromisoformat(r["timestamp"]),
            )
            for r in rows
        ]

    # --- quote attempts -----------------------------------------------

    def append_quote_attempt(self, conversation_id: str, attempt: QuoteAttemptLog) -> None:
        self._conn.execute(
            "INSERT INTO quote_attempts "
            "(id, conversation_id, attempt_number, http_status, outcome, latency_ms, error, timestamp) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                attempt.id,
                conversation_id,
                attempt.attempt_number,
                attempt.http_status,
                attempt.outcome,
                attempt.latency_ms,
                attempt.error,
                attempt.timestamp.isoformat(),
            ),
        )
        self._conn.commit()

    def _load_quote_attempts(self, conversation_id: str) -> list[QuoteAttemptLog]:
        rows = self._conn.execute(
            "SELECT * FROM quote_attempts WHERE conversation_id = ? ORDER BY timestamp",
            (conversation_id,),
        ).fetchall()
        return [
            QuoteAttemptLog(
                id=r["id"],
                attempt_number=r["attempt_number"],
                http_status=r["http_status"],
                outcome=r["outcome"],
                latency_ms=r["latency_ms"],
                error=r["error"],
                timestamp=datetime.fromisoformat(r["timestamp"]),
            )
            for r in rows
        ]
