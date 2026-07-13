"""Deterministic, template-based reply text - no LLM call in this module.

This is what makes the "never fabricate a price" guarantee (docs/SDD.md
section 6) hold structurally rather than just by prompting: build_quote_reply
only ever reads fields verbatim out of a quote-service response object, and
every other reply here is a fixed string. There is no code path in this
module where a language model gets to choose a number.
"""
from __future__ import annotations

from .models import ExtractionConflict, HandoffReason

FIELD_LABELS: dict[str, str] = {
    "idade": "sua idade",
    "veiculo_ano": "o ano do veiculo",
    "cep": "o CEP onde o carro fica",
    "plano_id": "o plano que te interessa (essencial, completo ou premium)",
    "data_inicio": "a data de inicio desejada",
}

_HANDOFF_MESSAGES: dict[HandoffReason, str] = {
    HandoffReason.QUOTE_SERVICE_UNAVAILABLE: (
        "No momento nosso sistema de cotacao esta instavel e eu nao vou arriscar te passar um valor "
        "errado. Vou te encaminhar para um consultor humano, que finaliza sua cotacao manualmente. "
        "Um momento, por favor."
    ),
    HandoffReason.LEAD_REQUESTED_HUMAN: (
        "Sem problemas! Vou te transferir para um consultor humano agora mesmo."
    ),
    HandoffReason.QUALIFICATION_STALLED: (
        "Acho que nao estou conseguindo entender os dados necessarios pra cotar certinho. "
        "Vou te passar para um consultor humano continuar por aqui."
    ),
    HandoffReason.AMBIGUOUS_OR_CONFLICTING_DATA: (
        "Os dados que voce passou ficaram conflitantes e prefiro nao arriscar uma cotacao errada. "
        "Vou te encaminhar para um consultor humano confirmar isso com voce."
    ),
    HandoffReason.DISPUTED_REFUSAL: (
        "Entendo sua posicao. Como isso foge da nossa politica automatica de aceitacao, vou te passar "
        "para um consultor humano avaliar seu caso."
    ),
    HandoffReason.SENSITIVE_CONTENT: (
        "Vou te encaminhar agora para um consultor humano, que e a pessoa certa para tratar disso com voce."
    ),
}


def build_greeting_prefix() -> str:
    return "Ola! Tudo bem? Vou te ajudar a cotar seu seguro auto. "


def build_missing_fields_reply(missing: list[str]) -> str:
    pedir = ", ".join(FIELD_LABELS.get(f, f) for f in missing)
    return f"Pra cotar certinho, ainda preciso que voce me diga: {pedir}."


def build_conflict_reply(conflict: ExtractionConflict) -> str:
    label = FIELD_LABELS.get(conflict.field, conflict.field)
    return (
        f"Pera, fiquei em duvida sobre {label}: antes voce disse {conflict.previous!r} "
        f"e agora {conflict.new!r}. Qual dos dois esta certo?"
    )


def build_quote_reply(data: dict) -> str:
    parts = [
        f"Prontinho! O plano {data['plano_nome']} sai por R$ {data['premio_mensal']:.2f}/mes.",
        f"Franquia de R$ {data['franquia']:.2f}. Cobre: {', '.join(data['coberturas'])}.",
    ]
    carencia = data.get("carencia") or {}
    if carencia.get("coberturas"):
        parts.append(
            f"Atencao: {', '.join(carencia['coberturas'])} tem carencia de {carencia['dias']} dias."
        )
    pro_rata = data.get("primeiro_pagamento_pro_rata")
    if pro_rata:
        parts.append(
            "Como a vigencia comeca no meio do mes, o primeiro pagamento e proporcional: "
            f"R$ {pro_rata['valor_primeiro_pagamento']:.2f}."
        )
    parts.append("Quer que eu feche a contratacao?")
    return " ".join(parts)


def build_refusal_reply(motivo: str) -> str:
    return (
        f"Poxa, nao vou conseguir fechar esse seguro: {motivo} "
        "Se quiser, posso te passar para um consultor humano avaliar seu caso."
    )


def build_handoff_reply(reason: HandoffReason) -> str:
    return _HANDOFF_MESSAGES[reason]
