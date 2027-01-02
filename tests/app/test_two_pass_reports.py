"""Reports stored by the two-pass pipeline, which has been removed, still load and read as they did.

Each fixture holds a report as the app stored it, and what the pages showed for it
when the pipeline was removed. Four are dev-poll runs from 2026-12-22; ``marked_full``
came from a fake model. All of them are about synthetic polls.
"""

import json

import pytest

from app.report_view import details_view, load_report, simple_view
from pipeline.config import REPO_ROOT, load_config
from pipeline.render import render_text

FIXTURES = sorted((REPO_ROOT / "tests" / "fixtures" / "two_pass_reports").glob("*.json"))
PIPE = load_config().pipeline


def test_the_fixtures_are_there():
    assert len(FIXTURES) == 5


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_an_old_report_reads_as_it_did(path):
    saved = json.loads(path.read_text(encoding="utf-8"))
    report = load_report(saved["stored"])
    assert report.sub_issues[0].contested_count is not None  # a real two-pass report
    simple = simple_view(report, "q").model_dump(mode="json")
    for sub in simple["sub_issues"]:
        for bar in sub["bars"]:
            del bar["count"], bar["tower"]  # added later, for drawing only: no wording
    assert simple == saved["simple"]
    assert details_view(report, "q", PIPE, None).model_dump(mode="json") == saved["details"]
    assert render_text(report) == saved["text"]
    assert "twice" in saved["details"]["how_made"]
