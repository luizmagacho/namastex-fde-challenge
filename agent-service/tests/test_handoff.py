import pytest

from app.handoff import is_sensitive, wants_human

HUMAN_REQUESTS = [
    "quero falar com um atendente",
    "posso falar com uma pessoa de verdade?",
    "voce e um robo?",
    "nao quero falar com o robo",
    "preciso de um humano",
    "pode me transferir pra um atendente",
]

NOT_HUMAN_REQUESTS = [
    "tenho 35 anos",
    "quero o plano completo",
    "e um Corolla 2020",
    "quanto custa o seguro?",
]

SENSITIVE = [
    "isso e uma fraude",
    "vou no procon reclamar",
    "vou chamar meu advogado",
    "isso e ilegal",
    "vou processar a empresa",
]

NOT_SENSITIVE = [
    "tenho 35 anos",
    "meu cep e 01310-100",
    "quero fechar o seguro",
]


@pytest.mark.parametrize("text", HUMAN_REQUESTS)
def test_wants_human_positive(text):
    assert wants_human(text)


@pytest.mark.parametrize("text", NOT_HUMAN_REQUESTS)
def test_wants_human_negative(text):
    assert not wants_human(text)


@pytest.mark.parametrize("text", SENSITIVE)
def test_is_sensitive_positive(text):
    assert is_sensitive(text)


@pytest.mark.parametrize("text", NOT_SENSITIVE)
def test_is_sensitive_negative(text):
    assert not is_sensitive(text)


def test_wants_human_is_case_insensitive():
    assert wants_human("QUERO FALAR COM UM ATENDENTE")
