# Implementation Plan — AutoSeguro WhatsApp Sales Agent

Status: **planning only, nothing implemented yet.** This plan, [SDD.md](./SDD.md) and
[TEST_SDD.md](./TEST_SDD.md) are the design artifacts requested before writing code.

## Decisions locked in

| Area | Decision |
|---|---|
| Stack | Python 3.10+, FastAPI, `uv` — matches `quote-service/` exactly |
| Orchestration | Raw LLM SDK calls + an explicit, hand-rolled state machine (no LangGraph/Pydantic AI) |
| Interface | HTTP API (mirrors `quote-service`'s style) + a CLI chat client to drive/demo conversations |
| LLM provider | OpenAI-compatible free tier — **Groq** (`llama-3.3-70b-versatile`) by default, swappable via `LLM_PROVIDER`/`LLM_BASE_URL`, same env-var contract as `lmfit-api`'s `LlmService` |

Rationale for each is in [SDD.md § 2](./SDD.md#2-key-design-decisions).

## Phases

### Phase 0 — Environment & recon
- Run `quote-service` via `docker compose up --build`, confirm `/health`, `/planos`, `/quote`.
- Read `dataset/DICIONARIO.md` + sample a few hundred rows of `conversations.parquet` to catalog real qualification phrasing, PII formats, and objection patterns.
- Deliverable: none (informs Phase 2/6 prompt & regex design).

### Phase 1 — Agent service skeleton
- New sibling service `agent-service/` (own `pyproject.toml`, `Dockerfile`, FastAPI app).
- `GET /health`.
- `POST /conversations` → creates a conversation, returns `conversation_id`.
- `POST /conversations/{id}/messages` → accepts a lead message, returns the agent's reply (stubbed echo at this stage).
- Wire `docker-compose.yml` to add `agent-api`, `depends_on: quote-api`.

### Phase 2 — LLM client + field extraction
- `llm_client.py`: OpenAI-compatible chat-completions wrapper (Groq default), JSON-mode structured output, matching the `PROVIDER_BASE_URLS` pattern from `lmfit-api`.
- `extraction.py`: turn-by-turn extraction of `{idade, veiculo_ano, cep, plano_id, data_inicio}` from free text into a partial `LeadProfile`, using JSON-mode + Pydantic validation of the model's output (never trust raw JSON blindly).
- Conflict detection: if a newly extracted field contradicts a previously confirmed one (e.g. age changes from 35 to 45), flag instead of silently overwriting.

### Phase 3 — State machine & qualification flow
- States: `greeting → qualifying → quoting → presenting_quote → closing` plus terminal `handed_off` / `abandoned`.
- Missing-field follow-up question generation (ask only for what's still missing, one or two fields at a time — mirrors how the sample transcripts actually read).
- Guard: never call `/quote` until all required fields are present and validated (idade is int, veiculo_ano is a plausible year, cep is 8 digits/hyphenated).

### Phase 4 — Resilient quote-service client
- `quote_client.py` using `httpx`: explicit connect/read timeouts, retry with exponential backoff + jitter on `500/502/503`/timeout, circuit breaker that opens after N consecutive failures and cools down before allowing another attempt.
- Hard rule enforced in code (not just prompt): if no successful `/quote` response is obtained, the agent **must not** let the LLM state a price — only a fixed, reviewed apology/handoff message is sent.

### Phase 5 — Handoff policy
- `handoff.py` implementing the explicit rule set (see [SDD.md § 5](./SDD.md#5-human-handoff-policy)): infra failure exhausted, lead asks for a human, disputed refusal, qualification stalled after N clarification turns, ambiguous/conflicting data, sensitive content.
- Every trigger produces a typed `Decision` event with a machine-readable `reason` — this is what makes the criterion "explicit and defensible."

### Phase 6 — Traceability & persistence
- SQLite store (via `sqlmodel` or plain `sqlite3`) for `Conversation`, `Message`, `QuoteAttempt`, `Decision` — each with an id, status, and timestamp.
- `GET /conversations/{id}` (transcript) and `GET /conversations/{id}/events` (raw trace) endpoints.

### Phase 7 — PII handling
- `pii.py`: regex detectors for CPF, e-mail, phone, and plate formats observed in the dataset.
- Only the fields actually needed for quoting (`idade`, `veiculo_ano`, `cep`, `plano_id`, `data_inicio`) are ever forwarded to the LLM or persisted in full; CPF/e-mail/phone/plate are masked before storage and before being included in any LLM prompt context.
- `PERSIST_RAW_PII=false` by default; document the flag and its implication in the root README.

### Phase 8 — CLI chat client & execution log
- `cli/chat.py`: interactive or scripted client against the agent API.
- Produce the required "log of one full run" as a committed transcript (`docs/sample_run.md` or `.log`) covering greeting → qualification → successful quote.

### Phase 9 — Tests
- Implement per [TEST_SDD.md](./TEST_SDD.md). Not started until this plan is approved.

### Phase 10 — Docs & polish
- Root `README.md`: how to run (`docker compose up --build` for both services), architecture summary, and a "decisions and why" section (resilience strategy, handoff criteria, PII approach, LLM provider choice).
- Sanity pass: confirm no secrets committed, `.env.example` for `agent-service` mirrors `quote-service`'s style.

### Phase 11 (stretch, only if time remains)
- Small offline eval harness: replay a sample of `conversations.parquet` leads through the agent and diff extracted fields / outcome against `conversation_outcome`, purely as a qualitative signal — not a scored deliverable.

## Open items to revisit during implementation
- Exact timeout values for the quote client (needs to tolerate the simulated 8s slow path deliberately, or intentionally timeout it — decision documented in SDD, worth re-checking empirically once built).
- Whether "recusa" (business refusal, e.g. driver too old) should ever escalate to human vs. always be explained directly by the bot (current default: explain directly, no handoff — see SDD).
