"""Call 4: Privacy review (spec §4.10).

Input: only the report strings users will see. No responses. Output: the
strings that could identify one person in a small group. Code replaces them
with the usual fallbacks; there is no regeneration.
"""

from __future__ import annotations

from collections.abc import Sequence

from pipeline.llm import LLMClient, Usage
from pipeline.prompting import load_prompt
from schema.report import PrivacyOutput

CALL = "call4_privacy"


def run(client: LLMClient, usage: Usage, *, strings: Sequence[str], seed: int) -> list[str]:
    """Flagged strings, limited to ones that really are in the report."""
    if not strings:
        return []
    user = "Report strings:\n" + "\n".join(f"{i + 1}. {s}" for i, s in enumerate(strings))
    out = client.call_json(CALL, load_prompt(CALL), user, PrivacyOutput, usage, seed=seed)
    known = set(strings)
    return list(dict.fromkeys(f.string for f in out.flagged if f.string in known))
