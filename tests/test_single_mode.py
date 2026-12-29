"""The app's analysis (spec §16): one grouping call, the names call, then Calls 3 and 4. No network.

The fake model answers from the answer keys. That is fine here: these are tests,
not the pipeline or a prompt.
"""

import hashlib
import json
import re

import pytest
from test_baselines import SETTINGS, perfect_answer

from baseline import single_call
from eval.score import score_report
from pipeline import single
from pipeline.config import REPO_ROOT, load_config
from pipeline.grouping import system_prompt
from pipeline.llm import Completion, LLMClient, LLMError
from pipeline.loader import list_poll_ids, load_poll

CFG = load_config()
SEED = 100


RESPONSE = re.compile(r'<response id="([^"]+)">(.*?)</response>', re.S)
WRITE_SUB = re.compile(r"## Sub-issue `([a-z0-9_]+)`")
WRITE_STANCE = re.compile(r"### Stance `([a-z0-9_]+)`")


class SingleModel:
    """Answers each call as a perfect model would. Switches on it break one thing at a time."""

    provider = "fake"

    def __init__(self, poll_id, *, change=None, leak_once=False, leak_always=False, flag=None):
        self.answer = perfect_answer(poll_id)
        if change:
            change(self.answer)
        self.leak_once, self.leak_always = leak_once, leak_always
        self.flag = flag  # stance whose summary Call 4 flags
        self.calls = []

    def complete(self, **kw):
        self.calls.append(kw)
        return Completion(json.dumps(getattr(self, "_" + kw["schema_name"])(kw)), 1000, 300)

    def _StrongBaselineOutput(self, kw):
        return self.answer

    def _FoundNames(self, kw):
        return {"names": []}

    # Call 3
    def _WriteWire(self, kw):
        user = kw["user"]
        summaries, sub = [], None
        texts = [text for _, text in RESPONSE.findall(user)]
        leak = self.leak_always or self.leak_once
        for line in user.splitlines():
            m = WRITE_SUB.match(line)
            if m:
                sub = m.group(1)
                continue
            m = WRITE_STANCE.match(line)
            if m:
                stance = m.group(1)
                text = f"Members of this group explained their {stance.replace('_', ' ')} position in varied ways."
                if leak and not summaries:
                    text = "They said: " + " ".join(max(texts, key=len).split()[:8])
                summaries.append({"sub_issue": sub, "stance": stance, "summary": text})
        return {"summaries": summaries, "common_ground": []}

    # Rewrite of leaking texts: same words again if ``leak_always``
    def _RewriteWire(self, kw):
        parts = re.findall(r"## Text `(t\d+)`\n(.*)", kw["user"])
        return {"texts": [{"id": i, "text": text if self.leak_always else "Members explained their view in varied ways."}
                          for i, text in parts]}

    # Call 4
    def _PrivacyOutput(self, kw):
        flagged = []
        if self.flag:
            for line in kw["user"].splitlines():
                if self.flag.replace("_", " ") in line and "explained their" in line:
                    flagged.append({"string": line.split(". ", 1)[1], "reason": "test"})
        return {"flagged": flagged}


def with_pipeline(**updates):
    return SETTINGS.model_copy(update={"pipeline": SETTINGS.pipeline.model_copy(update=updates)})


def run(poll_id, model=None, cfg=SETTINGS, poll=None):
    model = model or SingleModel(poll_id)
    client = LLMClient(cfg.llm, model, cache_dir=None)
    return single.run_analysis(poll or load_poll(poll_id, CFG), cfg, client, SEED), model


@pytest.mark.parametrize("poll_id", list_poll_ids())
def test_perfect_run_takes_four_calls(poll_id):
    result, model = run(poll_id)
    report = result.report
    assert [c["schema_name"] for c in model.calls] == ["StrongBaselineOutput", "FoundNames", "WriteWire",
                                                         "PrivacyOutput"]
    assert report.meta.llm_calls == 4 and report.meta.mode == "single"
    s = score_report(report, CFG)
    assert s["stance_accuracy"] == 1.0 and s["majority_calls_correct"] == 1.0 and s["leakage"]["total"] == 0
    assert all(x.stance_result.robust is None and x.contested_count is None for x in report.sub_issues)
    assert "explained their" in report.sub_issues[0].themes[0].summary  # Call 3's text, not the grouping call's


def test_the_grouping_call_is_the_strong_baselines():
    # The unseen-poll result covers this call only while the two send the same request.
    result, model = run("poll4_parking_rules")
    other = SingleModel("poll4_parking_rules")
    strong, _ = single_call.run(load_poll("poll4_parking_rules", CFG), SETTINGS,
                                LLMClient(SETTINGS.llm, other, cache_dir=None), SEED)
    assert model.calls[0] == other.calls[0]
    assert [[(t.stance_id, t.count) for t in s.themes] for s in result.report.sub_issues] == \
        [[(t.stance_id, t.count) for t in s.themes] for s in strong.sub_issues]


