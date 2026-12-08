"""Shared prompt building for the pipeline's LLM calls.

Prompts live in ``pipeline/prompts/*.md``. Every user message puts respondent
text inside ``<response>`` tags (escaped by ``prepare.wrap``), and nothing else
from respondents ever reaches a prompt.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from string import Template

from pipeline.prepare import wrap
from schema.report import Stance, SubIssue

PROMPTS = Path(__file__).resolve().parent / "prompts"


def load_prompt(name: str, **values: object) -> str:
    text = (PROMPTS / f"{name}.md").read_text(encoding="utf-8")
    return Template(text).substitute(**{k: str(v) for k, v in values.items()})


def responses_block(ids: Iterable[str], texts: Mapping[str, str]) -> str:
    ids = list(ids)
    return "\n".join([f"Responses ({len(ids)}):"] + [wrap(rid, texts[rid]) for rid in ids])


def stance_line(stance: Stance) -> str:
    group = stance.group if stance.group is not None else "null"
    return f"- `{stance.id}` (group: {group}): {stance.label}. {stance.definition}"


def codebook_text(sub_issues: Sequence[SubIssue], codebook: Mapping[str, Sequence[Stance]]) -> str:
    lines = []
    for sub in sub_issues:
        if sub.id not in codebook:
            continue
        kind = " (choice question: every label's group is `none`)" if sub.question_type == "choice" else ""
        lines.append(f"Sub-issue `{sub.id}`{kind}: {sub.description}")
        lines += [stance_line(s) for s in codebook[sub.id]]
        lines.append("")
    return "\n".join(lines).rstrip()


def question_text(question: str, sub_questions: Sequence[str] | None = None) -> str:
    lines = [f"Question: {question}"]
    if sub_questions:
        lines.append("Sub-questions:")
        lines += [f"{i + 1}. {q}" for i, q in enumerate(sub_questions)]
    return "\n".join(lines)


def chunks(items: Sequence[str], size: int) -> list[list[str]]:
    return [list(items[i : i + size]) for i in range(0, len(items), size)] or [[]]
