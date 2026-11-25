"""Calls 2a and 2b: code responses (spec §4.3), with the validation retry (§4.4).

One function runs one pass: the responses in that pass's seeded order, split
into batches of ``coding_batch``, then validation, then (if enabled) one retry
call with only the failed ids. A label that still fails is dropped from the
pass. The two passes never see each other's output or Call 1's proposed
exclusions.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from pipeline.config import Settings
from pipeline.llm import LLMClient, Usage
from pipeline.prompting import chunks, codebook_text, load_prompt, question_text, responses_block
from pipeline.seeds import shuffled
from pipeline.validate import PassValidation, merge_retry, validate_pass
from schema.report import CodingWire, Label, Stance, SubIssue

PROMPT = "call2_code"


def _user(question: str, sub_issues: Sequence[SubIssue], codebook: Mapping[str, Sequence[Stance]],
          ids: Sequence[str], texts: Mapping[str, str]) -> str:
    return "\n\n".join([
        question_text(question),
        "Coding scheme:\n" + codebook_text(sub_issues, codebook),
        responses_block(ids, texts),
    ])


def code_once(client: LLMClient, usage: Usage, call: str, *, question: str, sub_issues: Sequence[SubIssue],
              codebook: Mapping[str, Sequence[Stance]], ids: Sequence[str], texts: Mapping[str, str],
              seed: int) -> tuple[list[Label], dict[str, str]]:
    """One coding call: raw labels and exclusion votes, not yet validated."""
    wire = client.call_json(call, load_prompt(PROMPT), _user(question, sub_issues, codebook, ids, texts),
                            CodingWire, usage, seed=seed)
    return wire.labels, wire.exclusion_votes()


def run_pass(client: LLMClient, usage: Usage, settings: Settings, call: str, *, question: str,
             sub_issues: Sequence[SubIssue], codebook: Mapping[str, Sequence[Stance]], ids: Sequence[str],
             texts: Mapping[str, str], seed: int, retry: bool | None = None) -> PassValidation:
    p = settings.pipeline
    retry = p.validation_retry if retry is None else retry
    order = shuffled(ids, seed) if p.shuffle else list(ids)
    labels: list[Label] = []
    votes: dict[str, str] = {}
    for batch in chunks(order, p.coding_batch):
        if not batch:
            continue
        got, ex = code_once(client, usage, call, question=question, sub_issues=sub_issues, codebook=codebook,
                            ids=batch, texts=texts, seed=seed)
        labels += got
        for rid, reason in ex.items():
            votes.setdefault(rid, reason)
    result = validate_pass(labels, list(ids), codebook, texts, votes)
    if retry and result.failed_ids:
        got, ex = code_once(client, usage, call, question=question, sub_issues=sub_issues, codebook=codebook,
                            ids=result.failed_ids, texts=texts, seed=seed)
        again = validate_pass(got, result.failed_ids, codebook, texts, ex)
        result = merge_retry(result, again, list(codebook))
    return result