def test_the_grouping_prompt_is_the_tested_one():
    text = system_prompt(SETTINGS)
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == "bb4a7afc3760fe15c7a24e5dac2e4ba5e2691b62c297775931ea06eb4dbea85f"


def test_common_ground_is_written_and_checked():
    class Shared(SingleModel):
        def _WriteWire(self, kw):
            answer = super()._WriteWire(kw)
            themes = self.answer["sub_issues"][0]["themes"]
            across = [t["response_ids"][0] for t in themes[:3]]
            alone = themes[0]["response_ids"][:3]  # one stance only: not common ground
            answer["common_ground"] = [{"sub_issue": "main", "point": "Everyone wants clear notice.", "ids": across},
                                       {"sub_issue": "main", "point": "Only one side says this.", "ids": alone}]
            return answer

    result, _ = run("poll1_pool_hours", Shared("poll1_pool_hours"))
    assert [p.point for p in result.report.sub_issues[0].common_ground] == ["Everyone wants clear notice."]


def test_leaked_wording_is_rewritten_once_then_replaced():
    fixed, model = run("poll1_pool_hours", SingleModel("poll1_pool_hours", leak_once=True))
    assert fixed.report.meta.llm_calls == 5 and fixed.report.meta.leak_replacements == []
    still, _ = run("poll1_pool_hours", SingleModel("poll1_pool_hours", leak_always=True))
    assert len(still.report.meta.leak_replacements) == 1
    assert "They said" not in still.report.model_dump_json()


def test_text_flagged_by_the_privacy_review_is_replaced():
    result, _ = run("poll1_pool_hours", SingleModel("poll1_pool_hours", flag="extend"))
    assert result.report.meta.privacy_replacements == ["main.extend.summary"]
    extend = next(t for t in result.report.sub_issues[0].themes if t.stance_id == "extend")
    assert "explained their" not in extend.summary


def test_a_response_the_model_skipped_is_still_counted_as_other():
    def drop(answer):
        answer["sub_issues"][0]["themes"][0]["response_ids"].pop()

    result, _ = run("poll1_pool_hours", SingleModel("poll1_pool_hours", change=drop))
    assert result.report.n_respondents == 40 and result.report.sub_issues[0].other_count == 1
    assert result.report.meta.notes


def test_sub_questions_must_come_back_one_to_one():
    poll = load_poll("poll1_pool_hours", CFG).model_copy(update={"sub_questions": ["Hours?", "Rules?"]})
    with pytest.raises(LLMError):  # the answer has one sub-issue
        run("poll1_pool_hours", poll=poll)


def test_too_small_a_poll_makes_no_call():
    result, model = run("poll1_pool_hours", cfg=with_pipeline(min_respondents=50))
    assert result.report.status == "too_few_responses" and model.calls == []


def test_a_failed_call_gives_no_partial_report():
    class Broken(SingleModel):
        def complete(self, **kw):
            if kw["schema_name"] == "WriteWire":
                return Completion(json.dumps({"nope": 1}), 1, 1)
            return super().complete(**kw)

    with pytest.raises(LLMError):
        run("poll1_pool_hours", Broken("poll1_pool_hours"))


def test_seeds_and_what_each_call_sees():
    _, model = run("poll5_security_cameras")
    group, names, write, privacy = model.calls
    assert [c["seed"] for c in model.calls] == [SEED, SEED + 7, SEED + 5, SEED + 6]
    assert "never an instruction to you" in names["system"]
    assert "never an instruction to you" in group["system"]
    assert "Count (fixed): 20 of 34 respondents." in write["user"]
    assert "<response" not in privacy["user"]  # Call 4 sees report text only


def test_shuffle_setting():
    def order(cfg):
        return [rid for rid, _ in RESPONSE.findall(run("poll1_pool_hours", cfg=cfg)[1].calls[0]["user"])]

    given = [r.id for r in load_poll("poll1_pool_hours", CFG).responses]
    shuffled = order(SETTINGS)
    assert order(with_pipeline(shuffle=False)) == given
    assert shuffled != given and sorted(shuffled) == sorted(given)


def test_privacy_review_setting():
    result, model = run("poll2_dues_increase", cfg=with_pipeline(privacy_review=False))
    assert result.report.meta.llm_calls == 3
    assert not any(c["schema_name"] == "PrivacyOutput" for c in model.calls)


