import httpx
import pytest

from tests.conftest import TEST_QUOTE_URL


def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_create_and_get_conversation(client):
    resp = client.post("/conversations")
    assert resp.status_code == 200
    conv_id = resp.json()["conversation_id"]

    resp2 = client.get(f"/conversations/{conv_id}")
    assert resp2.status_code == 200
    body = resp2.json()
    assert body["state"] == "greeting"
    assert body["missing_fields"] == ["idade", "veiculo_ano", "cep", "plano_id"]


def test_get_unknown_conversation_is_404(client):
    resp = client.get("/conversations/conv_nope")
    assert resp.status_code == 404


def test_post_message_unknown_conversation_is_404(client):
    resp = client.post("/conversations/conv_nope/messages", json={"body": "oi"})
    assert resp.status_code == 404


@pytest.mark.respx(base_url=TEST_QUOTE_URL)
def test_golden_path_via_http(client, fake_llm, respx_mock):
    respx_mock.post("/quote").mock(
        return_value=httpx.Response(
            200,
            json={
                "plano_id": "completo",
                "plano_nome": "Completo",
                "premio_mensal": 209.9,
                "franquia": 3000,
                "coberturas": ["colisao", "roubo", "furto"],
                "carencia": {"coberturas": [], "dias": 30},
            },
        )
    )
    fake_llm.queue({"idade": 35, "veiculo_ano": None, "cep": None, "plano_id": None, "data_inicio": None})
    fake_llm.queue(
        {"idade": None, "veiculo_ano": 2018, "cep": "01310-100", "plano_id": "completo", "data_inicio": None}
    )

    conv_id = client.post("/conversations").json()["conversation_id"]
    client.post(f"/conversations/{conv_id}/messages", json={"body": "tenho 35 anos"})
    resp = client.post(
        f"/conversations/{conv_id}/messages", json={"body": "kwid 2018, cep 01310-100, completo"}
    )
    body = resp.json()
    assert body["state"] == "closing"
    assert "R$" in body["reply"]

    events = client.get(f"/conversations/{conv_id}/events").json()["events"]
    types = [e["type"] for e in events]
    assert types.count("quote_attempt") == 1
    assert types.count("decision") == 1
    assert events[types.index("decision")]["data"]["type"] == "resolved"


@pytest.mark.respx(base_url=TEST_QUOTE_URL)
def test_infra_failure_via_http_never_states_a_price(client, fake_llm, respx_mock):
    respx_mock.post("/quote").mock(return_value=httpx.Response(500, json={"error": "upstream_unavailable"}))
    fake_llm.queue(
        {"idade": 40, "veiculo_ano": 2020, "cep": "20000-000", "plano_id": "essencial", "data_inicio": None}
    )

    conv_id = client.post("/conversations").json()["conversation_id"]
    resp = client.post(
        f"/conversations/{conv_id}/messages",
        json={"body": "40 anos, corolla 2020, cep 20000-000, essencial"},
    )
    body = resp.json()
    assert body["state"] == "handed_off"
    assert body["handoff_reason"] == "quote_service_unavailable"
    assert "R$" not in body["reply"]

    conv = client.get(f"/conversations/{conv_id}").json()
    assert all("R$" not in m["body"] for m in conv["messages"] if m["role"] == "agent")


def test_lead_requested_human_via_http(client, fake_llm):
    conv_id = client.post("/conversations").json()["conversation_id"]
    resp = client.post(
        f"/conversations/{conv_id}/messages", json={"body": "quero falar com um atendente"}
    )
    body = resp.json()
    assert body["state"] == "handed_off"
    assert body["handoff_reason"] == "lead_requested_human"


def test_pii_never_persisted_raw_via_http(client, fake_llm):
    conv_id = client.post("/conversations").json()["conversation_id"]
    client.post(
        f"/conversations/{conv_id}/messages",
        json={"body": "meu cpf e 950.301.049-76 e email joao@gmail.com"},
    )
    conv = client.get(f"/conversations/{conv_id}").json()
    lead_msg = next(m for m in conv["messages"] if m["role"] == "lead")
    assert "950.301.049-76" not in lead_msg["body"]
    assert "joao@gmail.com" not in lead_msg["body"]
    assert "[CPF]" in lead_msg["body"]
    assert "[EMAIL]" in lead_msg["body"]

    events = client.get(f"/conversations/{conv_id}/events").json()["events"]
    for ev in events:
        if ev["type"] == "message":
            assert "950.301.049-76" not in ev["data"]["body"]


def test_events_are_timestamp_ordered(client, fake_llm):
    conv_id = client.post("/conversations").json()["conversation_id"]
    client.post(f"/conversations/{conv_id}/messages", json={"body": "oi"})
    client.post(f"/conversations/{conv_id}/messages", json={"body": "tudo bem?"})

    events = client.get(f"/conversations/{conv_id}/events").json()["events"]
    timestamps = [e["timestamp"] for e in events]
    assert timestamps == sorted(timestamps)
    assert len(events) == 4  # 2 lead + 2 agent messages, no quoting reached
