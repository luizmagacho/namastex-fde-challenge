# Software Design Document — AutoSeguro WhatsApp Sales Agent

Companion to [PLAN.md](./PLAN.md) (task breakdown) and [TEST_SDD.md](./TEST_SDD.md) (test strategy).

## 1. Problem summary

An agent must run a WhatsApp-style sales conversation for auto insurance end to end:
qualify the lead, call a deliberately flaky quoting API (`quote-service`, 20% failure rate,
10% slow calls by default), and decide — on explicit, defensible criteria — whether to
resolve the conversation itself or hand it off to a human. It must never fabricate a
price when the backend fails, and every message/quote must be traceable by id and status.
The dataset (`dataset/conversations.parquet`) contains synthetic but realistic-looking PII
that must be handled carefully.

## 2. Key design decisions

| Decision | Choice | Why |
|---|---|---|
| Stack | Python + FastAPI + `uv` | Matches `quote-service` exactly; one language, one toolchain, trivial to run both with a single `docker-compose.yml`. |
| Orchestration | Explicit state machine + direct LLM calls, no agent framework | The core hard problems here (resilience, handoff criteria, traceability) are business logic, not agent-loop plumbing. A hand-rolled state machine keeps every transition inspectable and testable, and is easier for another engineer to read in one sitting than a framework's internals. |
| LLM usage scope | LLM only for (a) extracting structured fields from free text and (b) phrasing the reply; **never** for deciding whether a quote succeeded, never for stating a price | Keeps the failure-handling and pricing logic deterministic and testable. The LLM is a language interface, not the source of truth for money or system state. |
| LLM provider | OpenAI-compatible free tier — Groq, `llama-3.3-70b-versatile`, via `LLM_PROVIDER`/`LLM_API_KEY`/`LLM_MODEL`/`LLM_BASE_URL` env vars | Same contract already used in the author's `lmfit-api` project; zero-cost to run/demo, and swappable to Together/DeepInfra/OpenRouter/OpenAI by changing one env var since they all speak the same `/chat/completions` shape. |
| Interface | HTTP API + CLI client | No real WhatsApp Business account exists in a take-home. An HTTP API mirrors `quote-service`'s own style (testable, inspectable), and a thin CLI client drives conversations to produce the required run log without building throwaway webhook-shape boilerplate. |
| Persistence | SQLite, single file | Enough for a take-home-scale trace store; avoids standing up Postgres for a demo while still giving real queryable structure (vs. flat log files). |

## 3. Architecture

```
                         ┌─────────────────────┐
  lead (CLI / curl) ───▶ │   agent-service      │
                         │   FastAPI :8100      │
                         │                      │
                         │  state_machine.py    │
                         │  extraction.py ──────┼──▶ LLM (Groq, OpenAI-compat)
                         │  pii.py              │
                         │  quote_client.py ─────┼──▶ quote-service :8000  (POST /quote)
                         │  handoff.py           │
                         │  store.py (SQLite)    │
                         └─────────────────────┘
```

Two independent services, composed via `docker-compose.yml`:
- `quote-api` (existing, unmodified) — port 8000.
- `agent-api` (new) — port 8100, depends on `quote-api`.

## 4. Conversation state machine

```
greeting ──▶ qualifying ──▶ quoting ──▶ presenting_quote ──▶ closing
                 │               │              │
                 │               │              └──▶ handed_off (disputed refusal, lead objects)
                 │               └──▶ handed_off (quote-service unavailable)
                 └──▶ handed_off (qualification stalled / ambiguous data / lead asks for human / sensitive content)
```

- `greeting`: first inbound message, agent introduces itself, moves to `qualifying` immediately.
- `qualifying`: extracts `{idade, veiculo_ano, cep, plano_id, data_inicio}` incrementally across turns; asks only for missing/ambiguous fields; loops here until all required fields are validated or a handoff rule fires.
- `quoting`: calls `quote_client.cotar(...)` against `quote-service`; on business refusal (`422 cotacao_recusada`) the agent explains the refusal directly and moves to `closing` (this is a normal business outcome, not an infra failure); on exhausted retries/circuit breaker, moves to `handed_off`.
- `presenting_quote`: formats the successful quote (`premio_mensal`, `franquia`, `coberturas`, `carencia`, pro-rata if applicable) into a WhatsApp-style reply; moves to `closing`.
- `closing`: conversation resolved by the bot (quoted or explained refusal) without a human.
- `handed_off`: terminal, reason is one of the typed handoff reasons (§5), a `Decision` event is recorded.

Required fields, sourced from `QuoteRequest` in `quote-service/app/main.py`:
`plano_id` (default `"essencial"` if the lead never states a preference — but the agent should still ask once), `idade`, `veiculo_ano`, `cep` (optional in the API but needed for an accurate quote — agent asks for it), `data_inicio` (optional).

## 5. Human handoff policy

Explicit, typed reasons — each maps to one rule, logged as a `Decision` event:

