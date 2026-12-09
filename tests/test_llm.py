"""LLM wrapper tests. No network: every provider client here is a fake."""

import json
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from pipeline.config import load_config
from pipeline.llm import (
    CUTOFF_RETRY_SEED_OFFSET,
    AnthropicTransport,
    Completion,
    LLMClient,
    LLMError,
    OpenAITransport,
    OutputCutOff,
    Usage,
    api_key,
    strict_json_schema,
    strip_thinking,
)
from schema.report import NaiveBaselineOutput, StrongBaselineOutput

CFG = load_config()


OPENAI_DEFAULTS = dict(structured_output="json_schema", max_tokens_param="max_completion_tokens",
                       top_p=None, extra_body={}, base_url=None)


def llm_settings(**updates):
    """OpenAI-style defaults, whatever provider config.yaml names; tests opt in to other options."""
    models = CFG.llm.models.model_copy(update={"baseline": "fake-model"})
    return CFG.llm.model_copy(update={"models": models, **OPENAI_DEFAULTS, **updates})


class Answer(BaseModel):
    title: str  # a property named like a JSON-schema keyword must survive
    n: int
    note: str | None


class FakeTransport:
    provider = "fake"

    def __init__(self, *texts):
        self.texts = list(texts)
        self.calls = []

    def complete(self, **kwargs):
        self.calls.append(kwargs)
        item = self.texts.pop(0)
        if isinstance(item, Exception):
            raise item
        return Completion(item, input_tokens=1000, output_tokens=200)


# ---------------------------------------------------------------------------
# Strict schema
# ---------------------------------------------------------------------------


def _objects(node):
    if isinstance(node, dict):
        if "properties" in node:
            yield node
        for value in node.values():
            yield from _objects(value)
    elif isinstance(node, list):
        for item in node:
            yield from _objects(item)


@pytest.mark.parametrize("model", [Answer, StrongBaselineOutput, NaiveBaselineOutput])
def test_strict_schema_requires_every_property(model):
    schema = strict_json_schema(model)
    objects = list(_objects(schema))
    assert objects
    for obj in objects:
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])
    assert "minItems" not in json.dumps(schema)


def test_strict_schema_keeps_property_names_that_look_like_keywords():
    assert "title" in strict_json_schema(Answer)["properties"]


def test_strict_schema_rejects_maps():
    class WithMap(BaseModel):
        counts: dict[str, int]

    with pytest.raises(ValueError, match="free-form"):
        strict_json_schema(WithMap)


# ---------------------------------------------------------------------------
# Client: validation, repair, cache, cost
# ---------------------------------------------------------------------------


def test_valid_answer_is_parsed_and_logged():
    transport = FakeTransport('{"title": "x", "n": 3, "note": null}')
    client = LLMClient(llm_settings(), transport, cache_dir=None)
    usage = Usage()
    out = client.call_json("baseline", "sys", "user", Answer, usage, seed=7)
    assert out.n == 3
    call = transport.calls[0]
    assert (call["model"], call["seed"], call["schema_name"]) == ("fake-model", 7, "Answer")
    assert usage.n_calls == 1 and usage.calls[0].repaired is False
    assert usage.cost_usd is None  # no price configured


def test_one_repair_then_success():
    transport = FakeTransport('{"title": "x"}', '{"title": "x", "n": 1, "note": "ok"}')
    usage = Usage()
    out = LLMClient(llm_settings(), transport, cache_dir=None).call_json("baseline", "s", "u", Answer, usage)
    assert out.n == 1
    assert "did not match the required format" in transport.calls[1]["user"]
    assert usage.calls[0].repaired and usage.calls[0].input_tokens == 2000


def test_second_failure_raises():
    transport = FakeTransport("not json", '{"n": "three"}')
    with pytest.raises(LLMError, match="after one repair"):
        LLMClient(llm_settings(), transport, cache_dir=None).call_json("baseline", "s", "u", Answer, Usage())


class TimeoutTransport(FakeTransport):
    def complete(self, **kwargs):
        raise TimeoutError("Request timed out.")


def test_provider_error_becomes_llm_error():
    with pytest.raises(LLMError, match="TimeoutError after retries"):
        LLMClient(llm_settings(), TimeoutTransport(), cache_dir=None).call_json("baseline", "s", "u", Answer, Usage())


def test_cache_serves_repeat_calls(tmp_path):
    transport = FakeTransport('{"title": "x", "n": 3, "note": null}')
    client = LLMClient(llm_settings(), transport, cache_dir=tmp_path / "cache")
    usage = Usage()
    for _ in range(2):
        client.call_json("baseline", "s", "u", Answer, usage, seed=1)
    assert len(transport.calls) == 1
    assert [c.cached for c in usage.calls] == [False, True]
    assert len(list((tmp_path / "cache").glob("*.json"))) == 1


