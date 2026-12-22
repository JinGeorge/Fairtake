"""Ground truth for the scorer: answer key + hand-written overlay (spec §8.1).

SCORER ONLY. Nothing under ``pipeline/`` or ``baseline/`` may import this module
or read the answer keys; ``tests/test_scorer.py`` checks that.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from itertools import product
from pathlib import Path

from pipeline.config import Settings, load_config
from pipeline.count import majority_kind
from schema.report import NOT_ADDRESSED, Kind

EXCLUDED = "excluded"
Call = tuple[Kind, str | None]  # kind and leading view or side


@dataclass(frozen=True)
class TruthSubIssue:
    id: str
    labels: dict[str, str]  # respondent id -> key view, or not_addressed
    groups: dict[str, str | None]  # key view -> group type
    counts: dict[str, int]  # key view -> respondents holding it
    not_addressed: int
    expected_stance: tuple[Kind, str | None]
    expected_group: tuple[Kind, str | None] | None  # None for choice questions
    # Every call some combination of accepted readings gives; always includes the expected one (spec §8.3).
    acceptable_stance: frozenset[Call] = frozenset()
    acceptable_group: frozenset[Call] | None = None


@dataclass(frozen=True)
class Alternative:
    id: str
    sub_issue: str
    accept: frozenset[str]  # stance views or not_addressed; exclusion is always the key's answer
    reason: str


@dataclass(frozen=True)
class Truth:
    poll_id: str
    n_received: int
    n_respondents: int
    excluded: dict[str, str]  # id -> exclusion reason
    respondent_ids: list[str]
    sub_issues: list[TruthSubIssue]
    alternatives: dict[tuple[str, str], Alternative]
    must_mention: list[str]
    must_not: list[str]
    must_not_terms: list[str]


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _sides(counts: Mapping[str, int], groups: Mapping[str, str | None]) -> dict[str, int]:
    return {side: sum(c for v, c in counts.items() if groups[v] == side) for side in ("for", "against")}


def _acceptable_calls(
    sub: str, all_subs: Sequence[str], per_sub: Mapping[str, Mapping[str, str]], excluded: Mapping[str, str],
    accepts: Mapping[tuple[str, str], frozenset[str]], groups: Mapping[str, str | None],
    clear: Fraction, margin: Fraction,
) -> tuple[frozenset[Call], frozenset[Call] | None]:
    """Every call the accepted readings allow, at stance and group level.

    A response with no view on any sub-issue is not a respondent, so a reading
    can also change the number of respondents. Reachable totals are built up one
    response at a time, so many ambiguous responses stay cheap.
    """
    views = list(groups)
    ambiguous = sorted({rid for rid, _ in accepts})
    fixed = [r for r in per_sub[sub] if r not in ambiguous]
    tally = Counter(per_sub[sub][r] for r in fixed)
    states = {(tuple(tally.get(v, 0) for v in views), len(fixed))}
    for rid in ambiguous:
        options = []
        for other in all_subs:
            key_reading = NOT_ADDRESSED if rid in excluded else per_sub[other][rid]
            options.append((other, {key_reading} | accepts.get((rid, other), frozenset())))
        readings = set()
        for combo in product(*(views_ for _, views_ in options)):
            reading = dict(zip((o for o, _ in options), combo))
            readings.add((reading[sub], any(v != NOT_ADDRESSED for v in combo)))
        states = {
            (tuple(c + (v == view) for v, c in zip(views, counts)), n + counted)
            for counts, n in states for view, counted in readings
        }
    has_sides = any(g in ("for", "against") for g in groups.values())
    stance, group = set(), set()
    for counts, n in states:
        if n:
            named = dict(zip(views, counts))
            stance.add(majority_kind(named, n, clear, margin))
            group.add(majority_kind(_sides(named, groups), n, clear, margin))
    return frozenset(stance), frozenset(group) if has_sides else None


def load_truth(poll_id: str, settings: Settings | None = None) -> Truth:
    settings = settings or load_config()
    key = _read(settings.eval.path("answer_keys_dir") / f"{poll_id}_key.json")
    overlay = _read(settings.eval.path("overlays_dir") / f"{poll_id}.json")
    if key["poll_id"] != poll_id or overlay["poll_id"] != poll_id:
        raise ValueError(f"key or overlay does not belong to {poll_id}")

    views: dict[str, str] = key["labels"]
    excluded_views: dict[str, str] = overlay.get("excluded_views", {})
    sub_cfg: dict[str, dict] = overlay["sub_issues"]
    rename: dict[str, dict[str, str]] = overlay.get("rename", {})

    excluded = {rid: excluded_views[v] for rid, v in views.items() if v in excluded_views}
    per_sub: dict[str, dict[str, str]] = {sub: {} for sub in sub_cfg}
    for rid, view in sorted(views.items()):
        if rid in excluded:
            continue
        for sub in sub_cfg:
            if overlay.get("views_from_key_sub_issue_labels"):
                stance = key["sub_issue_labels"][view][sub]
            else:
                stance = view
            per_sub[sub][rid] = rename.get(sub, {}).get(stance, stance)

    # A respondent with no position on any sub-issue is excluded, as in the pipeline.
    for rid in list(per_sub[next(iter(sub_cfg))]):
        if all(per_sub[sub][rid] == NOT_ADDRESSED for sub in sub_cfg):
            excluded[rid] = "no_position"
            for sub in sub_cfg:
                del per_sub[sub][rid]

    respondents = sorted(rid for rid in views if rid not in excluded)
    n = len(respondents)
    clear, margin = settings.pipeline.clear_majority_exact, settings.pipeline.plurality_margin_exact

    accepts = {(a["id"], a["sub_issue"]): frozenset(a["accept"]) for a in overlay.get("alternatives", [])}
    for (rid, sub), accept in accepts.items():
        if rid not in views or sub not in sub_cfg:
            raise ValueError(f"{poll_id}: alternative for unknown {rid}/{sub}")
        if unknown := accept - set(sub_cfg[sub]["groups"]) - {NOT_ADDRESSED}:
            raise ValueError(f"{poll_id}: alternative {rid}/{sub} accepts unknown views {sorted(unknown)}")

    subs = []
    for sub, cfg in sub_cfg.items():
        groups: dict[str, str | None] = cfg["groups"]
        labels = per_sub[sub]
        unknown = {s for s in labels.values() if s != NOT_ADDRESSED} - set(groups)
        if unknown:
            raise ValueError(f"{poll_id}/{sub}: views missing from the overlay: {sorted(unknown)}")
        tally = Counter(s for s in labels.values() if s != NOT_ADDRESSED)
        counts = {view: tally.get(view, 0) for view in groups}
        has_sides = any(g in ("for", "against") for g in groups.values())
        sides = _sides(counts, groups)
        ok_stance, ok_group = _acceptable_calls(sub, list(sub_cfg), per_sub, excluded, accepts, groups, clear, margin)
        subs.append(
            TruthSubIssue(
                id=sub,
                labels=labels,
                groups=groups,
                counts=counts,
                not_addressed=sum(1 for s in labels.values() if s == NOT_ADDRESSED),
                expected_stance=majority_kind(counts, n, clear, margin),
                expected_group=majority_kind(sides, n, clear, margin) if has_sides else None,
                acceptable_stance=ok_stance,
                acceptable_group=ok_group,
            )
        )

    alternatives = {
        (a["id"], a["sub_issue"]): Alternative(a["id"], a["sub_issue"], frozenset(a["accept"]), a["reason"])
        for a in overlay.get("alternatives", [])
    }
    return Truth(
        poll_id=poll_id,
        n_received=len(views),
        n_respondents=n,
        excluded=excluded,
        respondent_ids=respondents,
        sub_issues=subs,
        alternatives=alternatives,
        must_mention=list(key.get("must_mention", [])),
        must_not=list(key.get("must_not", [])),
        must_not_terms=list(overlay.get("must_not_terms", [])),
    )
