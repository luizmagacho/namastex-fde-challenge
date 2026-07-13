import httpx
import pytest
import respx

from app.models import Conversation, HandoffReason
from app.quote_client import QuoteClient
from app.state_machine import handle_message
from tests.conftest import FakeLlm

URL = "http://test-quote"


def _qc() -> QuoteClient:
    return QuoteClient(base_url=URL)


@pytest.mark.respx(base_url=URL)
async def test_golden_path_reaches_closing_with_quote(respx_mock):
    respx_mock.post("/quote").mock(
        return_value=httpx.Response(
            200,
            json={
                "plano_id": "completo",
                "plano_nome": "Completo",
                "premio_mensal": 209.9,
                "franquia": 3000,
                "coberturas": ["colisao", "roubo", "furto"],
                "carencia": {"coberturas": ["roubo", "furto"], "dias": 30},
            },
        )
    )
    conv = Conversation(id="c1")
    llm = FakeLlm(
        [
            {"idade": 35, "veiculo_ano": None, "cep": None, "plano_id": None, "data_inicio": None},
            {"idade": None, "veiculo_ano": 2018, "cep": "01310-100", "plano_id": "completo", "data_inicio": None},
        ]
    )
    await handle_message(conv, "tenho 35 anos", llm, _qc())
    reply = await handle_message(conv, "kwid 2018, cep 01310-100, completo", llm, _qc())

    assert conv.state == "closing"
    assert "R$" in reply and "Completo" in reply
    assert len(conv.decisions) == 1 and conv.decisions[0].type == "resolved"
    assert len(conv.quote_attempts) == 1 and conv.quote_attempts[0].outcome == "success"


@pytest.mark.respx(base_url=URL)
async def test_infra_failure_hands_off_without_fabricating_price(respx_mock):
    respx_mock.post("/quote").mock(return_value=httpx.Response(500, json={"error": "upstream_unavailable"}))
    conv = Conversation(id="c2")
    llm = FakeLlm([{"idade": 40, "veiculo_ano": 2020, "cep": "20000-000", "plano_id": "essencial", "data_inicio": None}])
    reply = await handle_message(conv, "40 anos, corolla 2020, cep 20000-000, essencial", llm, _qc())

    assert conv.state == "handed_off"
    assert conv.handoff_reason == HandoffReason.QUOTE_SERVICE_UNAVAILABLE.value
    assert "R$" not in reply, f"must never state a price on infra failure: {reply!r}"
    assert len(conv.quote_attempts) >= 1
    assert all(a.outcome != "success" for a in conv.quote_attempts)


@pytest.mark.respx(base_url=URL)
async def test_business_refusal_accepted_then_disputed(respx_mock):
    respx_mock.post("/quote").mock(
        return_value=httpx.Response(422, json={"error": "cotacao_recusada", "motivo": "Idade acima do limite."})
    )
    conv = Conversation(id="c3")
    llm = FakeLlm([{"idade": 80, "veiculo_ano": 2020, "cep": "20000-000", "plano_id": "essencial", "data_inicio": None}])
    r1 = await handle_message(conv, "80 anos, corolla 2020, cep 20000-000, essencial", llm, _qc())
    assert conv.state == "closing"
    assert conv.dispute_pending
    assert "Idade acima do limite" in r1

    r2 = await handle_message(conv, "mas eu preciso desse seguro", llm, _qc())
    assert conv.state == "handed_off"
    assert conv.handoff_reason == HandoffReason.DISPUTED_REFUSAL.value


async def test_lead_requests_human_interrupts_immediately():
    conv = Conversation(id="c4")
    reply = await handle_message(conv, "quero falar com um atendente humano", FakeLlm(), _qc())
    assert conv.state == "handed_off"
    assert conv.handoff_reason == HandoffReason.LEAD_REQUESTED_HUMAN.value
    assert conv.quote_attempts == [], "must not have called quote-service at all"


async def test_sensitive_content_interrupts_immediately():
    conv = Conversation(id="c5")
    await handle_message(conv, "isso e uma fraude, vou no procon", FakeLlm(), _qc())
    assert conv.state == "handed_off"
    assert conv.handoff_reason == HandoffReason.SENSITIVE_CONTENT.value


async def test_qualification_stalled_after_three_unproductive_turns():
    conv = Conversation(id="c6")
    llm = FakeLlm(
        [
            {"idade": None, "veiculo_ano": None, "cep": None, "plano_id": None, "data_inicio": None},
            {"idade": None, "veiculo_ano": None, "cep": None, "plano_id": None, "data_inicio": None},
            {"idade": None, "veiculo_ano": None, "cep": None, "plano_id": None, "data_inicio": None},
        ]
    )
    await handle_message(conv, "sei la", llm, _qc())
    await handle_message(conv, "nao sei", llm, _qc())
    await handle_message(conv, "vc que sabe", llm, _qc())
    assert conv.state == "handed_off"
    assert conv.handoff_reason == HandoffReason.QUALIFICATION_STALLED.value


async def test_ambiguous_conflicting_data_after_second_conflict():
    conv = Conversation(id="c7")
    llm = FakeLlm(
        [
            {"idade": 35, "veiculo_ano": None, "cep": None, "plano_id": None, "data_inicio": None},
            {"idade": 45, "veiculo_ano": None, "cep": None, "plano_id": None, "data_inicio": None},
            {"idade": 50, "veiculo_ano": None, "cep": None, "plano_id": None, "data_inicio": None},
        ]
    )
    await handle_message(conv, "tenho 35 anos", llm, _qc())
    r2 = await handle_message(conv, "ah, na verdade 45", llm, _qc())
    assert conv.state == "qualifying", "1st conflict should ask a clarifying question, not hand off"
    assert "?" in r2

    await handle_message(conv, "quer dizer, 50", llm, _qc())
    assert conv.state == "handed_off"
    assert conv.handoff_reason == HandoffReason.AMBIGUOUS_OR_CONFLICTING_DATA.value


async def test_message_after_handoff_gets_canned_reply_and_no_new_state():
    conv = Conversation(id="c8")
    conv.state = "handed_off"
    conv.handoff_reason = HandoffReason.LEAD_REQUESTED_HUMAN.value
    reply = await handle_message(conv, "oi, ainda ai?", FakeLlm(), _qc())
    assert conv.state == "handed_off"
    assert "consultor" in reply.lower()


async def test_missing_fields_reply_lists_only_whats_missing():
    conv = Conversation(id="c9")
    llm = FakeLlm([{"idade": 35, "veiculo_ano": None, "cep": None, "plano_id": None, "data_inicio": None}])
    reply = await handle_message(conv, "tenho 35 anos", llm, _qc())
    assert conv.profile.idade == 35
    assert conv.profile.missing_fields() == ["veiculo_ano", "cep", "plano_id"]
    assert "sua idade" not in reply, "already-known field must not be re-asked"
    assert "ano do veiculo" in reply
    assert "CEP" in reply
