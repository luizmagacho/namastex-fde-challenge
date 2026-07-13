"""OpenAI-compatible chat-completions client for open-weight models.

Mirrors the LlmService pattern used in the author's lmfit-api project: same
env-var contract (LLM_PROVIDER / LLM_API_KEY / LLM_MODEL / LLM_BASE_URL),
same set of free/open-weight-serving providers, all speaking the OpenAI
chat-completions shape. Defaults to Groq's free tier.
"""
from __future__ import annotations

import json
import os

import httpx

PROVIDER_BASE_URLS: dict[str, str] = {
    "groq": "https://api.groq.com/openai/v1",
    "together": "https://api.together.xyz/v1",
    "deepinfra": "https://api.deepinfra.com/v1/openai",
    "openrouter": "https://openrouter.ai/api/v1",
}

DEFAULT_MODELS: dict[str, str] = {
    "groq": "llama-3.3-70b-versatile",
}


class LlmNotConfigured(Exception):
    pass


class LlmResponseError(Exception):
    pass


def _extract_json(raw: str) -> str:
    """Pulls the first balanced-looking {...} out of a response, in case the
    provider ignores the json_object response_format instruction."""
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        return raw[start : end + 1]
    return raw


class LlmClient:
    def __init__(self) -> None:
        self.provider = os.getenv("LLM_PROVIDER", "groq")
        self.api_key = os.getenv("LLM_API_KEY")
        self.model = os.getenv("LLM_MODEL") or DEFAULT_MODELS.get(
            self.provider, DEFAULT_MODELS["groq"]
        )
        self.base_url = os.getenv("LLM_BASE_URL") or PROVIDER_BASE_URLS.get(
            self.provider, PROVIDER_BASE_URLS["groq"]
        )

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    async def chat_json(self, system: str, user: str, max_tokens: int = 1024) -> dict:
        """Calls the chat-completions endpoint in JSON mode and returns the
        parsed object. Raises LlmNotConfigured / LlmResponseError on failure
        - callers must not assume a value comes back."""
        if not self.api_key:
            raise LlmNotConfigured("LLM_API_KEY not configured")

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": self.model,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": user},
                        ],
                        "temperature": 0.1,
                        "max_tokens": max_tokens,
                        "response_format": {"type": "json_object"},
                    },
                )
        except httpx.HTTPError as e:
            raise LlmResponseError(f"LLM provider request failed: {e}") from e

        if resp.status_code >= 400:
            raise LlmResponseError(f"LLM provider returned {resp.status_code}: {resp.text[:500]}")

        data = resp.json()
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError) as e:
            raise LlmResponseError(f"Unexpected LLM response shape: {data!r}") from e

        if not isinstance(content, str) or not content.strip():
            raise LlmResponseError("Empty LLM response")

        try:
            return json.loads(_extract_json(content))
        except json.JSONDecodeError as e:
            raise LlmResponseError(f"LLM did not return valid JSON: {content!r}") from e
