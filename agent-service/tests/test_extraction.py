import pytest

from app.extraction import extract_and_merge
from app.llm_client import LlmResponseError
from app.models import LeadProfile
from tests.conftest import FakeLlm


async def test_extracts_and_merges_new_fields():
    llm = FakeLlm([{"idade": 35, "veiculo_ano": None, "cep": "01310-100", "plano_id": None, "data_inicio": None}])
    result = await extract_and_merge(llm, "Tenho 35 anos, cep 01310-100", LeadProfile())
    assert result.profile.idade == 35
    assert result.profile.cep == "01310-100"
    assert result.conflicts == []


async def test_accumulates_across_turns():
    llm = FakeLlm([{"idade": 35, "veiculo_ano": None, "cep": None, "plano_id": None, "data_inicio": None}])
    r1 = await extract_and_merge(llm, "tenho 35 anos", LeadProfile())

    llm2 = FakeLlm([{"idade": None, "veiculo_ano": 2018, "cep": None, "plano_id": "completo", "data_inicio": None}])
    r2 = await extract_and_merge(llm2, "e um Kwid 2018, quero o completo", r1.profile)

    assert r2.profile.idade == 35
    assert r2.profile.veiculo_ano == 2018
    assert r2.profile.plano_id == "completo"


async def test_conflicting_value_is_flagged_not_overwritten():
    current = LeadProfile(idade=35)
    llm = FakeLlm([{"idade": 45, "veiculo_ano": None, "cep": None, "plano_id": None, "data_inicio": None}])
    result = await extract_and_merge(llm, "ah, na verdade tenho 45", current)

    assert result.profile.idade == 35, "must not silently overwrite a confirmed value"
    assert len(result.conflicts) == 1
    assert result.conflicts[0].field == "idade"
    assert result.conflicts[0].previous == 35
    assert result.conflicts[0].new == 45


async def test_same_value_reextracted_is_not_a_conflict():
    current = LeadProfile(idade=35)
    llm = FakeLlm([{"idade": 35, "veiculo_ano": None, "cep": None, "plano_id": None, "data_inicio": None}])
    result = await extract_and_merge(llm, "tenho 35 anos mesmo", current)
    assert result.conflicts == []
    assert result.profile.idade == 35


@pytest.mark.parametrize(
    "raw",
    [
        {"idade": 999, "veiculo_ano": None, "cep": None, "plano_id": None, "data_inicio": None},
        {"idade": None, "veiculo_ano": "not-a-year", "cep": None, "plano_id": None, "data_inicio": None},
        {"idade": None, "veiculo_ano": None, "cep": "abc", "plano_id": None, "data_inicio": None},
        {"idade": None, "veiculo_ano": None, "cep": None, "plano_id": "platinum", "data_inicio": None},
        {"idade": None, "veiculo_ano": None, "cep": None, "plano_id": None, "data_inicio": "ontem"},
    ],
)
async def test_invalid_values_are_dropped_not_raised(raw):
    llm = FakeLlm([raw])
    result = await extract_and_merge(llm, "mensagem qualquer", LeadProfile())
    assert result.profile == LeadProfile()
    assert result.conflicts == []


async def test_llm_not_configured_leaves_profile_unchanged():
    from app.llm_client import LlmClient

    unconfigured = LlmClient()  # no api_key set -> LlmNotConfigured internally
    current = LeadProfile(idade=35)
    result = await extract_and_merge(unconfigured, "qualquer coisa", current)
    assert result.profile == current
    assert result.conflicts == []


async def test_malformed_llm_response_does_not_raise():
    class BrokenLlm(FakeLlm):
        async def chat_json(self, system, user, max_tokens=1024):
            raise LlmResponseError("not valid json")

    current = LeadProfile(idade=35)
    result = await extract_and_merge(BrokenLlm(), "qualquer coisa", current)
    assert result.profile == current
    assert result.conflicts == []


async def test_vehicle_year_from_free_text_dataset_style():
    llm = FakeLlm([{"idade": None, "veiculo_ano": 2008, "cep": None, "plano_id": None, "data_inicio": None}])
    result = await extract_and_merge(llm, "Toyota Corolla, ano 2008", LeadProfile())
    assert result.profile.veiculo_ano == 2008
