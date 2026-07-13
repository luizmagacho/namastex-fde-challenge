"""Conversation orchestration (docs/SDD.md section 4).

greeting -> qualifying -> quoting -> closing, with handed_off reachable from
qualifying (stalled/conflicting data), quoting (infra failure), or closing
(disputed refusal) - see docs/SDD.md section 5 for the full handoff table.

lead_requested_human and sensitive_content are checked first, before any
other state logic, so they can interrupt qualification at any point.
"""
from __future__ import annotations

from .extraction import extract_and_merge
from .handoff import is_sensitive, wants_human
from .llm_client import LlmClient
from .models import Conversation, Decision, HandoffReason, LeadProfile
from .quote_client import QuoteClient, QuoteRefused, QuoteSuccess, QuoteUnavailable
from .reply import (
    build_conflict_reply,
    build_greeting_prefix,
    build_handoff_reply,
    build_missing_fields_reply,
    build_quote_reply,
    build_refusal_reply,
)

# qualification_stalled: consecutive qualifying turns with no new field and
# no conflict before handoff.
STALL_LIMIT = 3
# ambiguous_or_conflicting_data: unresolved conflicts on the SAME field
# before handoff (1 clarifying question is given a chance to resolve it).
CONFLICT_LIMIT = 2


async def handle_message(
    conv: Conversation, message: str, llm: LlmClient, quote_client: QuoteClient
) -> str:
    if conv.state == "handed_off":
        return "Voce ja foi encaminhado(a) para um consultor humano - ele(a) segue com voce por aqui."

    if conv.state == "closing" and not conv.dispute_pending:
        return (
            "Sua cotacao ja foi enviada acima. Precisa de mais alguma coisa? "
            "Se quiser, posso te passar para um consultor humano."
        )

    # Global overrides: can interrupt qualification, quoting-adjacent, or a
    # pending-dispute closing state alike.
    if wants_human(message):
        return _handoff(conv, HandoffReason.LEAD_REQUESTED_HUMAN)
    if is_sensitive(message):
        return _handoff(conv, HandoffReason.SENSITIVE_CONTENT)

    if conv.dispute_pending:
        # Any further pushback after a business refusal escalates - the bot
        # already gave its final, policy-driven answer (docs/SDD.md section 5).
        return _handoff(conv, HandoffReason.DISPUTED_REFUSAL)

    prefix = ""
    if conv.state == "greeting":
        prefix = build_greeting_prefix()
        conv.state = "qualifying"

    missing_before = conv.profile.missing_fields()
    result = await extract_and_merge(llm, message, conv.profile)
    conv.profile = result.profile

    if result.conflicts:
        field = result.conflicts[0].field
        conv.field_conflict_counts[field] = conv.field_conflict_counts.get(field, 0) + 1
        if conv.field_conflict_counts[field] >= CONFLICT_LIMIT:
            return _handoff(conv, HandoffReason.AMBIGUOUS_OR_CONFLICTING_DATA)
        conv.stall_count = 0
        return prefix + build_conflict_reply(result.conflicts[0])

    missing = conv.profile.missing_fields()
    if missing:
        progressed = len(missing) < len(missing_before)
        conv.stall_count = 0 if progressed else conv.stall_count + 1
        if conv.stall_count >= STALL_LIMIT:
            return _handoff(conv, HandoffReason.QUALIFICATION_STALLED)
        return prefix + build_missing_fields_reply(missing)

    # All required fields present and validated (extraction.py never lets an
    # out-of-range/malformed value reach LeadProfile) - safe to quote.
    conv.state = "quoting"
    quote_result = await quote_client.cotar(
        _quote_payload(conv.profile), on_attempt=conv.quote_attempts.append
    )

    if isinstance(quote_result, QuoteSuccess):
        conv.state = "closing"
        conv.decisions.append(Decision(type="resolved"))
        return prefix + build_quote_reply(quote_result.data)

    if isinstance(quote_result, QuoteRefused):
        conv.state = "closing"
        conv.dispute_pending = True
        conv.decisions.append(Decision(type="resolved", reason="business_refusal"))
        return prefix + build_refusal_reply(quote_result.motivo)

    assert isinstance(quote_result, QuoteUnavailable)
    return _handoff(conv, HandoffReason.QUOTE_SERVICE_UNAVAILABLE)


def _quote_payload(profile: LeadProfile) -> dict:
    payload: dict = {
        "plano_id": profile.plano_id,
        "idade": profile.idade,
        "veiculo_ano": profile.veiculo_ano,
        "cep": profile.cep,
    }
    if profile.data_inicio:
        payload["data_inicio"] = profile.data_inicio
    return payload


def _handoff(conv: Conversation, reason: HandoffReason) -> str:
    conv.state = "handed_off"
    conv.handoff_reason = reason.value
    conv.decisions.append(Decision(type="handed_off", reason=reason.value))
    return build_handoff_reply(reason)
