import pytest

from eval.check_cost import Cost, NoCalls, table
from pipeline.config import load_config
from pipeline.llm import LLMError


def test_a_missing_answer_is_never_asked_for():
    with pytest.raises(LLMError, match="never makes a live call"):
        NoCalls("openai").complete(model="m")


def test_table():
    text = table([Cost("a", 40, 4, 0.002), Cost("a", 40, 5, 0.004), Cost("b", 20, 4, 0.001)])
    assert "| a | 40 | 4.5 | 0.00300 |" in text
    assert "| 33 | 4.3 | 0.00233 (0.00100 to 0.00400) |" in text


def test_every_model_in_use_has_a_price():
    llm = load_config().llm
    assert set(llm.models.model_dump().values()) <= set(llm.prices)