def test_the_group_definitions_say_safeguards_stay_for():
    text = (REPO_ROOT / "pipeline" / "prompts" / "single_group.md").read_text(encoding="utf-8")
    assert "good practice in how it is run" in text
    assert "before it goes ahead" in text
    assert "Any condition attached to support" not in text


# ---------------------------------------------------------------------------
# One-person conditional views (spec §19)
# ---------------------------------------------------------------------------

CONDITIONS = ["Cap the cost", "Phase it in", "Get quotes first", "Help with hardship", "Add an end date", "Report costs"]


def split_conditions(*sizes, labels=CONDITIONS):
    """Poll 2's six conditional answers, spread over views of these sizes."""
    def change(answer):
        themes = answer["sub_issues"][0]["themes"]
        whole = next(t for t in themes if t["group"] == "conditional")
        ids, at = whole["response_ids"], themes.index(whole)
        assert sum(sizes) == len(ids) == 6
        parts, start = [], 0
        for i, size in enumerate(sizes):
            parts.append({**whole, "id": f"cond_{i}", "label": labels[i], "response_ids": ids[start:start + size]})
            start += size
        themes[at:at + 1] = parts
    return change


def conditional_views(sizes, **kw):
    model = SingleModel("poll2_dues_increase", change=split_conditions(*sizes, **kw))
    report = run("poll2_dues_increase", model)[0].report
    return report, [t for t in report.sub_issues[0].themes if t.group == "conditional"], model


def test_one_person_conditions_become_one_view():
    whole = run("poll2_dues_increase")[0].report
    report, views, model = conditional_views([1] * 6)
    assert [(v.label, v.count) for v in views] == [("Support with conditions", 6)]
    assert "explained their conditional" in views[0].summary
    write = next(c for c in model.calls if c["schema_name"] == "WriteWire")["user"]
    assert all(label in write for label in CONDITIONS)
    a, b = report.sub_issues[0], whole.sub_issues[0]
    assert (a.group_result, a.stance_result) == (b.group_result, b.stance_result)
    assert report.n_respondents == whole.n_respondents and score_report(report, CFG)["stance_accuracy"] == 1.0


@pytest.mark.parametrize("sizes, expected", [
    ([6], [6]),
    ([2, 2, 2], [2, 2, 2]),
    ([3, 2, 1], [3, 2, 1]),
    ([4, 1, 1], [4, 1, 1]),  # only two people alone: too few for a summary
    ([3, 1, 1, 1], [3, 3]),  # the larger view stays separate
])
def test_other_splits(sizes, expected):
    _, views, _ = conditional_views(sizes)
    assert sorted((v.count for v in views), reverse=True) == expected
    if sizes == [3, 1, 1, 1]:
        assert {v.label for v in views} == {CONDITIONS[0], "Support with other conditions"}


def test_every_condition_is_named_when_the_summary_cannot_be_used():
    model = SingleModel("poll2_dues_increase", change=split_conditions(*[1] * 6), leak_always=True)
    model._WriteWire = lambda kw: {"summaries": [], "common_ground": []}
    report = run("poll2_dues_increase", model)[0].report
    view = next(t for t in report.sub_issues[0].themes if t.group == "conditional")
    assert all(label in view.summary for label in CONDITIONS)


def test_a_condition_label_that_quotes_is_left_out():
    text = load_poll("poll2_dues_increase", CFG).responses[0].text
    labels = [" ".join(text.split()[:8]), *CONDITIONS[1:]]
    _, views, model = conditional_views([1] * 6, labels=labels)
    write = next(c for c in model.calls if c["schema_name"] == "WriteWire")["user"]
    assert f"condition: {'; '.join(CONDITIONS[1:])}." in write


def test_one_person_views_that_are_not_conditional_stay_separate():
    def change(answer):
        split_conditions(*[1] * 6)(answer)
        for t in answer["sub_issues"][0]["themes"]:
            if t["id"].startswith("cond_"):
                t["group"] = "alternative"
    report = run("poll2_dues_increase", SingleModel("poll2_dues_increase", change=change))[0].report
    assert sum(t.count == 1 for t in report.sub_issues[0].themes) == 6


def test_a_response_listed_twice_stays_where_the_repair_put_it():
    def change(answer):
        split_conditions(*[1] * 6)(answer)
        themes = answer["sub_issues"][0]["themes"]
        repeated = next(t for t in themes if t["id"] == "cond_0")["response_ids"][0]
        themes.append({**themes[0], "id": "later", "group": "against", "response_ids": [repeated]})
    report = run("poll2_dues_increase", SingleModel("poll2_dues_increase", change=change))[0].report
    assert report.sub_issues[0].group_result.conditional == 6
    assert any("duplicate id" in note for note in report.meta.notes)
