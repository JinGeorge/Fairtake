"""Close variants of a stance (spec §4.2, §4.7, v2.4).

Call 1 may split one answer into a main stance and close variants. Both passes
share that codebook, so they agree and label uncertainty cannot flag it. Call 1
links each variant to its main stance (``variant_of``); code checks the links
and recounts with variants folded in, flagging a result that depends on the split.
"""

import pytest
from pydantic import ValidationError

from pipeline.config import load_config
from pipeline.count import count_poll
from pipeline.wording import unsettled_reason, unsettled_sentence
from schema.report import DesignOutput, DesignWire, FinalLabel, Stance, SubIssue, resolve_variants

P = load_config().pipeline


def st(sid, group=None, variant_of=None):
    return Stance(id=sid, label=sid, group=group, definition=sid, variant_of=variant_of)


def book(*stances):
    return list(stances) + [st("other"), st("not_addressed")]


def labels_for(counts, contested=None):
    """{"extend": 23, ...} -> labels; ``contested`` = {stance: alt} for one member of that stance."""
    out, i = {}, 0
    for stance, n in counts.items():
        for _ in range(n):
            i += 1
            out[f"r{i:02d}"] = {"main": FinalLabel(stance=stance, status="agreed")}
    for stance, alt in (contested or {}).items():
        rid = next(r for r, lab in out.items() if lab["main"].stance == stance)
        out[rid] = {"main": FinalLabel(stance=stance, status="contested", alt=alt)}
    return out


def count(counts, codebook, contested=None, double_coded=True):
    labels = labels_for(counts, contested)
    return count_poll(n_received=len(labels), no_content_ids=[], kept_ids=list(labels), codebook=codebook,
                      labels=labels, settings=P, double_coded=double_coded).sub_issues[0]


# The app check's reference run of poll 1: extend 28 split as 23 + 3 + 1 + 1.
SPLIT = {"extend": 23, "keep": 8, "shorten": 4, "extend_with_safeguards": 3, "seasonal_hours": 1,
         "trial_extension": 1}


def split_book(linked=True):
    link = "extend" if linked else None
    return {"main": book(st("extend"), st("keep"), st("shorten"), st("extend_with_safeguards", variant_of=link),
                         st("seasonal_hours", variant_of=link), st("trial_extension", variant_of=link))}


# ---------------------------------------------------------------------------
# Count
# ---------------------------------------------------------------------------


def test_split_majority_is_flagged_when_variants_are_linked():
    r = count(SPLIT, split_book()).stance_result
    assert (r.kind, r.stance_id) == ("narrow_majority", "extend")  # counts stay as Call 1 made them
    assert r.robust is False and r.alt_kinds == ["majority"] and r.unsettled_by == ["variants"]


def test_split_majority_without_links_is_not_caught():
    r = count(SPLIT, split_book(linked=False)).stance_result
    assert r.kind == "narrow_majority" and r.robust is True and r.unsettled_by is None


def test_clean_codebook_stays_robust():
    r = count({"extend": 28, "keep": 8, "shorten": 4},
              {"main": book(st("extend"), st("keep"), st("shorten"))}).stance_result
    assert (r.kind, r.robust, r.alt_kinds, r.unsettled_by) == ("majority", True, [], None)


def test_variant_that_changes_nothing_stays_robust():
    # 32 + 3 of 40 is a clear majority either way.
    codebook = {"main": book(st("allow"), st("restrict"), st("allow_leashed", variant_of="allow"))}
    r = count({"allow": 32, "allow_leashed": 3, "restrict": 5}, codebook).stance_result
    assert r.kind == "majority" and r.robust is True


def test_variants_of_a_minority_can_change_the_leader():
    # a 14 leads b 10 by exactly the margin (plurality); folded, b has 19 and leads instead.
    codebook = {"main": book(st("a"), st("b"), st("b2", variant_of="b"), st("c"))}
    r = count({"a": 14, "b": 10, "b2": 9, "c": 7}, codebook).stance_result
    assert (r.kind, r.stance_id) == ("plurality", "a")
    assert r.robust is False and r.alt_kinds == [] and r.unsettled_by == ["variants"]  # same kind, other leader


def test_variant_that_leads_matches_its_root():
    # The variant is the largest stance; folding it into its root names the root as leader.
    # The same answer leads either way, and 14 + 4 of 40 is still a plurality: settled.
    codebook = {"main": book(st("extend"), st("extend_evening", variant_of="extend"), st("keep"), st("shorten"))}
    r = count({"extend_evening": 14, "extend": 4, "keep": 8, "shorten": 4, "other": 10}, codebook).stance_result
    assert (r.kind, r.stance_id) == ("plurality", "extend_evening")
    assert r.robust is True and r.unsettled_by is None


def test_variant_that_leads_is_still_flagged_when_the_kind_changes():
    codebook = {"main": book(st("extend"), st("extend_evening", variant_of="extend"), st("keep"), st("shorten"))}
    r = count({"extend_evening": 21, "extend": 4, "keep": 10, "shorten": 5}, codebook).stance_result
    assert (r.kind, r.stance_id) == ("narrow_majority", "extend_evening")  # 21/40; folded 25/40 is a clear majority
    assert r.robust is False and r.alt_kinds == ["majority"] and r.unsettled_by == ["variants"]