def test_cache_key_changes_with_seed(tmp_path):
    transport = FakeTransport('{"title": "x", "n": 3, "note": null}', '{"title": "y", "n": 4, "note": null}')
    client = LLMClient(llm_settings(), transport, cache_dir=tmp_path)
    assert client.call_json("baseline", "s", "u", Answer, Usage(), seed=1).n == 3
    assert client.call_json("baseline", "s", "u", Answer, Usage(), seed=2).n == 4


def test_cost_from_prices():
    data = llm_settings().model_dump()
    data["prices"] = {"fake-model": {"input": 2.0, "output": 10.0}}
    settings = type(CFG.llm).model_validate(data)
    usage = Usage()
    LLMClient(settings, FakeTransport('{"title": "x", "n": 1, "note": null}'), cache_dir=None).call_json(
        "baseline", "s", "u", Answer, usage)
    assert usage.cost_usd == pytest.approx((1000 * 2 + 200 * 10) / 1e6)


GOOD = '{"title": "x", "n": 1, "note": null}'


def test_cut_off_answer_is_asked_once_more_with_a_new_seed():
    transport = FakeTransport(OutputCutOff(1000, 4000), GOOD)
    usage = Usage()
    out = LLMClient(llm_settings(), transport, cache_dir=None).call_json("baseline", "s", "u", Answer, usage, seed=7)
    assert out.n == 1
    assert [c["seed"] for c in transport.calls] == [7, 7 + CUTOFF_RETRY_SEED_OFFSET]
    log = usage.calls[0]
    assert usage.n_calls == 1 and log.cutoff_retry and not log.repaired
    assert (log.input_tokens, log.output_tokens) == (2000, 4200)  # the cut-off answer's tokens still count


def test_cut_off_retry_keeps_a_missing_seed_missing():
    transport = FakeTransport(OutputCutOff(), GOOD)
    LLMClient(llm_settings(), transport, cache_dir=None).call_json("baseline", "s", "u", Answer, Usage())
    assert [c["seed"] for c in transport.calls] == [None, None]


def test_cut_off_twice_raises_with_the_call_name():
    transport = FakeTransport(OutputCutOff(), OutputCutOff())
    with pytest.raises(LLMError, match=r"baseline: .*cut off .*also on a retry"):
        LLMClient(llm_settings(), transport, cache_dir=None).call_json("baseline", "s", "u", Answer, Usage(), seed=1)


def test_cut_off_retry_then_repair():
    transport = FakeTransport(OutputCutOff(), '{"title": "x"}', GOOD)
    usage = Usage()
    LLMClient(llm_settings(), transport, cache_dir=None).call_json("baseline", "s", "u", Answer, usage, seed=1)
    assert len(transport.calls) == 3 and usage.calls[0].cutoff_retry and usage.calls[0].repaired


def test_cut_off_is_cached_and_replayed(tmp_path):
    first = FakeTransport(OutputCutOff(10, 20), GOOD)
    LLMClient(llm_settings(), first, cache_dir=tmp_path).call_json("baseline", "s", "u", Answer, Usage(), seed=3)
    again = FakeTransport()
    usage = Usage()
    LLMClient(llm_settings(), again, cache_dir=tmp_path).call_json("baseline", "s", "u", Answer, usage, seed=3)
    assert again.calls == [] and usage.calls[0].cached and usage.calls[0].cutoff_retry


def test_per_call_output_cap():
    settings = llm_settings(max_output_tokens_by_call={"call1_design": 4000})
    models = settings.models.model_copy(update={"call1_design": "fake-model"})
    transport = FakeTransport(GOOD, GOOD)
    client = LLMClient(settings.model_copy(update={"models": models}), transport, cache_dir=None)
    client.call_json("call1_design", "s", "u", Answer, Usage())
    client.call_json("baseline", "s", "u", Answer, Usage())
    assert [c["max_output_tokens"] for c in transport.calls] == [4000, settings.max_output_tokens]


@pytest.mark.parametrize("caps, match", [({"call9": 4000}, "unknown call slots"), ({"call1_design": 10}, "below 256")])
def test_output_caps_are_checked(caps, match):
    data = llm_settings().model_dump()
    data["max_output_tokens_by_call"] = caps
    with pytest.raises(ValueError, match=match):
        type(CFG.llm).model_validate(data)


def test_unset_model_is_refused():
    models = CFG.llm.models.model_copy(update={"call1_design": "CHANGE_ME"})
    client = LLMClient(CFG.llm.model_copy(update={"models": models}), FakeTransport(), cache_dir=None)
    with pytest.raises(LLMError, match="llm.models.call1_design"):
        client.call_json("call1_design", "s", "u", Answer, Usage())


