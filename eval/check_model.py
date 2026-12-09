"""Check that one model works with the pipeline's LLM client before switching config.yaml to it.

    python -m eval.check_model                          # gpt-6-luna, defaults below
    python -m eval.check_model --reasoning-effort low --poll poll4_parking_rules

Uses the provider, key and endpoint from config.yaml, but the model and the
options given here; config.yaml is not changed and the response cache is off.
The exact model name given is used: there is no fallback to another model.

Checks, in order (each stops the script if it fails):
1. the model exists for this API key;
2. a tiny structured call through ``LLMClient.call_json`` (strict JSON schema, seed,
   the configured max-tokens parameter);
3. with ``--poll``: the pipeline's real Call 1 (design) on that eval poll, to see a
   realistic call's tokens and latency against the output cap.
Prints no respondent text and no API key.
"""

from __future__ import annotations

import argparse
import sys
import time

from pydantic import BaseModel

from pipeline import call1_design
from pipeline.config import load_config
from pipeline.llm import LLMClient, LLMError, Usage, api_key
from pipeline.loader import load_poll
from pipeline.prepare import prepare

DEFAULT_MODEL = "gpt-6-luna"
SLOT = "call1_design"  # the model slot the checks run under; every slot gets the same model here


class Legs(BaseModel):
    animal: str
    legs: int


def _settings(args: argparse.Namespace):
    settings = load_config()
    llm = settings.llm
    models = llm.models.model_copy(update={slot: args.model for slot in type(llm.models).model_fields})
    extra = dict(llm.extra_body)
    if args.reasoning_effort:
        extra["reasoning_effort"] = args.reasoning_effort
    llm = llm.model_copy(update={
        "models": models,
        "temperature": None if args.temperature is None else args.temperature,
        "extra_body": extra,
        "timeout_s": args.timeout,
        "max_retries": 0,  # fail fast: a check should show the first error
        "max_output_tokens_by_call": {SLOT: args.max_output_tokens},
        "cache_dir": None,
    })
    return settings, llm


def _report(step: str, usage: Usage, seconds: float) -> None:
    call = usage.calls[-1]
    print(f"OK   {step}: {call.input_tokens} in / {call.output_tokens} out tokens, {seconds:.1f} s"
          + (", repaired once" if call.repaired else "") + (", retried after a cut-off" if call.cutoff_retry else ""))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"exact model name (default {DEFAULT_MODEL})")
    parser.add_argument("--temperature", type=float, default=None, help="default: not sent (reasoning models need this)")
    parser.add_argument("--reasoning-effort", default="", help="sent as reasoning_effort if given (none, low, medium, high)")
    parser.add_argument("--max-output-tokens", type=int, default=8000, help="output cap for these calls (default 8000)")
    parser.add_argument("--timeout", type=float, default=300, help="seconds per request (default 300)")
    parser.add_argument("--poll", default="", help="also run the pipeline's Call 1 on this eval poll")
    args = parser.parse_args(argv)

    settings, llm = _settings(args)
    print(f"Model {args.model!r} via {llm.provider} ({llm.base_url or 'default endpoint'}), "
          f"temperature={'not sent' if llm.temperature is None else llm.temperature}, "
          f"extra_body={llm.extra_body or {}}, cap={args.max_output_tokens}, timeout={args.timeout:g}s")

    # 1. The model exists for this key (free request).
    if llm.provider == "openai":
        from openai import NotFoundError, OpenAI

        try:
            OpenAI(api_key=api_key(llm.api_key_env), base_url=llm.base_url, timeout=60).models.retrieve(args.model)
        except NotFoundError:
            print(f"FAIL model: {args.model!r} is not available to this API key. Check the exact name.")
            return 1
        except LLMError as err:
            print(f"FAIL key: {err}")
            return 1
        print(f"OK   model: {args.model!r} exists for this key")

    client = LLMClient(llm, cache_dir=None)

    # 2. A tiny structured call through the pipeline's client.
    usage = Usage()
    start = time.perf_counter()
    try:
        out = client.call_json(SLOT, "Answer in JSON.", "How many legs does a cat have?", Legs, usage, seed=123)
    except LLMError as err:
        cause = err.__cause__
        detail = f" ({getattr(cause, 'message', cause)})" if cause else ""
        print(f"FAIL tiny structured call: {err}{detail}")
        return 1
    _report("tiny structured call", usage, time.perf_counter() - start)
    if out.legs != 4:
        print(f"WARN tiny structured call answered {out.legs} legs; expected 4")

    # 3. Optional: the pipeline's real Call 1 on an eval poll.
    if args.poll:
        poll = load_poll(args.poll, settings)
        prepared = prepare(poll, settings.pipeline, settings.scrub)
        if prepared.status != "ok":
            print(f"FAIL Call 1: poll {args.poll} did not pass prepare ({prepared.status})")
            return 1
        start = time.perf_counter()
        try:
            design = call1_design.run(client, usage, settings.model_copy(update={"llm": llm}),
                                      question=poll.question, sub_questions=poll.sub_questions,
                                      order=list(prepared.kept_ids), texts=prepared.scrubbed, seed=123)
        except LLMError as err:
            cause = err.__cause__
            detail = f" ({getattr(cause, 'message', cause)})" if cause else ""
            print(f"FAIL Call 1 on {args.poll}: {err}{detail}")
            return 1
        _report(f"Call 1 on {args.poll}", usage, time.perf_counter() - start)
        for sub in design.sub_issues:
            stances = [s.id for s in design.codebook[sub.id]]
            print(f"     sub-issue {sub.id} ({sub.question_type}): {len(stances)} stances: {', '.join(stances)}")

    print("All checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
