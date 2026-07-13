"""Resilient client for quote-service's POST /quote (docs/SDD.md section 6).

quote-service simulates a flaky legacy system (~20% hard failures, ~10% slow
responses by default). This client is the single place that absorbs that
instability: bounded timeouts, retry with backoff on infra failures, and a
circuit breaker so a sick backend doesn't get hammered by every conversation
at once.

Hard rule enforced by the type system, not just convention: cotar() only
ever returns one of three typed results. There is no code path anywhere
that lets a price reach the caller except via QuoteSuccess.data, copied
verbatim from a 200 response. Callers must not fabricate a price for any
other outcome.
"""
from __future__ import annotations

import asyncio
import os
import random
import time
import uuid
from datetime import datetime, timezone
from typing import Callable, Literal

import httpx
from pydantic import BaseModel, Field

QUOTE_SERVICE_URL = os.getenv("QUOTE_SERVICE_URL", "http://localhost:8000")
CONNECT_TIMEOUT = float(os.getenv("QUOTE_CONNECT_TIMEOUT", "2.0"))
# Deliberately shorter than quote-service's simulated 8s slow path (see
# docker-compose.yml QUOTE_SLOW_SECONDS): a "slow" response is treated the
# same as "down" rather than making the lead wait 8+ seconds. Revisit
# empirically if this proves too aggressive (docs/PLAN.md open items).
READ_TIMEOUT = float(os.getenv("QUOTE_READ_TIMEOUT", "4.0"))
MAX_RETRIES = int(os.getenv("QUOTE_MAX_RETRIES", "2"))
BACKOFF_BASE_SECONDS = float(os.getenv("QUOTE_BACKOFF_BASE", "0.5"))
CIRCUIT_FAILURE_THRESHOLD = int(os.getenv("QUOTE_CIRCUIT_THRESHOLD", "3"))
CIRCUIT_COOLDOWN_SECONDS = float(os.getenv("QUOTE_CIRCUIT_COOLDOWN", "30"))

_RETRYABLE_STATUS = {500, 502, 503}


class QuoteSuccess(BaseModel):
    data: dict


class QuoteRefused(BaseModel):
    """Business refusal (quote-service 422/400) - the service IS up and
    answered; this is a normal outcome, not an infra failure."""

    motivo: str


class QuoteUnavailable(BaseModel):
    """No successful response was obtained. reason is one of:
    "timeout", "connection_error", "http_5xx", "circuit_open"."""

    reason: str


QuoteResult = QuoteSuccess | QuoteRefused | QuoteUnavailable


class QuoteAttemptLog(BaseModel):
    """One individual HTTP attempt against quote-service (docs/SDD.md
    section 7's QuoteAttempt). A single cotar() call can produce several of
    these - one per retry - which is what makes the trace show *how* a
    result was reached, not just the final outcome."""

    id: str = Field(default_factory=lambda: f"qa_{uuid.uuid4().hex[:12]}")
    attempt_number: int
    http_status: int | None
    outcome: Literal["success", "refused", "error", "timeout"]
    latency_ms: float
    error: str | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


OnAttempt = Callable[[QuoteAttemptLog], None]


class _CircuitBreaker:
    def __init__(self, threshold: int, cooldown_seconds: float) -> None:
        self.threshold = threshold
        self.cooldown_seconds = cooldown_seconds
        self.consecutive_failures = 0
        self._opened_at: float | None = None

    def record_success(self) -> None:
        self.consecutive_failures = 0
        self._opened_at = None

    def record_failure(self) -> None:
        self.consecutive_failures += 1
        if self.consecutive_failures >= self.threshold and self._opened_at is None:
            self._opened_at = time.monotonic()

    @property
    def is_open(self) -> bool:
        if self._opened_at is None:
            return False
        if time.monotonic() - self._opened_at >= self.cooldown_seconds:
            # cooldown elapsed: half-open, let the next call attempt through
            return False
        return True


class QuoteClient:
    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = base_url or QUOTE_SERVICE_URL
        self.breaker = _CircuitBreaker(CIRCUIT_FAILURE_THRESHOLD, CIRCUIT_COOLDOWN_SECONDS)

    async def cotar(self, payload: dict, on_attempt: OnAttempt | None = None) -> QuoteResult:
        if self.breaker.is_open:
            return QuoteUnavailable(reason="circuit_open")

        timeout = httpx.Timeout(
            connect=CONNECT_TIMEOUT, read=READ_TIMEOUT, write=READ_TIMEOUT, pool=READ_TIMEOUT
        )
        last_reason = "retries_exhausted"

        for attempt in range(MAX_RETRIES + 1):
            attempt_number = attempt + 1
            t0 = time.monotonic()
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.post(f"{self.base_url}/quote", json=payload)
            except httpx.TimeoutException:
                last_reason = "timeout"
                self.breaker.record_failure()
                self._log_attempt(on_attempt, attempt_number, None, "timeout", t0, "read/connect timeout")
            except httpx.HTTPError as e:
                last_reason = "connection_error"
                self.breaker.record_failure()
                self._log_attempt(on_attempt, attempt_number, None, "error", t0, str(e))
            else:
                result, outcome = self._interpret_response(resp)
                self._log_attempt(on_attempt, attempt_number, resp.status_code, outcome, t0, None)
                if result is not None:
                    return result
                last_reason = f"http_{resp.status_code}"

            if self.breaker.is_open:
                return QuoteUnavailable(reason="circuit_open")
            if attempt < MAX_RETRIES:
                await self._sleep_backoff(attempt_number)

        return QuoteUnavailable(reason=last_reason)

    def _interpret_response(
        self, resp: httpx.Response
    ) -> tuple[QuoteResult | None, Literal["success", "refused", "error"]]:
        """Returns (final result or None if the caller should retry, outcome label)."""
        if resp.status_code == 200:
            self.breaker.record_success()
            return QuoteSuccess(data=resp.json()), "success"

        if resp.status_code == 422:
            self.breaker.record_success()
            motivo = resp.json().get("motivo", "Cotacao recusada.")
            return QuoteRefused(motivo=motivo), "refused"

        if resp.status_code == 400:
            # payload_invalido - our own bug (we validate fields before
            # calling), surfaced as a refusal rather than an infra failure.
            self.breaker.record_success()
            return QuoteRefused(motivo="Dados invalidos para cotacao."), "refused"

        # Retryable (5xx) or unexpected status: both treated as an infra
        # failure the caller may retry.
        self.breaker.record_failure()
        return None, "error"

    @staticmethod
    def _log_attempt(
        on_attempt: OnAttempt | None,
        attempt_number: int,
        http_status: int | None,
        outcome: Literal["success", "refused", "error", "timeout"],
        t0: float,
        error: str | None,
    ) -> None:
        if on_attempt is None:
            return
        latency_ms = (time.monotonic() - t0) * 1000
        on_attempt(
            QuoteAttemptLog(
                attempt_number=attempt_number,
                http_status=http_status,
                outcome=outcome,
                latency_ms=latency_ms,
                error=error,
            )
        )

    async def _sleep_backoff(self, attempt: int) -> None:
        delay = BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))
        jitter = random.uniform(0, delay * 0.3)
        await asyncio.sleep(delay + jitter)