def test_missing_api_key_names_the_variable(monkeypatch):
    monkeypatch.delenv("FAIRTAKE_TEST_KEY", raising=False)
    with pytest.raises(LLMError, match="FAIRTAKE_TEST_KEY"):
        api_key("FAIRTAKE_TEST_KEY")


# ---------------------------------------------------------------------------
# Transports, with fake SDK clients
# ---------------------------------------------------------------------------


def _openai_client(content="{}", finish="stop", refusal=None):
    captured = {}

    def create(**kwargs):
        captured.update(kwargs)
        message = SimpleNamespace(content=content, refusal=refusal)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish)],
                               usage=SimpleNamespace(prompt_tokens=11, completion_tokens=5))

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))), captured


ARGS = dict(model="m", system="sys", user="usr", schema_name="Answer", schema={"type": "object"},
            seed=2**40 + 3, temperature=0, max_output_tokens=500)


def test_openai_request_shape():
    client, captured = _openai_client('{"a": 1}')
    out = OpenAITransport(llm_settings(), client).complete(**ARGS)
    assert out == Completion('{"a": 1}', 11, 5)
    assert captured["response_format"]["json_schema"]["strict"] is True
    assert captured["messages"][0] == {"role": "system", "content": "sys"}
    assert captured["seed"] < 2**31 and captured["temperature"] == 0
    assert captured["max_completion_tokens"] == 500


def test_openai_omits_temperature_when_null():
    client, captured = _openai_client()
    OpenAITransport(llm_settings(), client).complete(**{**ARGS, "temperature": None})
    assert "temperature" not in captured


@pytest.mark.parametrize("kwargs, match", [({"refusal": "no"}, "refused"), ({"finish": "length"}, "cut off")])
def test_openai_refusal_and_truncation(kwargs, match):
    client, _ = _openai_client(**kwargs)
    with pytest.raises(LLMError, match=match):
        OpenAITransport(llm_settings(), client).complete(**ARGS)


def test_openai_cut_off_carries_its_tokens():
    client, _ = _openai_client(finish="length")
    with pytest.raises(OutputCutOff) as err:
        OpenAITransport(llm_settings(), client).complete(**ARGS)
    assert (err.value.input_tokens, err.value.output_tokens) == (11, 5)


def test_nim_request_shape():
    settings = llm_settings(structured_output="guided_json", max_tokens_param="max_tokens", top_p=0.95,
                            extra_body={"chat_template_kwargs": {"enable_thinking": True}})
    client, captured = _openai_client('{"a": 1}')
    OpenAITransport(settings, client).complete(**ARGS)
    assert "response_format" not in captured and "max_completion_tokens" not in captured
    assert captured["max_tokens"] == 500 and captured["top_p"] == 0.95
    assert captured["extra_body"]["nvext"]["guided_json"] == {"type": "object"}
    assert captured["extra_body"]["chat_template_kwargs"] == {"enable_thinking": True}


def test_prompt_mode_puts_the_schema_in_the_system_prompt():
    client, captured = _openai_client()
    OpenAITransport(llm_settings(structured_output="prompt"), client).complete(**ARGS)
    assert "response_format" not in captured and "extra_body" not in captured
    assert '{"type": "object"}' in captured["messages"][0]["content"]


def test_default_request_has_no_extra_fields():
    client, captured = _openai_client()
    OpenAITransport(llm_settings(), client).complete(**ARGS)
    assert "top_p" not in captured and "extra_body" not in captured and "max_tokens" not in captured


@pytest.mark.parametrize("raw", [
    '<think>count them... {"n": 9}</think>\n{"a": 1}',
    '```json\n{"a": 1}\n```',
    '<think>x</think>```json\n{"a": 1}\n```',
    '{"a": 1}',
])
def test_thinking_and_fences_are_stripped(raw):
    assert strip_thinking(raw) == '{"a": 1}'


def test_transport_options_change_the_cache_key(tmp_path):
    a = LLMClient(llm_settings(), FakeTransport(), cache_dir=tmp_path)
    b = LLMClient(llm_settings(top_p=0.9), FakeTransport(), cache_dir=tmp_path)
    payload = {"model": "m", "seed": 1}
    assert a._cache_path(payload) != b._cache_path(payload)


def test_anthropic_uses_a_forced_tool_call():
    captured = {}

    def create(**kwargs):
        captured.update(kwargs)
        block = SimpleNamespace(type="tool_use", input={"a": 1})
        return SimpleNamespace(content=[block], stop_reason="tool_use",
                               usage=SimpleNamespace(input_tokens=9, output_tokens=4))

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    out = AnthropicTransport(llm_settings(), client).complete(**ARGS)
    assert json.loads(out.text) == {"a": 1} and out.input_tokens == 9
    assert captured["tool_choice"] == {"type": "tool", "name": "Answer"}
    assert "seed" not in captured
