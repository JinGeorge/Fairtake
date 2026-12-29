"""Call 3: Write (spec §4.8).

Input per sub-issue: the stances with definitions, their counts as fixed facts,
and the scrubbed responses grouped by stance. A second call is made only when
the leakage check fails, naming the offending strings.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from pipeline.count import CountResult
from pipeline.llm import LLMClient, Usage
from pipeline.prepare import wrap
from pipeline.prompting import load_prompt, question_text
from pipeline.wording import respondents
from schema.report import RESERVED_STANCES, Stance, SubIssue, WriteOutput, WriteWire

CALL = "call3_write"
REWRITE_NOTE = (
    "\n\nYour previous answer quoted respondents too closely or named someone in these strings. "
    "Rewrite them in your own words, and return the complete answer again:\n{strings}"
)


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
        seed: int, min_group: int, offending: Sequence[str] = ()) -> WriteOutput:
    user = _user(question, sub_issues, codebook, count, texts)
    if offending:
        user += REWRITE_NOTE.format(strings="\n".join(f"- {s}" for s in offending))
    wire = client.call_json(CALL, load_prompt(CALL, min_group=min_group), user, WriteWire, usage, seed=seed)
    return wire.to_internal()
