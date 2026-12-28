"""Find the names of people in the responses, and remove them (spec §16).

One LLM call lists the names; code does the rest. A listed name counts only if
it really is in the responses. Names in the poll's question are kept, because
the report has to be able to mention them. The others are taken out of what the
writing call sees, and no report text may hold them.

A name the model misses is not removed: the writing call's instructions and
Call 4 are still the only protection there.

Names are held in memory only. Nothing here logs or stores them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from pipeline.llm import LLMClient, Usage
from pipeline.prepare import SCRUB_TOKENS, PreparedPoll
from pipeline.prompting import load_prompt
from schema.report import FoundNames, Stance, SubIssue

CALL = "find_names"
REMOVED = "[removed]"  # the writing prompt already says what this means

_POSSESSIVE = re.compile(r"['’]s?$")
_WORD = re.compile(r"[^\W_]+")
_MIN_PART = 2
# Words that come with a name but don't identify anyone on their own.
_NOT_A_NAME = frozenset("mr mrs ms miss mx dr prof professor sir dame lady lord rev reverend father sister brother "
                        "uncle aunt auntie the and of de da di du del la le el van von der den bin al".split())


def _pattern(name: str, *, ignore_case: bool = False) -> re.Pattern[str]:
    """``name`` as whole words, with either apostrophe and any spacing."""
    body = r"\s+".join(re.sub(r"['’]", "['’]", re.escape(word)) for word in name.split())
    return re.compile(rf"(?<!\w){body}(?!\w)", re.IGNORECASE if ignore_case else 0)


def _spellings(name: str, texts: Iterable[str]) -> set[str]:
    """How the responses write ``name``: as given if they do, else in whatever case they use."""
    texts = list(texts)
    exact = _pattern(name)
    if any(exact.search(t) for t in texts):
        return {name}
    loose = _pattern(name, ignore_case=True)
    return {" ".join(m.group(0).split()) for t in texts for m in loose.finditer(t)}


class Names:
    """The confirmed names of one poll, and what to do with them.

    A single word is matched in the case it was written in, so a person named
    Will doesn't take the word "will" with them. Full names match in any case.
    """

    def __init__(self, listed: Iterable[str], texts: Iterable[str], question: str):
        texts = list(texts)
        full: set[str] = set()
        words: set[str] = set()
        for raw in listed:
            name = _POSSESSIVE.sub("", " ".join(raw.split()).strip(" .,;:!?\"“”()"))
            if not _WORD.search(name) or any(token[1:-1] in name for token in SCRUB_TOKENS):
                continue
            for spelling in _spellings(name, texts):
                parts = spelling.split()
                if len(parts) > 1 and not _pattern(spelling, ignore_case=True).search(question):
                    full.add(spelling)
                for part in parts:
                    bare = part.strip(".,")
                    if (len(bare) >= _MIN_PART and bare.lower() not in _NOT_A_NAME
                            and not _pattern(bare, ignore_case=True).search(question)):
                        words.add(bare)
        self.full, self.words = frozenset(full), frozenset(words)
        capitals = {w[0].upper() + w[1:] for w in words}  # how a report would write "dave"
        whole = [_pattern(n, ignore_case=True) for n in sorted(full, key=len, reverse=True)]
        self._remove = whole + [_pattern(w) for w in sorted(words | capitals, key=len, reverse=True)]
        self._block = whole + [_pattern(w) for w in sorted(capitals, key=len, reverse=True)]
        self._id_words = {w.lower() for w in words}

    def __bool__(self) -> bool:
        return bool(self.words or self.full)

    def remove(self, text: str) -> tuple[str, int]:
        """``text`` without the names, and how many mentions were taken out."""
        n = 0
        for pattern in self._remove:
            text, k = pattern.subn(REMOVED, text)
            n += k
        return text, n

    def clean(self, text: str) -> str:
        return self.remove(text)[0]

    def found_in(self, text: str) -> bool:
        """Whether report text names someone. A lower-case "will" isn't a person named Will."""
        return any(p.search(text) for p in self._block)

    def in_id(self, raw_id: str) -> bool:
        """Whether a stance or sub-issue id, such as ``back_dave``, is built from a name."""
        return bool(self._id_words & set(_WORD.findall(raw_id.lower())))


def run(client: LLMClient, usage: Usage, *, prepared: PreparedPoll, seed: int) -> Names:
    user = "\n".join([f"Responses ({len(prepared.kept_ids)}):", *(prepared.wrapped[rid] for rid in prepared.kept_ids)])
    out = client.call_json(CALL, load_prompt(CALL), user, FoundNames, usage, seed=seed)
    return Names(out.names, [prepared.scrubbed[rid] for rid in prepared.kept_ids], prepared.question)


def clean_for_writing(names: Names, texts: Mapping[str, str], sub_issues: Iterable[SubIssue],
                      codebook: Mapping[str, Iterable[Stance]]):
    """What the writing call sees, without names: responses, sub-issues, stances, and mentions removed."""
    cleaned, removed = {}, 0
    for rid, text in texts.items():
        cleaned[rid], n = names.remove(text)
        removed += n
    subs = [s.model_copy(update={"description": names.clean(s.description)}) for s in sub_issues]
    book = {sid: [s.model_copy(update={"label": names.clean(s.label), "definition": names.clean(s.definition)})
                  for s in stances] for sid, stances in codebook.items()}
    return cleaned, subs, book, removed
