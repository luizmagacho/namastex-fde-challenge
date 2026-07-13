from __future__ import annotations

import os
import tempfile

# Must run before `import app.main` below: app/main.py builds a module-level
# ConversationStore() at import time using AGENT_DB_PATH, which would
# otherwise create/write a real agent.db in the repo directory as a side
# effect of merely importing the app - every actual test redirects storage
# via the `client`/`test_store` fixtures, but that's too late to stop this
# one from being created on collection.
os.environ.setdefault("AGENT_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="agent-test-db-"), "unused.db"))

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.llm_client import LlmClient
from app.quote_client import QuoteClient
from app.store import ConversationStore

TEST_QUOTE_URL = "http://test-quote-service"


class FakeLlm(LlmClient):
    """Test double: queue exact chat_json() return values in call order.

    With no queue, chat_json() returns an all-null extraction - useful for
    tests that must never extract anything (e.g. handoff-override tests)."""

    def __init__(self, responses: list[dict] | None = None) -> None:
        self.api_key = "fake"
        self.provider = "fake"
        self.model = "fake"
        self.base_url = "http://fake"
        self._responses = list(responses) if responses is not None else None

    def queue(self, response: dict) -> None:
        if self._responses is None:
            self._responses = []
        self._responses.append(response)

    async def chat_json(self, system: str, user: str, max_tokens: int = 1024) -> dict:
        if self._responses is not None:
            if not self._responses:
                raise AssertionError("FakeLlm: no more scripted responses queued")
            return self._responses.pop(0)
        return {
            "idade": None,
            "veiculo_ano": None,
            "cep": None,
            "plano_id": None,
            "data_inicio": None,
        }


@pytest.fixture
def fake_llm() -> FakeLlm:
    return FakeLlm()


@pytest.fixture
def test_store(tmp_path):
    store = ConversationStore(db_path=str(tmp_path / "test.db"))
    yield store
    store.close()


@pytest.fixture
def test_quote_client() -> QuoteClient:
    return QuoteClient(base_url=TEST_QUOTE_URL)


@pytest.fixture
def client(monkeypatch, test_store, fake_llm, test_quote_client):
    """FastAPI TestClient wired with an isolated store/llm/quote_client per
    test, so tests never touch the real filesystem/LLM/quote-service and
    never see each other's data."""
    monkeypatch.setattr(main_module, "store", test_store)
    monkeypatch.setattr(main_module, "llm_client", fake_llm)
    monkeypatch.setattr(main_module, "quote_client", test_quote_client)
    with TestClient(main_module.app) as c:
        yield c
