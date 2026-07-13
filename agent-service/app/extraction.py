"""Turn-by-turn extraction of quoting fields from free-text lead messages.

Design decisions (see docs/SDD.md sections 6 and 8):
- The LLM is only ever asked for the five quoting fields, never for CPF /
  e-mail / phone / plate - those are irrelevant to /quote and are explicitly
  told to the model to ignore, so they never enter LeadProfile or get
  forwarded anywhere.
- The model's JSON is never trusted blindly: every field is validated before
  being merged into the profile, and invalid/out-of-range values are dropped
  rather than raising.
- A field that would overwrite an already-confirmed, different value is
  never silently applied - it's reported as a conflict for the caller to
  handle instead.
"""
from __future__ import annotations

import re

from pydantic import BaseModel, Field

from .llm_client import LlmClient, LlmNotConfigured, LlmResponseError
from .models import ExtractionConflict, LeadProfile
from .pii import mask as mask_pii

# Prompt informed by dataset recon (docs/PLAN.md Phase 0): age/CEP/CPF
# routinely appear together in one message in varying order
# ("Tenho 47 anos, cep 04831-215, cpf 950.301.049-76"), vehicle year comes as
# free text ("e um Kwid 2018", "Toyota Corolla, ano 2008"), and leads almost
# never name a plan themselves - the agent has to ask separately.
EXTRACTION_SYSTEM = """Voce e um extrator de dados para um agente de vendas de seguro auto via WhatsApp no Brasil.
Leia a ULTIMA mensagem do lead e extraia APENAS estes campos de cotacao, respondendo SOMENTE com JSON valido (sem markdown):
{"idade": int|null, "veiculo_ano": int|null, "cep": string|null, "plano_id": "essencial"|"completo"|"premium"|null, "data_inicio": "YYYY-MM-DD"|null}

Regras:
- idade: idade do proprio lead, em anos, apenas se explicitamente informada.
- veiculo_ano: ano de fabricacao do veiculo do lead (4 digitos), a partir de texto livre como "Corolla 2008" ou "e um Kwid 2018".
- cep: CEP brasileiro, apenas se presente na mensagem (mantenha o formato como veio).
- plano_id: apenas se o lead citar explicitamente um plano (essencial/completo/premium) ou sinonimo claro; caso contrario null.
- data_inicio: apenas se o lead disser quando quer que o seguro comece; converta para YYYY-MM-DD se possivel, senao null.
- Nunca invente valores. Qualquer campo nao claramente presente na mensagem deve ser null.
- Ignore CPF, e-mail, telefone e placa do veiculo completamente - nao os extraia nem os repita na resposta.
"""

_CEP_RE = re.compile(r"^\d{5}-?\d{3}$")
_PLANO_ALLOWED = {"essencial", "completo", "premium"}
_MIN_YEAR, _MAX_YEAR = 1950, 2100


class _RawExtraction(BaseModel):
    """Unvalidated shape straight off the LLM - every field optional/loose,
    real validation happens in _sanitize before anything is merged."""

    idade: int | float | str | None = None
    veiculo_ano: int | float | str | None = None
    cep: str | None = None
    plano_id: str | None = None
    data_inicio: str | None = None


class ExtractionResult(BaseModel):
    profile: LeadProfile
    conflicts: list[ExtractionConflict] = Field(default_factory=list)


class ExtractionError(Exception):
    pass


def _sanitize(raw: _RawExtraction) -> dict[str, object]:
    """Validates each raw field independently; anything malformed is dropped
    (treated as null) rather than propagated or raising."""
    clean: dict[str, object] = {}

    if raw.idade is not None:
        try:
            idade = int(raw.idade)
            if 0 <= idade <= 200:
                clean["idade"] = idade
        except (TypeError, ValueError):
            pass

    if raw.veiculo_ano is not None:
        try:
            ano = int(raw.veiculo_ano)
            if _MIN_YEAR <= ano <= _MAX_YEAR:
                clean["veiculo_ano"] = ano
        except (TypeError, ValueError):
            pass

    if raw.cep is not None:
        cep = raw.cep.strip()
        if _CEP_RE.match(cep):
            clean["cep"] = cep

    if raw.plano_id is not None:
        plano = raw.plano_id.strip().lower()
        if plano in _PLANO_ALLOWED:
            clean["plano_id"] = plano

    if raw.data_inicio is not None:
        data = raw.data_inicio.strip()
        if re.match(r"^\d{4}-\d{2}-\d{2}$", data):
            clean["data_inicio"] = data

    return clean


def merge_profile(current: LeadProfile, extracted: dict[str, object]) -> ExtractionResult:
    """Applies extracted values on top of the current profile. A field is
    only ever set once; a differing re-extraction is flagged as a conflict
    and does NOT overwrite the confirmed value (docs/SDD.md section 6)."""
    updated = current.model_copy()
    conflicts: list[ExtractionConflict] = []

    for field, new_value in extracted.items():
        current_value = getattr(current, field)
        if current_value is None:
            setattr(updated, field, new_value)
        elif current_value != new_value:
            conflicts.append(
                ExtractionConflict(field=field, previous=current_value, new=new_value)
            )

    return ExtractionResult(profile=updated, conflicts=conflicts)


async def extract_and_merge(
    llm: LlmClient, message: str, current: LeadProfile
) -> ExtractionResult:
    """Runs extraction for one inbound lead message and merges it into the
    current profile. Never raises for LLM unavailability/malformed output -
    returns the profile unchanged (no conflicts) so the caller can proceed
    without extraction rather than crash the conversation turn.

    The message is PII-masked (docs/SDD.md section 8) before it ever leaves
    the process towards the LLM provider - CPF/e-mail/phone/plate are never
    forwarded, only the quoting fields matter for extraction."""
    try:
        raw_json = await llm.chat_json(EXTRACTION_SYSTEM, mask_pii(message))
    except (LlmNotConfigured, LlmResponseError):
        return ExtractionResult(profile=current)

    try:
        raw = _RawExtraction.model_validate(raw_json)
    except Exception:
        return ExtractionResult(profile=current)

    extracted = _sanitize(raw)
    return merge_profile(current, extracted)
