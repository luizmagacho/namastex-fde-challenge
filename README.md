# AutoSeguro — agente de vendas via WhatsApp (desafio FDE Namastex)

Agente que atende um lead de seguro auto de ponta a ponta: conversa, qualifica,
cota usando o `quote-service` (que simula uma API legada instável) e decide entre
resolver sozinho ou encaminhar para um humano, com critério explícito. Ver
[docs/PLAN.md](docs/PLAN.md), [docs/SDD.md](docs/SDD.md) e
[docs/TEST_SDD.md](docs/TEST_SDD.md) para o plano de implementação e o design
completo — este README cobre como rodar e resume as decisões e por quê.

## Como rodar

```bash
docker compose up --build
# quote-service em http://localhost:8000
# agent-service  em http://localhost:8100
```

Para extração de dados funcionar de verdade (ver seção de decisões abaixo), crie
`agent-service/.env` a partir de `agent-service/.env.example` com uma chave da
[Groq](https://console.groq.com) (gratuita):

```
LLM_API_KEY=sua_chave_aqui
```

e exporte as mesmas variáveis no shell antes do `docker compose up` (ou use
`docker compose --env-file agent-service/.env up --build`), já que o
`docker-compose.yml` repassa `LLM_API_KEY`/`LLM_PROVIDER`/`LLM_MODEL` do
ambiente para o container `agent-api`. Sem chave configurada, o agente
degrada graciosamente: não quebra, apenas não extrai dados da mensagem e
continua pedindo os campos que faltam.

### Conversando com o agente

```bash
curl -X POST localhost:8100/conversations
# {"conversation_id": "conv_..."}

curl -X POST localhost:8100/conversations/<id>/messages \
  -H 'content-type: application/json' \
  -d '{"body": "Oi, tenho 35 anos, cep 01310-100, quero o completo"}'

curl localhost:8100/conversations/<id>            # transcript + status
curl localhost:8100/conversations/<id>/events      # trace completo (mensagens, tentativas de cotação, decisões)
```

Ou pelo CLI incluso:

```bash
cd agent-service
uv run python cli/chat.py                                  # modo interativo
uv run python cli/chat.py --script turns.txt                # roteiro de um arquivo
uv run python cli/chat.py --script turns.txt --markdown-out docs/sample_run.md
```

### Rodando sem Docker

```bash
cd quote-service && uv run uvicorn app.main:app --port 8000
cd agent-service  && QUOTE_SERVICE_URL=http://localhost:8000 uv run uvicorn app.main:app --port 8100
```

## Arquitetura

Dois serviços independentes:

- **`quote-service/`** (fornecido, não alterado) — `POST /quote`, simula falhas e
  lentidão de propósito.
- **`agent-service/`** (este projeto) — FastAPI, orquestra a conversa via uma
  máquina de estados explícita (`greeting → qualifying → quoting → closing`,
  com `handed_off` acessível de qualquer ponto), chama o `quote-service` através
  de um cliente resiliente, e persiste tudo em SQLite para rastreabilidade.

```
lead (CLI / curl) → agent-service :8100 → quote-service :8000
                          │
                          └→ LLM (Groq, API OpenAI-compatible) — só para
                             extrair campos e nunca para decidir preço
```

Módulos principais em `agent-service/app/`: `state_machine.py` (orquestração),
`extraction.py` + `llm_client.py` (extração de dados via LLM), `quote_client.py`
(resiliência), `handoff.py` (critério de encaminhamento humano), `pii.py`
(mascaramento), `store.py` (persistência SQLite).

## Rodando os testes

```bash
cd agent-service
uv sync --group dev
uv run pytest -q --cov=app --cov-report=term-missing
```

89 testes, cobertura de linha ≥93% em todos os módulos com lógica de negócio
(`extraction`, `quote_client`, `handoff`, `pii`, `state_machine`, `store`).
Nenhum teste chama a Groq de verdade nem depende de um `quote-service` real
rodando — o LLM é substituído por um double (`tests/conftest.py::FakeLlm`) e
as chamadas HTTP ao `quote-service` são mockadas com `respx`, então os testes
são determinísticos mesmo simulando timeouts, 5xx e o circuit breaker
abrindo. Ver [docs/TEST_SDD.md](docs/TEST_SDD.md) para o design da suíte.

## Decisões de engenharia (e por quê)

**Stack: Python + FastAPI + uv.** Mesma stack do `quote-service` fornecido —
um único toolchain, `docker-compose.yml` único, sem fricção de linguagem.

**Sem framework de agente (LangGraph, etc).** Os problemas difíceis aqui são
resiliência, critério de encaminhamento e rastreabilidade — lógica de negócio,
não orquestração de LLM. Uma máquina de estados explícita em código puro deixa
cada transição inspecionável e testável, e é mais fácil de outro engenheiro
entender em uma leitura do que os internals de um framework.

**LLM só extrai texto, nunca decide preço.** `extraction.py` usa o LLM
exclusivamente para transformar texto livre em `{idade, veiculo_ano, cep,
plano_id, data_inicio}` estruturado. A resposta ao lead com a cotação
(`reply.py`) é montada por template determinístico, copiando valores
verbatim da resposta do `quote-service` — não existe caminho de código onde
um LLM "escolhe" um preço. Essa é a garantia estrutural (não só de prompt)
de que o agente nunca inventa valor quando a infraestrutura falha.

**Provedor de LLM: Groq (camada gratuita), API compatível com OpenAI.** Mesmo
contrato de variáveis de ambiente (`LLM_PROVIDER`/`LLM_API_KEY`/`LLM_MODEL`/
`LLM_BASE_URL`) usado em outro projeto do autor — zero custo para rodar/testar,
e trocável para Together/DeepInfra/OpenRouter/OpenAI mudando uma variável.

**Resiliência contra o `quote-service` instável.** `quote_client.py`: timeout
de conexão ~2s / leitura ~4s (deliberadamente mais curto que os 8s do "modo
lento" simulado — uma resposta lenta é tratada como se estivesse fora do ar,
em vez de fazer o lead esperar 8+ segundos), retry com backoff exponencial e
jitter em 5xx/timeout, e circuit breaker que abre após 3 falhas consecutivas
para não martelar um backend doente. Refusals de negócio (`422`) não são
retentadas nem contam como falha de infraestrutura — o serviço respondeu, só
recusou.

**Critério de encaminhamento humano — explícito e tipado
(`HandoffReason`):**

| Motivo | Gatilho |
|---|---|
| `quote_service_unavailable` | Circuit breaker aberto / retries esgotados |
| `lead_requested_human` | Lead pede atendente/humano explicitamente |
| `qualification_stalled` | 3 turnos seguidos sem progresso na qualificação |
| `ambiguous_or_conflicting_data` | Mesmo campo conflita 2x sem se resolver |
| `disputed_refusal` | Lead contesta uma recusa de negócio já explicada |
| `sensitive_content` | Palavras-chave de fraude/jurídico/Procon |

Uma recusa de negócio limpa (ex.: idade fora da faixa aceita) **não** é
encaminhada — o bot explica diretamente, já que é uma resposta determinística
e defensável por si só. Só escalamos se o lead contestar.

**Rastreabilidade.** SQLite com tabelas `conversations`, `messages`,
`decisions`, `quote_attempts` — cada uma com id e timestamp.
`GET /conversations/{id}/events` devolve o trace completo (cada mensagem,
cada tentativa HTTP individual contra o `quote-service` com status/latência,
cada decisão de handoff) ordenado por tempo.

**Dados sensíveis.** O dataset avisa que CPF/e-mail/telefone/placa aparecem
soltos no texto. `pii.py` mascara esses padrões antes de qualquer persistência
E antes de qualquer envio ao provedor de LLM — só os campos de cotação
importam para extração. CEP não é mascarado (não é PII isolado e é necessário
para cotar). `PERSIST_RAW_PII=true` existe só para debug local, nunca ligado
no `docker-compose.yml`.

## Status atual

Todas as 12 fases do [docs/PLAN.md](docs/PLAN.md) implementadas e verificadas:
skeleton dos dois serviços, extração de campos, máquina de estados completa,
cliente resiliente com circuit breaker, política de handoff, persistência
SQLite com trace completo, mascaramento de PII, CLI de conversa,
[log de uma execução completa](docs/sample_run.md) (rodado de verdade contra
Groq + `quote-service` real — capturou até um timeout simulado seguido de
retry bem-sucedido), 89 testes unitários/integração com ≥93% de cobertura nos
módulos de negócio, README e eval offline contra o dataset.

Sem pendências conhecidas. Único ponto sinalizado nos docs para revisitar
empiricamente: o timeout de leitura do `quote_client` (4s, ver
[docs/SDD.md](docs/SDD.md) seção 6) foi uma escolha de design, não medido em
produção.

## Estrutura do repositório

```
quote-service/       API de cotação (fornecida)
agent-service/       Agente (este projeto)
  app/                 state_machine, extraction, quote_client, handoff, pii, store...
  cli/chat.py          cliente de linha de comando
  scripts/             eval_extraction.py (fase 11, offline contra o dataset)
  tests/               suite pytest (fase 9)
dataset/              conversas históricas (sintéticas) + dicionário de dados
docs/                 PLAN.md, SDD.md, TEST_SDD.md (design completo) + sample_run.md
docker-compose.yml    sobe os dois serviços
```

## Sobre o desafio original

Este repositório implementa o desafio técnico FDE/AI Engineer da Namastex:
construir um agente de vendas de seguro auto via WhatsApp sobre uma API de
cotação instável e um dataset de conversas reais sintéticas. O enunciado
original está preservado no histórico do git.
