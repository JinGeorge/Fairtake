"""Names are found by an LLM call and removed by code before the writing call (spec §16). No network."""

import json

import pytest
from test_single_mode import CFG, SingleModel, run

from app.analyse import clean_report
from pipeline.find_names import Names
from pipeline.llm import Completion, LLMError
from pipeline.loader import load_poll

POLL5 = "poll5_security_cameras"


class Finder(SingleModel):
    """Lists the given names; optionally puts text of its own in the grouping answer or the summaries."""

    def __init__(self, poll_id, names, *, change=None, summary=None):
        super().__init__(poll_id, change=change)
        self.names, self.summary = names, summary

    def _FoundNames(self, kw):
        return {"names": self.names}

    def _WriteWire(self, kw):
        answer = super()._WriteWire(kw)
        if self.summary:
            answer["summaries"][0]["summary"] = self.summary
        return answer


def call(model, schema):
    return [c for c in model.calls if c["schema_name"] == schema]


def found(names, *texts, question="Should we have cameras?"):
    return Names(names, texts, question)


def test_poll5_names_never_reach_the_writing_call():
    poll = load_poll(POLL5, CFG)
    assert any("Daniel Kovac" in r.text for r in poll.responses)  # there is something to remove

    def name_the_view(answer):
        theme = answer["sub_issues"][0]["themes"][0]
        theme.update(id="back_kovac", label="Agree with Daniel", definition="Shares Kovac's view")

    result, model = run(POLL5, Finder(POLL5, ["Daniel Kovac"], change=name_the_view))
    [write] = call(model, "WriteWire")
    assert "[removed]" in write["user"]
    for term in ("daniel", "kovac"):
        assert term not in write["user"].lower()
        assert term not in json.dumps(clean_report(result.report, 1)).lower()
    assert result.report.meta.redactions == {"names": 1}
    assert [t.count for t in result.report.sub_issues[0].themes] == [20, 10, 4]  # counts are untouched


@pytest.mark.parametrize("still_there", [False, True])
def test_a_name_in_a_summary_is_rewritten_then_replaced(still_there):
    finder = Finder(POLL5, ["Daniel Kovac"], summary="Several people agree with Daniel.")
    finder.leak_always = still_there  # the rewrite then returns the text it was given
    result, model = run(POLL5, finder)
    [_], [second] = call(model, "WriteWire"), call(model, "RewriteWire")
    assert "agree with [removed]" in second["user"] and "Daniel" not in second["user"]
    report = result.report.model_dump_json()
    assert "Daniel" not in report and "[removed]" not in report
    assert bool(result.report.meta.leak_replacements) is still_there


def test_a_poll_with_no_names_sends_the_same_writing_request():
    _, model = run("poll1_pool_hours", Finder("poll1_pool_hours", ["Zebedee"]))  # not in any response
    _, plain = run("poll1_pool_hours", Finder("poll1_pool_hours", []))
    assert call(model, "WriteWire") == call(plain, "WriteWire")
    assert "[removed]" not in call(model, "WriteWire")[0]["user"]


def test_a_failed_names_call_stops_the_analysis():
    class Broken(SingleModel):
        def complete(self, **kw):
            if kw["schema_name"] == "FoundNames":
                self.calls.append(kw)
                return Completion("not json", 1, 1)
            return super().complete(**kw)

    model = Broken(POLL5)
    with pytest.raises(LLMError):
        run(POLL5, model)
    assert not call(model, "WriteWire")


def test_someone_called_will_does_not_take_the_word_with_them():
    names = found(["Will"], "Will from upstairs is right, it will help.")
    assert names.clean("Will from upstairs is right, it will help.") == "[removed] from upstairs is right, it will help."
    assert not names.found_in("Members think it will help.")
    assert names.found_in("Members agree with Will.")


def test_full_names_parts_and_possessives():
    names = found(["Anna Brandt"], "Anna Brandt said so")
    for text in ("Anna Brandt's plan", "ANNA  BRANDT", "Anna’s plan", "Mrs Brandt"):
        assert "[removed]" in names.clean(text) and names.found_in(text)
    assert names.clean("Annabel and Brandts") == "Annabel and Brandts"
    assert names.remove("Anna and Brandt") == ("[removed] and [removed]", 2)


def test_titles_and_small_words_are_not_names_on_their_own():
    names = found(["Mrs van der Berg"], "Ask Mrs van der Berg")
    assert names.words == {"Berg"}
    assert not names.found_in("The van is parked there.")


def test_lower_case_names_are_removed_and_blocked_as_a_report_would_write_them():
    names = found(["Dave"], "dave leaves it open")  # the model tidied the spelling
    assert names.clean("dave leaves it open") == "[removed] leaves it open"
    assert names.found_in("People blame Dave.")


def test_curly_apostrophes_match_straight_ones():
    assert found(["O'Rourke"], "Ask O’Rourke").clean("Ask O’Rourke") == "Ask [removed]"


@pytest.mark.parametrize("listed", ["Zebedee", "", "  ", "[UNIT]", "...", "Mr"])
def test_things_that_are_not_names_in_the_responses_are_ignored(listed):
    assert not found([listed], "Mr nobody in [UNIT] ... said it")


def test_names_in_the_question_are_kept():
    names = found(["Derek Hall", "Ivor"], "Derek Hall should stay, says Ivor", question="Should Derek Hall stay as coach?")
    assert names.words == {"Ivor"} and not names.full
    assert names.clean("Keep Derek") == "Keep Derek" and not names.found_in("Most want Derek to stay.")
