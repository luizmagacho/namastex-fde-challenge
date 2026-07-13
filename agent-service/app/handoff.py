"""Deterministic detectors backing two of the six handoff rules in
docs/SDD.md section 5: lead_requested_human and sensitive_content.

Deliberately regex/keyword-based, not LLM-based - the policy is meant to be
explicit and defensible ("not by LLM discretion"), and both triggers should
fire immediately regardless of where the conversation is in qualification.
The other four rules (quote_service_unavailable, qualification_stalled,
ambiguous_or_conflicting_data, disputed_refusal) are structural - they come
directly from state_machine.py's turn-by-turn bookkeeping and don't need a
text detector here.
"""
from __future__ import annotations

import re

_HUMAN_REQUEST_PATTERNS = [
    r"falar com (um |uma )?(atendente|humano|pessoa|consultor|corretor)",
    r"quero (um |uma )?(atendente|humano|pessoa de verdade|corretor)",
    r"(isso|voce|vc) e (um )?rob[oô]",
    r"nao quero (falar com )?(o )?(robo|bot|maquina)",
    r"preciso de (um )?(humano|atendente)",
    r"transfer(e|ir) (pra|para) (um )?(atendente|humano)",
]

_SENSITIVE_PATTERNS = [
    r"\bprocon\b",
    r"\badvogad[oa]\b",
    r"\bjudicial\b",
    r"\bprocessar\b",
    r"\bprocesso\b",
    r"\bfraude\b",
    r"\bgolpe\b",
    r"\benganad[oa]\b",
    r"\bfalsific",
    r"\bilegal\b",
    r"\bdenunciar\b",
    r"\bameaca",
]

_human_re = re.compile("|".join(_HUMAN_REQUEST_PATTERNS), re.IGNORECASE)
_sensitive_re = re.compile("|".join(_SENSITIVE_PATTERNS), re.IGNORECASE)


def wants_human(message: str) -> bool:
    return bool(_human_re.search(message))


def is_sensitive(message: str) -> bool:
    return bool(_sensitive_re.search(message))