def test_labels_and_variants_both_reported():
    # 23/40 with one contested label towards a variant-free stance and the split.
    r = count(SPLIT, split_book(), contested={"keep": "extend"}).stance_result
    assert r.robust is False and r.alt_kinds == ["majority"]
    assert r.unsettled_by == ["labels", "variants"]


def test_contested_only_keeps_the_labels_reason():
    codebook = {"main": book(st("support"), st("oppose"), st("entrances"))}
    r = count({"support": 20, "oppose": 10, "entrances": 4}, codebook, contested={"oppose": "support"}).stance_result
    assert r.robust is False and r.unsettled_by == ["labels"]


def test_single_pass_has_no_variant_check():
    r = count(SPLIT, split_book(), double_coded=False).stance_result
    assert r.robust is None and r.unsettled_by is None


def test_group_level_ignores_variant_links():
    codebook = {"main": book(st("support", "for"), st("support_logged", "for", "support"), st("oppose", "against"))}
    sub = count({"support": 20, "support_logged": 5, "oppose": 15}, codebook)
    assert sub.group_result.robust is True and sub.group_result.for_ == 25


# ---------------------------------------------------------------------------
# Link checks (Call 1 output)
# ---------------------------------------------------------------------------


def test_links_are_followed_to_the_root():
    out, dropped = resolve_variants([st("a"), st("b", variant_of="a"), st("c", variant_of="b")], "choice")
    assert [s.variant_of for s in out] == [None, "a", "a"] and dropped == []


@pytest.mark.parametrize("stances, bad", [
    ([st("a"), st("b", variant_of="zzz")], "b"),  # unknown stance
    ([st("a"), st("b", variant_of="b")], "b"),  # itself
    ([st("a"), st("b", variant_of="other")], "b"),  # reserved stances are not in the real list
])
def test_bad_links_are_dropped(stances, bad):
    out, dropped = resolve_variants(stances, "choice")
    assert dropped == [bad] and all(s.variant_of is None for s in out)


def test_loops_are_dropped():
    out, dropped = resolve_variants([st("a", variant_of="b"), st("b", variant_of="a"), st("c")], "choice")
    assert sorted(dropped) == ["a", "b"] and all(s.variant_of is None for s in out)


def test_stance_question_needs_the_same_group():
    stances = [st("support", "for"), st("cond", "conditional", "support"), st("logged", "for", "support")]
    out, dropped = resolve_variants(stances, "stance")
    assert dropped == ["cond"] and [s.variant_of for s in out] == [None, None, "support"]


def test_choice_question_links_ignore_groups():
    # Call 1 may give choice stances groups; code nulls them afterwards, so they must not block a link.
    out, dropped = resolve_variants([st("a", "for"), st("b", "against", "a")], "choice")
    assert dropped == [] and out[1].variant_of == "a"


def _wire(stances, question_type="choice"):
    return {"proposed_exclusions": [], "redact_spans": [],
            "sub_issues": [{"id": "main", "description": "Hours", "question_type": question_type}],
            "codebook": [{"sub_issue": "main", "stances": stances}]}


def test_design_wire_resolves_links_and_records_drops():
    wire = DesignWire.model_validate(_wire([
        {"id": "extend", "label": "Extend", "group": None, "definition": "d", "variant_of": None},
        {"id": "extend_trial", "label": "Trial", "group": None, "definition": "d", "variant_of": "extend"},
        {"id": "keep", "label": "Keep", "group": None, "definition": "d", "variant_of": "nope"},
    ]))
    out = wire.to_internal()
    by_id = {s.id: s for s in out.codebook["main"]}
    assert by_id["extend_trial"].variant_of == "extend" and by_id["keep"].variant_of is None
    assert out.notes == ["main.keep.variant_of:dropped"]


def test_design_wire_without_variant_of_still_parses():
    wire = DesignWire.model_validate(_wire([{"id": "extend", "label": "Extend", "group": None, "definition": "d"}]))
    assert wire.to_internal().codebook["main"][0].variant_of is None


def test_codebook_rejects_a_link_to_a_variant():
    with pytest.raises(ValidationError, match="root stance"):
        DesignOutput(sub_issues=[SubIssue(id="main", description="d")],
                     codebook={"main": book(st("a"), st("b", variant_of="a"), st("c", variant_of="b"))})


# ---------------------------------------------------------------------------
# Wording
# ---------------------------------------------------------------------------


def test_wording_names_the_reason():
    assert unsettled_sentence("Extend", 0, "narrow_majority", ["majority"], ["variants"]) == (
        '"Extend" is the largest view, but some smaller views are close variants of it, and the result lies '
        "between a narrow majority, not a clear one and a clear majority.")
    both = unsettled_sentence("Extend", 1, "narrow_majority", ["majority"], ["labels", "variants"])
    assert "1 response was hard to classify and some smaller views are close variants of it" in both
    assert unsettled_reason(None) == "some responses were hard to classify"
    assert unsettled_reason(["variants"]) == "some smaller views are close variants of the largest"
    assert "hard to classify" in unsettled_sentence("Extend", 2, "plurality", [])  # old callers unchanged


def test_render_text_result_line_uses_the_reason():
    from types import SimpleNamespace as NS
    from pipeline import render
    sub = NS(stance_result=NS(kind="narrow_majority", robust=False, unsettled_by=["variants"]))
    assert render._result_line(sub).endswith("(not settled: some smaller views are close variants of the largest)")
