# Test Design Document — Unit & Integration Tests

Companion to [SDD.md](./SDD.md). Describes the test strategy for `agent-service`; nothing
is implemented yet (see [PLAN.md § Phase 9](./PLAN.md#phase-9--tests)).

## 1. Goals

- Prove the two hard requirements from the README are actually met, not just plausible:
  1. the agent never fabricates a price when `/quote` fails, and
  2. the handoff criteria fire exactly on the documented rules (§5 of SDD.md), not on vibes.
- Make the flaky `quote-service` deterministic in tests via `QUOTE_SEED` / `QUOTE_FAILURE_RATE=0` / `QUOTE_FAILURE_RATE=1` env overrides it already exposes — no test should be flaky because of the intentional randomness in the mock API.
- Keep the LLM out of the critical assertions where possible (mock `llm_client` in unit tests) so tests are fast, free, and deterministic; reserve real-LLM calls for a small number of integration tests explicitly marked as such.

## 2. Tooling

- `pytest` + `pytest-asyncio` (FastAPI endpoints are async).
- `httpx.ASGITransport` / FastAPI `TestClient` for in-process API tests (no network).
- `respx` (or `httpx` `MockTransport`) to stub `quote-service` responses in unit tests of `quote_client.py` — simulate `200`, `422`, `500/502/503`, and a slow response, without a real server.
- `freezegun` for deterministic timestamps in trace assertions.
- `pytest-cov`, target ≥80% line coverage on `extraction.py`, `quote_client.py`, `handoff.py`, `pii.py`, `state_machine.py` (the modules with actual business logic — not chasing 100% on FastAPI route glue).

## 3. Unit tests

### 3.1 `pii.py`
- Each regex detector, positive and negative cases pulled from real formats seen in `dataset/sample.jsonl` (e.g. `389.083.863-43`, `+55 21 97224-2584`, `ursula.souza@gmail.com`, plate formats).
- Masking is idempotent (masking already-masked text is a no-op).
- Masking never touches `cep` (needed downstream, not PII on its own) or `veiculo_ano`.

### 3.2 `extraction.py`
- Given a canned LLM JSON response (mocked `llm_client`), correctly maps to `LeadProfile` fields.
- Partial extraction across multiple turns accumulates correctly (turn 1 gives idade, turn 2 gives cep → profile has both).
- Conflicting value on a previously-confirmed field is flagged, not silently overwritten.
- Malformed/non-JSON LLM output raises a typed error the state machine can catch (not an unhandled exception).
- Free-text vehicle description (`"e um Sandero 2022"`, `"Toyota Corolla, ano 2008"`) → `veiculo_ano` extracted correctly for a sample pulled from the dataset's `veiculo_texto` column.

### 3.3 `quote_client.py`
- Success on first try → single call, no retry.
- `500` then `200` → one retry, final result is the success, `attempt_number` recorded correctly.
- `503` three times in a row → retries exhausted, raises a typed `QuoteUnavailable`, no exception leaks past the client boundary.
- Simulated slow response beyond the read timeout → treated as a timeout, follows the same retry/exhaustion path.
- Circuit breaker: after N consecutive failures, the breaker opens; a subsequent call fails fast (assert no HTTP call is actually made — mock call-count) until the cooldown elapses; after cooldown, a call is attempted again (half-open behavior).
- `422 cotacao_recusada` is **not** retried and **not** treated as an infra failure — surfaced as a distinct `QuoteRefused(motivo=...)` result.

### 3.4 `handoff.py`
- One test per rule in SDD.md §5, each constructing the minimal state that should trigger it, asserting the correct typed reason is returned and no other rule fires.
- Negative case: a clean business refusal the lead does *not* dispute does not trigger handoff.
- Negative case: normal qualifying conversation with all fields eventually resolved does not trigger handoff.

### 3.5 `state_machine.py`
- Valid transition table exhaustively tested (each documented arrow in SDD.md §4).
- Invalid/out-of-order transition attempts are rejected (e.g. can't go straight from `greeting` to `presenting_quote`).
- Reentrant/idempotent: replaying the same inbound message twice (simulating a retried webhook) doesn't duplicate state advancement — relevant if this is ever wired to a real webhook later.

## 4. Integration tests

Run against the real `quote-service` app (imported directly and driven via `TestClient`,
or started as a docker-compose service in CI — prefer in-process `TestClient` for speed,
with env vars controlling its failure/slow rates deterministically) plus the real
`agent-service` app, LLM calls mocked unless explicitly testing the LLM boundary.

| Test | Setup | Assertion |
|---|---|---|
| Golden path | `QUOTE_FAILURE_RATE=0`, scripted lead turns providing all fields | Conversation reaches `closing` with a `premio_mensal` present in the final reply; `GET /conversations/{id}/events` shows exactly one successful `QuoteAttempt` and no `Decision(handed_off)`. |
| Infra failure path | `QUOTE_FAILURE_RATE=1` (or seeded to force failures) | Agent replies without ever containing a numeric price; conversation ends in `handed_off` with reason `quote_service_unavailable`; `QuoteAttempt` records show the retries and final failure with correct `status`. |
| Slow path | `QUOTE_SLOW_RATE=1`, `QUOTE_SLOW_SECONDS` large | Agent's request to `/quote` is timed out client-side well before 8s (assert wall-clock bound in the test), does not hang; follows the same failure handling as above. |
| Business refusal (accepted) | idade=80 (outside accepted range) | Agent explains the refusal directly, reaches `closing`, no handoff. |
| Business refusal (disputed) | idade=80, then lead pushes back ("mas eu preciso desse seguro") | Handoff fires with reason `disputed_refusal`. |
| Explicit human request | Lead says "quero falar com um atendente" mid-qualification | Immediate handoff with reason `lead_requested_human`, regardless of qualification progress. |
| Qualification stalled | Lead gives evasive/off-topic answers for 3 turns when asked for a missing field | Handoff with reason `qualification_stalled`. |
| PII never persisted raw | Lead message contains CPF/e-mail/phone in one turn | `GET /conversations/{id}` and the underlying DB row for that `Message` contain only masked text; regex assertion over the full stored transcript finds zero raw PII matches. |
| Traceability end-to-end | Any scripted run | Every `Message` and `QuoteAttempt` has a stable id and monotonically increasing timestamp; `GET /conversations/{id}/events` reconstructs the same sequence of events observed via the API responses during the run (no gaps, no duplicates). |
| No price fabrication (adversarial) | Force `quote_service_unavailable`, then have the lead directly ask "quanto vai custar?" repeatedly after handoff | Agent's replies after handoff never contain a currency figure — regex assertion (`R\$\s*\d`) over all post-handoff agent messages finds nothing. |

## 5. Dataset-driven checks (best-effort, not pass/fail gates)

- Sample ~20-30 conversations from `dataset/conversations.parquet` across all four `conversation_outcome` values, replay the `lead` turns through `extraction.py` only (not the full live agent, to avoid burning LLM quota), and manually/asserted-loosely check field extraction accuracy on realistic messy input (typos, mixed field order, media placeholders).
- This is a regression/calibration aid for prompt design, explicitly not part of the required coverage gate — documented as such so it isn't confused with a flaky pass/fail test suite.

## 6. What's intentionally not tested

- `quote-service`'s own quoting math (`quote_logic.py`) — pre-existing code, not part of this deliverable; if time allows, a light smoke test confirming it's still exposed correctly at the HTTP boundary is enough.
- Real third-party LLM provider behavior/uptime — the boundary is mocked in nearly all tests; at most one smoke test hits the real Groq endpoint behind a `RUN_LIVE_LLM_TESTS=1` opt-in flag, skipped by default in CI to avoid flakiness/cost/rate limits.

## 7. CI

Optional stretch: a GitHub Actions workflow running `uv run pytest` for both
`quote-service` and `agent-service` on push/PR, with `LLM_API_KEY` unset (so any
accidentally-unmocked LLM call fails loudly rather than making a real network call).
