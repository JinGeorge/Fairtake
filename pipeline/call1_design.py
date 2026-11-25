"""Call 1: Design (spec §4.2).

Input: the question, optional sub-questions and every kept response, in the
order given (the orchestrator shuffles it with the Call 1 seed). Output:
proposed exclusions (a suggestion only), sub-issues, the codebook with group
types, and redaction spans. Span validation is done by the orchestrator.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from pipeline.config import Settings
from pipeline.llm import LLMClient, Usage
from pipeline.prompting import load_prompt, question_text, responses_block
from schema.report import DesignOutput, DesignWire

CALL = "call1_design"


def run(client: LLMClient, usage: Usage, settings: Settings, *, question: str, sub_questions: Sequence[str] | None,
        order: Sequence[str], texts: Mapping[str, str], seed: int) -> DesignOutput:
    system = load_prompt(CALL, max_stances=settings.pipeline.max_stances)
    user = question_text(question, sub_questions) + "\n\n" + responses_block(order, texts)
    context = {"ids": set(order), "max_stances": settings.pipeline.max_stances,
               "n_sub_questions": len(sub_questions) if sub_questions else None}
    wire = client.call_json(CALL, system, user, DesignWire, usage, seed=seed, context=context)
    return wire.to_internal(context)
