import pytest

from app.pii import contains_pii, mask

# Real formats observed in dataset/conversations.parquet (docs/PLAN.md Phase 0).
POSITIVE_CASES = [
    ("Tenho 47 anos, cep 04831-215, cpf 950.301.049-76", "[CPF]"),
    ("meu email é ursula.souza@gmail.com e o whats é esse mesmo +55 21 97224-2584", "[EMAIL]"),
    ("meu email é ursula.souza@gmail.com e o whats é esse mesmo +55 21 97224-2584", "[TELEFONE]"),
    ("a placa é WQM1J72 se precisar", "[PLACA]"),
    ("a placa é ABC-1234 se precisar", "[PLACA]"),
]

NEGATIVE_CASES = [
    "e um Kwid 2018",
    "Toyota Corolla, ano 2008",
    "cep 01310-100",
    "tenho 35 anos",
    "quero o plano completo",
]


@pytest.mark.parametrize("text,placeholder", POSITIVE_CASES)
def test_mask_replaces_pii(text, placeholder):
    assert placeholder in mask(text)
    assert contains_pii(text)


@pytest.mark.parametrize("text", NEGATIVE_CASES)
def test_mask_leaves_non_pii_untouched(text):
    assert mask(text) == text
    assert not contains_pii(text)


def test_cpf_masked_and_removed():
    masked = mask("cpf 950.301.049-76")
    assert "950.301.049-76" not in masked


def test_email_and_phone_both_masked_in_same_message():
    masked = mask("meu email é a@b.com e o whats é +55 21 97224-2584")
    assert "a@b.com" not in masked
    assert "97224-2584" not in masked
    assert "[EMAIL]" in masked
    assert "[TELEFONE]" in masked


def test_masking_is_idempotent():
    once = mask("cpf 950.301.049-76")
    twice = mask(once)
    assert once == twice


def test_cep_never_masked():
    assert mask("Tenho 47 anos, cep 04831-215, cpf 950.301.049-76") == (
        "Tenho 47 anos, cep 04831-215, cpf [CPF]"
    )
