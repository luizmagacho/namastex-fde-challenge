import httpx
import pytest
import respx

from app.llm_client import LlmClient, LlmNotConfigured, LlmResponseError

URL = "http://test-llm"


def _client() -> LlmClient:
    c = LlmClient()
    c.api_key = "fake-key"
    c.base_url = URL
    c.model = "test-model"
    return c


async def test_raises_when_not_configured():
    c = LlmClient()
    c.api_key = None
    with pytest.raises(LlmNotConfigured):
        await c.chat_json("sys", "user")


@pytest.mark.respx(base_url=URL)
async def test_parses_json_content(respx_mock):
    respx_mock.post("/chat/completions").mock(
        return_value=httpx.Response(
            200, json={"choices": [{"message": {"content": '{"idade": 35}'}}]}
        )
    )
    result = await _client().chat_json("sys", "user")
    assert result == {"idade": 35}


@pytest.mark.respx(base_url=URL)
async def test_extracts_json_even_with_surrounding_text(respx_mock):
    respx_mock.post("/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={"choices": [{"message": {"content": 'here is the json: {"idade": 35} thanks'}}]},
        )
    )
    result = await _client().chat_json("sys", "user")
    assert result == {"idade": 35}


@pytest.mark.respx(base_url=URL)
async def test_malformed_json_raises_typed_error(respx_mock):
    respx_mock.post("/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": "not json at all"}}]})
    )
    with pytest.raises(LlmResponseError):
        await _client().chat_json("sys", "user")


@pytest.mark.respx(base_url=URL)
async def test_empty_content_raises_typed_error(respx_mock):
    respx_mock.post("/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": "  "}}]})
    )
    with pytest.raises(LlmResponseError):
        await _client().chat_json("sys", "user")


@pytest.mark.respx(base_url=URL)
async def test_unexpected_response_shape_raises_typed_error(respx_mock):
    respx_mock.post("/chat/completions").mock(return_value=httpx.Response(200, json={"unexpected": "shape"}))
    with pytest.raises(LlmResponseError):
        await _client().chat_json("sys", "user")


@pytest.mark.respx(base_url=URL)
async def test_provider_error_status_raises_typed_error(respx_mock):
    respx_mock.post("/chat/completions").mock(return_value=httpx.Response(429, text="rate limited"))
    with pytest.raises(LlmResponseError):
        await _client().chat_json("sys", "user")


@pytest.mark.respx(base_url=URL)
async def test_network_error_is_wrapped_not_leaked(respx_mock):
    respx_mock.post("/chat/completions").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(LlmResponseError):
        await _client().chat_json("sys", "user")
