"""Call 3: Write (spec §4.8).

Input per sub-issue: the stances with definitions, their counts as fixed facts,
and the scrubbed responses grouped by stance. When the leakage check fails, a
second call rewords only the failing texts (spec §25). It sees the words they
repeat but no responses, so it has nothing new to copy.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from pipeline.count import CountResult
from pipeline.llm import LLMClient, Usage
from pipeline.finalize import Leak
from pipeline.prepare import wrap
from pipeline.prompting import load_prompt, question_text
from pipeline.wording import respondents
from schema.report import RESERVED_STANCES, RewriteWire, Stance, SubIssue, WriteOutput, WriteWire

CALL = "call3_write"
REWRITE = "rewrite"  # prompt name; the call uses the writing model


def _user(question: str, sub_issues: Sequence[SubIssue], codebook: Mapping[str, Sequence[Stance]],
          count: CountResult, texts: Mapping[str, str]) -> str:
    n = count.n_respondents
    parts = [question_text(question), f"Respondents counted: {n}."]
    by_id = {s.id: s for s in count.sub_issues}
    for sub in sub_issues:
        c = by_id[sub.id]
        parts.append(f"## Sub-issue `{sub.id}`: {sub.description}")
        for stance in codebook[sub.id]:
            k = c.stance_counts.get(stance.id, 0)
            if stance.id in RESERVED_STANCES or k == 0:
                continue
            group = stance.group if stance.group is not None else "null"
            lines = [f"### Stance `{stance.id}` (group: {group}): {stance.label}. {stance.definition}",
                     f"Count (fixed): {k} of {n} {respondents(n)}."]
            lines += [wrap(rid, texts[rid]) for rid in c.stance_members[stance.id]]
            parts.append("\n".join(lines))
    return "\n\n".join(parts)


def run(client: LLMClient, usage: Usage, *, question: str, sub_issues: Sequence[SubIssue],
        codebook: Mapping[str, Sequence[Stance]], count: CountResult, texts: Mapping[str, str],
        seed: int, min_group: int) -> WriteOutput:
    user = _user(question, sub_issues, codebook, count, texts)
    wire = client.call_json(CALL, load_prompt(CALL, min_group=min_group), user, WriteWire, usage, seed=seed)
    return wire.to_internal()


def rewrite(client: LLMClient, usage: Usage, *, question: str, written: WriteOutput, leaks: Sequence[Leak],
            seed: int) -> WriteOutput:
    """``written`` with only the leaking texts reworded. ``leaks`` must already be free of names.

    A text the model leaves out stays as it was, and is then replaced or dropped by the leak check.
    """
    parts = [question_text(question)]
    for i, leak in enumerate(leaks, 1):
        parts.append("\n".join([f"## Text `t{i}`", leak.text, *(f"- don't repeat: {p}" for p in leak.phrases)]))
    wire = client.call_json(CALL, load_prompt(REWRITE), "\n\n".join(parts), RewriteWire, usage, seed=seed)
    new = {t.id: t.text.strip() for t in wire.texts}
    out = written.model_copy(deep=True)
    for i, leak in enumerate(leaks, 1):
        text = new.get(f"t{i}")
        if not text:
            continue
        if leak.stance is not None:
            out.summaries[leak.sub_issue][leak.stance] = text
        else:
            out.common_ground[leak.sub_issue][leak.point].point = text
    return out