| Reason | Trigger | Rationale |
|---|---|---|
| `quote_service_unavailable` | Circuit breaker open / retries exhausted for a given lead's quote request | Core requirement: never invent a price, never leave the lead stuck. |
| `lead_requested_human` | Lead message matches an explicit ask ("falar com atendente", "quero um humano", "isso é um robô?") | Respect user intent immediately, no LLM judgment call needed. |
| `qualification_stalled` | 3 consecutive agent turns fail to obtain a still-missing required field | Prevents infinite qualification loops with confused/uncooperative leads. |
| `ambiguous_or_conflicting_data` | Extracted value for a field contradicts a previously confirmed value (e.g. age given as 35, later as 45) and the agent's one clarifying question doesn't resolve it | Never guess data that affects price/eligibility. |
| `disputed_refusal` | Business rule refusal (`CotacaoRecusada`, e.g. age > 75, vehicle > 20 years) and the lead pushes back / disputes it | The refusal itself is explained directly by the bot; only escalates if the lead contests it, since that requires judgment/exception-handling the bot isn't authorized for. |
| `sensitive_content` | Message matches a keyword/pattern list for complaints, legal threats, fraud indicators | Out of scope for a sales bot; routes to a human by policy, not by LLM discretion. |

Deliberately **not** a handoff trigger: a clean business refusal that the lead accepts (age/vehicle outside accepted ranges) — the bot explains it directly, since the answer is deterministic and defensible on its own.

## 6. Quote-service resilience

`quote_client.py` wraps every call to `POST /quote`:

- **Timeouts**: connect ~2s, read ~4s. The service's simulated slow path is 8s by default — a 4s read timeout deliberately treats "slow" the same as "down" rather than making the lead wait 8+ seconds; this is a judgment call to revisit empirically (noted in PLAN.md open items).
- **Retries**: up to 2 retries on `500/502/503` or timeout, exponential backoff with jitter (e.g. 0.5s, 1.5s). `/quote` has no side effects, so retrying freely is safe.
- **Circuit breaker**: after 3 consecutive failures (across the process, not per-conversation — reflects real infra state), the breaker opens for a cooldown window (e.g. 30s); while open, calls fail fast without hitting the network, and any conversation currently `quoting` is routed straight to `handed_off` / `quote_service_unavailable`.
- **No fabrication guarantee**: the LLM is never given the ability to state a `premio_mensal` value unless it is copied verbatim from a successful `quote_client` response object passed into the reply-generation prompt as structured context. The reply-generation step is instructed to only report figures present in that structured context, and a lint/test (see TEST_SDD) asserts no numeric price appears in a `handed_off` or failed-quote reply.

## 7. Traceability

Every unit of work is a persisted, id'd, timestamped record in SQLite:

- `Conversation(id, created_at, status, lead_profile_json)`
- `Message(id, conversation_id, index, role, body, redacted_body, timestamp)`
- `QuoteAttempt(id, conversation_id, attempt_number, request_json, http_status, status[success|error|timeout|retried], response_json_or_error, latency_ms, timestamp)`
- `Decision(id, conversation_id, type[resolved|handed_off], reason, timestamp)`

Exposed via:
- `GET /conversations/{id}` — human-readable transcript + current status.
- `GET /conversations/{id}/events` — full raw trace (all four tables joined/ordered by timestamp), the artifact that answers "dá pra rastrear o que aconteceu?".

## 8. PII handling

The dataset warns CPF, e-mail, phone, and plate appear loose in free text and should be
treated as sensitive even though synthetic. Design response:

- `pii.py` provides regex detectors for CPF (`\d{3}\.\d{3}\.\d{3}-\d{2}` and variants), e-mail, BR phone numbers, and plates (old `AAA-9999` and Mercosul `AAA9A99` formats).
- **Minimization**: quoting only needs `idade`, `veiculo_ano`, `cep`, `plano_id`, `data_inicio`. CPF/e-mail/phone/plate are never required by `quote_client` and are never forwarded to the LLM as prompt context beyond the raw inbound message needed for extraction of the turn currently being processed — extracted structured output only ever contains the five quoting fields, nothing PII-shaped is added to `LeadProfile`.
- **At rest**: `Message.redacted_body` (PII masked, e.g. `CPF: ***.***.***-**`) is what's persisted and returned by `GET /conversations/{id}`; the raw `body` is not persisted at all — masking happens before the DB write, not as a redaction step applied to already-stored data. `PERSIST_RAW_PII=false` is the only supported mode by default; a `true` override exists for local debugging only and is documented as such in the root README, not enabled in `docker-compose.yml`.
- **In transit to the LLM**: the same masked text is what gets sent to the LLM provider — CPF/e-mail/phone/plate never leave the process toward a third-party API call.

## 9. API surface (agent-service)

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | liveness |
| POST | `/conversations` | start a conversation, returns `{conversation_id}` |
| POST | `/conversations/{id}/messages` | send a lead message `{body}`, returns `{reply, state, quote?}` |
| GET | `/conversations/{id}` | transcript + status |
| GET | `/conversations/{id}/events` | full trace for auditing |

## 10. Out of scope (explicitly, for a 3-day take-home)

- Real WhatsApp Business API integration (webhook signature verification, media handling).
- Multi-tenant/auth (single-tenant demo).
- Horizontal scaling / distributed circuit breaker state (single-process in-memory breaker is enough here).
- Payment/checkout flow — the deliverable is quoting + handoff, not policy issuance.
