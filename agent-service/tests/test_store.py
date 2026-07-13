import pytest

import app.store as store_module
from app.models import Decision
from app.quote_client import QuoteAttemptLog
from app.store import ConversationNotFound, ConversationStore


@pytest.fixture
def store(tmp_path):
    s = ConversationStore(db_path=str(tmp_path / "t.db"))
    yield s
    s.close()


def test_create_and_get_roundtrip(store):
    conv = store.create()
    assert conv.state == "greeting"
    loaded = store.get(conv.id)
    assert loaded.id == conv.id
    assert loaded.messages == []
    assert loaded.decisions == []
    assert loaded.quote_attempts == []


def test_get_missing_conversation_raises(store):
    with pytest.raises(ConversationNotFound):
        store.get("conv_does_not_exist")


def test_append_message_masks_pii_before_write_by_default(store):
    conv = store.create()
    msg = store.append_message(conv.id, "lead", "meu cpf e 950.301.049-76")
    assert "[CPF]" in msg.body
    assert "950.301.049-76" not in msg.body

    reloaded = store.get(conv.id)
    assert "[CPF]" in reloaded.messages[0].body
    assert "950.301.049-76" not in reloaded.messages[0].body


def test_persist_raw_pii_flag_stores_unmasked_text(store, monkeypatch):
    monkeypatch.setattr(store_module, "PERSIST_RAW_PII", True)
    conv = store.create()
    msg = store.append_message(conv.id, "lead", "meu cpf e 950.301.049-76")
    assert "950.301.049-76" in msg.body


def test_append_message_indexes_sequentially(store):
    conv = store.create()
    m0 = store.append_message(conv.id, "lead", "oi")
    m1 = store.append_message(conv.id, "agent", "ola")
    assert m0.index == 0
    assert m1.index == 1


def test_append_message_on_missing_conversation_raises(store):
    with pytest.raises(ConversationNotFound):
        store.append_message("conv_nope", "lead", "oi")


def test_decisions_persist_and_reload_in_order(store):
    conv = store.create()
    store.append_decision(conv.id, Decision(type="resolved"))
    store.append_decision(conv.id, Decision(type="handed_off", reason="lead_requested_human"))
    reloaded = store.get(conv.id)
    assert [d.type for d in reloaded.decisions] == ["resolved", "handed_off"]
    assert reloaded.decisions[1].reason == "lead_requested_human"


def test_quote_attempts_persist_and_reload(store):
    conv = store.create()
    store.append_quote_attempt(
        conv.id, QuoteAttemptLog(attempt_number=1, http_status=500, outcome="error", latency_ms=12.0)
    )
    store.append_quote_attempt(
        conv.id, QuoteAttemptLog(attempt_number=2, http_status=200, outcome="success", latency_ms=8.0)
    )
    reloaded = store.get(conv.id)
    assert len(reloaded.quote_attempts) == 2
    assert reloaded.quote_attempts[0].outcome == "error"
    assert reloaded.quote_attempts[1].outcome == "success"


def test_save_persists_mutable_fields(store):
    conv = store.create()
    conv.state = "closing"
    conv.profile.idade = 35
    conv.handoff_reason = None
    conv.stall_count = 2
    store.save(conv)

    reloaded = store.get(conv.id)
    assert reloaded.state == "closing"
    assert reloaded.profile.idade == 35
    assert reloaded.stall_count == 2


def test_save_on_missing_conversation_raises(store):
    from app.models import Conversation

    ghost = Conversation(id="conv_ghost")
    with pytest.raises(ConversationNotFound):
        store.save(ghost)
