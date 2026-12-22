"""Shared prompt building for the pipeline's LLM calls.

Prompts live in ``pipeline/prompts/*.md``. Every user message puts respondent
text inside ``<response>`` tags (escaped by ``prepare.wrap``), and nothing else
from respondents ever reaches a prompt.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from string import Template

PROMPTS = Path(__file__).resolve().parent / "prompts"


def load_prompt(name: str, **values: object) -> str:
    text = (PROMPTS / f"{name}.md").read_text(encoding="utf-8")
    return Template(text).substitute(**{k: str(v) for k, v in values.items()})


def question_text(question: str, sub_questions: Sequence[str] | None = None) -> str:
    lines = [f"Question: {question}"]
    if sub_questions:
        lines.append("Sub-questions:")
        lines += [f"{i + 1}. {q}" for i, q in enumerate(sub_questions)]
    return "\n".join(lines)
