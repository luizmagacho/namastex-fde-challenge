import httpx
import pytest
import respx

from app.quote_client import QuoteClient, QuoteRefused, QuoteSuccess, QuoteUnavailable

URL = "http://test-quote"
PAYLOAD = {"plano_id": "essencial", "idade": 30, "veiculo_ano": 2020, "cep": "20000-000"}


def _client() -> QuoteClient:
    return QuoteClient(base_url=URL)


@pytest.mark.respx(base_url=URL)
async def test_success_on_first_try(respx_mock):
    route = respx_mock.post("/quote").mock(return_value=httpx.Response(200, json={"premio_mensal": 100.0}))
    result = await _client().cotar(PAYLOAD)
    assert isinstance(result, QuoteSuccess)
    assert result.data == {"premio_mensal": 100.0}
    assert route.call_count == 1


@pytest.mark.respx(base_url=URL)
async def test_retries_then_succeeds(respx_mock):
    route = respx_mock.post("/quote").mock(
        side_effect=[
            httpx.Response(500, json={"error": "upstream_unavailable"}),
            httpx.Response(200, json={"premio_mensal": 100.0}),
        ]
    )
    result = await _client().cotar(PAYLOAD)
    assert isinstance(result, QuoteSuccess)
    assert route.call_count == 2


@pytest.mark.respx(base_url=URL)
async def test_exhausts_retries_returns_unavailable(respx_mock):
    route = respx_mock.post("/quote").mock(return_value=httpx.Response(503, json={"error": "upstream_unavailable"}))
    qc = _client()
    result = await qc.cotar(PAYLOAD)
    assert isinstance(result, QuoteUnavailable)
    # MAX_RETRIES=2 by default -> 3 total attempts, unless the breaker opened first
    assert route.call_count <= 3


@pytest.mark.respx(base_url=URL)
async def test_timeout_treated_as_infra_failure(respx_mock):
    respx_mock.post("/quote").mock(side_effect=httpx.ReadTimeout("slow"))
    result = await _client().cotar(PAYLOAD)
    assert isinstance(result, QuoteUnavailable)
    assert result.reason in ("timeout", "circuit_open")


@pytest.mark.respx(base_url=URL)
async def test_refusal_not_retried_and_does_not_open_breaker(respx_mock):
    route = respx_mock.post("/quote").mock(
        return_value=httpx.Response(422, json={"error": "cotacao_recusada", "motivo": "Idade acima do limite."})
    )
    qc = _client()
    result = await qc.cotar(PAYLOAD)
    assert isinstance(result, QuoteRefused)
    assert result.motivo == "Idade acima do limite."
    assert route.call_count == 1
    assert qc.breaker.consecutive_failures == 0


@pytest.mark.respx(base_url=URL)
async def test_payload_invalido_treated_as_refusal(respx_mock):
    respx_mock.post("/quote").mock(return_value=httpx.Response(400, json={"error": "payload_invalido"}))
    result = await _client().cotar(PAYLOAD)
    assert isinstance(result, QuoteRefused)


@pytest.mark.respx(base_url=URL)
async def test_circuit_breaker_opens_and_fails_fast(respx_mock):
    route = respx_mock.post("/quote").mock(return_value=httpx.Response(500))
    qc = _client()
    qc.breaker.threshold = 1  # low threshold so this test doesn't need many attempts
    qc.breaker.cooldown_seconds = 60

    r1 = await qc.cotar(PAYLOAD)
    assert isinstance(r1, QuoteUnavailable)
    calls_after_first = route.call_count
    assert qc.breaker.is_open

    r2 = await qc.cotar(PAYLOAD)
    assert r2 == QuoteUnavailable(reason="circuit_open")
    assert route.call_count == calls_after_first, "circuit-open call must not hit the network"


@pytest.mark.respx(base_url=URL)
async def test_on_attempt_callback_logs_each_http_attempt(respx_mock):
    respx_mock.post("/quote").mock(
        side_effect=[
            httpx.Response(500, json={}),
            httpx.Response(200, json={"premio_mensal": 100.0}),
        ]
    )
    attempts = []
    result = await _client().cotar(PAYLOAD, on_attempt=attempts.append)
    assert isinstance(result, QuoteSuccess)
    assert len(attempts) == 2
    assert attempts[0].outcome == "error" and attempts[0].http_status == 500
    assert attempts[1].outcome == "success" and attempts[1].http_status == 200
    assert attempts[0].attempt_number == 1
    assert attempts[1].attempt_number == 2
