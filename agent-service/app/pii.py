"""PII detection & masking (docs/SDD.md section 8).

Regexes are tuned to the concrete formats found in dataset/conversations.parquet
(docs/PLAN.md Phase 0 recon): CPF as ###.###.###-##, phone as
+55 DD 9XXXX-XXXX, e-mail in standard form, vehicle plates in both the old
AAA-9999 and Mercosul AAA9A99 formats. CEP is deliberately NOT covered here -
it's required for quoting and isn't personally identifying on its own.

Order matters: CPF is masked before PHONE so a CPF's digit groups can never
be partially re-matched by the looser phone pattern.
"""
from __future__ import annotations

import re

CPF_RE = re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")
EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
PHONE_RE = re.compile(r"(?:\+?55\s?)?\(?\d{2}\)?\s?9\d{4}-?\d{4}\b")
PLATE_RE = re.compile(r"\b[A-Za-z]{3}-\d{4}\b|\b[A-Za-z]{3}\d[A-Za-z]\d{2}\b")

_MASKS: list[tuple[re.Pattern[str], str]] = [
    (CPF_RE, "[CPF]"),
    (EMAIL_RE, "[EMAIL]"),
    (PHONE_RE, "[TELEFONE]"),
    (PLATE_RE, "[PLACA]"),
]


def mask(text: str) -> str:
    """Replaces CPF / e-mail / phone / plate occurrences with fixed
    placeholders. Idempotent: the placeholders themselves match none of the
    patterns, so masking already-masked text is a no-op."""
    for pattern, placeholder in _MASKS:
        text = pattern.sub(placeholder, text)
    return text


def contains_pii(text: str) -> bool:
    return any(pattern.search(text) for pattern, _ in _MASKS)
