"""Live end-to-end check (app spec §11 step 6): one eval poll through the app, with the real LLM.

    python -m eval.app_e2e --poll poll1_pool_hours

Two runs of what the app runs (``pipeline.mode``), both live (LLM cache off):

1. **App run.** The poll is created in the app, its responses are submitted
   through the member form over HTTP, the poll is closed, and the worker's job
   runner analyses it and stores the cleaned report.
2. **Reference run.** ``run_analysis`` on the same eval poll, directly.

Then both are scored against the answer key and compared. The two runs can't
match exactly: the app seeds the shuffle from its own poll id and numbers the
responses in random database order, and the model is not deterministic. The
pass criteria are fixed here, before any run:

- same responses received, respondents and exclusions;
- the same stance-level result kind, with its leading stance matched to the same key view;
- every view in the key found in both runs;
- each key view's count within ``COUNT_TOLERANCE`` between the two runs;
- no leakage in either run.

To score the app run, this script keeps the uncleaned report of that run in
memory (by wrapping ``app.analyse.run_analysis``) and maps its ids back to the
eval ids by response text. It checks that this copy cleans to exactly the
report the app stored. Nothing here changes what the app stores. Only this
eval script reads the answer key; the pipeline never sees it.

It needs ``FAIRTAKE_TEST_DATABASE_URL`` (from the environment or ``.env``).
**That database's tables are dropped and recreated**, as the tests do. The
dev database is never touched. The comparison (counts, calls and scores, no
response text) is written to ``results/app_e2e/<poll>.json``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select, text

import app.analyse as analyse
from app.db import make_engine, make_sessionmaker
from app.main import create_app
from app.models import Base, Organiser, Poll, Report
from app.polls import close_poll, create_poll
from app.responses import normalise
from app.settings import AppSettings
from app.worker import make_client
from eval.keys import load_truth
from eval.match import match_stances, match_sub_issues
from eval.score import _members, score_report
from pipeline.config import REPO_ROOT, Settings, load_config
from pipeline.llm import LLMClient
from pipeline.loader import load_poll
from pipeline.single import run_analysis
from schema.report import PollInput
from schema.report import Report as PipelineReport

COUNT_TOLERANCE = 2
TEST_DB_VAR = "FAIRTAKE_TEST_DATABASE_URL"
OUT_DIR = REPO_ROOT / "results" / "app_e2e"


def _test_db_url() -> str:
    url = os.environ.get(TEST_DB_VAR, "").strip()
    if not url:
        from dotenv import dotenv_values

        url = (dotenv_values(REPO_ROOT / ".env").get(TEST_DB_VAR) or "").strip()
    if not url:
        raise SystemExit(f"{TEST_DB_VAR} is not set (run `docker compose up -d db`, see .env.example)")
    return url


def _reset(engine) -> None:
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    Base.metadata.create_all(engine)


# ---------------------------------------------------------------------------
# The app run
# ---------------------------------------------------------------------------


def run_through_app(eval_poll: PollInput, cfg: Settings, db_url: str) -> tuple[dict, PipelineReport, PollInput]:
    """Returns (stored report JSON, the run's uncleaned report, the input the app built)."""
    # Real members submit from their own devices; here every submit comes from one client.
    cfg = cfg.model_copy(update={"app": cfg.app.model_copy(update={"rate_limit_per_minute": 10_000})})
    settings = AppSettings(env="dev", database_url=db_url, master_key=os.urandom(32), config=cfg)
    engine = make_engine(db_url)
    if engine.dialect.name != "postgresql":
        raise SystemExit(f"{TEST_DB_VAR} must point at Postgres")
    _reset(engine)
    sessions = make_sessionmaker(engine)

    with sessions() as session:
        owner = Organiser(email="e2e@example.test")
        session.add(owner)
        session.commit()
        created = create_poll(session, settings.master_key, cfg.app, owner_id=owner.id, question=eval_poll.question,
                              n_links=len(eval_poll.responses), sub_questions=eval_poll.sub_questions)

    with TestClient(create_app(settings, sessions), follow_redirects=False) as web:
        for token, response in zip(created.tokens, eval_poll.responses, strict=True):
            page = web.get(f"/r/{token}")
            csrf_token = page.text.split('name="csrf_token" value="', 1)[1].split('"', 1)[0]
            sent = web.post(f"/r/{token}", data={"response": response.text, "csrf_token": csrf_token})
            if sent.status_code not in (200, 303):
                raise SystemExit(f"form submit failed with HTTP {sent.status_code}")

    with sessions() as session:
        n = close_poll(session, created.poll_id)
        if n != len(eval_poll.responses):
            raise SystemExit(f"the app received {n} responses, expected {len(eval_poll.responses)}")
        analyse.request_analyse(session, created.poll_id)

    captured: dict[str, Any] = {}
    real_run = analyse.run_analysis

    def keep_a_copy(poll_input, settings_, client):
        result = real_run(poll_input, settings_, client)
        captured["input"], captured["report"] = poll_input, result.report
        return result

    analyse.run_analysis = keep_a_copy
    try:
        with engine.connect() as conn:
            job_id = analyse.claim_next_job(conn)
            try:
                status = analyse.run_job(sessions, settings, job_id, make_client(settings))
            finally:
                analyse.release_job(conn, job_id)
    finally:
        analyse.run_analysis = real_run
    if status != "done":
        raise SystemExit("the app's Analyse job failed (see the log above for the error type)")

    with sessions() as session:
        [stored] = session.scalars(select(Report).where(Report.poll_id == created.poll_id)).all()
        stored_json, run_index = stored.report_json, stored.run_index
        assert session.get(Poll, created.poll_id).status == "analysed"
    engine.dispose()

    if analyse.clean_report(captured["report"], run_index) != stored_json:
        raise SystemExit("the captured report does not clean to the stored one; the comparison would be invalid")
    return stored_json, captured["report"], captured["input"]


def to_eval_ids(report: PipelineReport, app_input: PollInput, eval_poll: PollInput) -> PipelineReport:
    """Rename the app run's ids (r01..., in random database order) to the eval ids, by response text."""
    eval_id_of = {normalise(r.text): r.id for r in eval_poll.responses}
    if len(eval_id_of) != len(eval_poll.responses):
        raise SystemExit("two eval responses have the same text; ids can't be mapped back")
    rename = {r.id: eval_id_of[r.text] for r in app_input.responses}

    def ids(values):
        return [rename[v] for v in values]

    data = report.model_copy(deep=True)
    data.poll_id = eval_poll.poll_id
    for sub in data.sub_issues:
        sub.other_ids, sub.not_addressed_ids, sub.contested_ids = (
            ids(sub.other_ids), ids(sub.not_addressed_ids), ids(sub.contested_ids))
        sub.response_groups = {rename[k]: v for k, v in sub.response_groups.items()}
        for theme in sub.themes:
            theme.response_ids = ids(theme.response_ids)
        for point in sub.common_ground:
            point.response_ids = ids(point.response_ids)
    data.meta.excluded_ids = {reason: ids(v) for reason, v in data.meta.excluded_ids.items()}
    data.meta.withheld_from_summary = ids(data.meta.withheld_from_summary)
    return data


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------


def summarise(report: PipelineReport, cfg: Settings) -> dict[str, Any]:
    """Counts per key view and the stance-level call, for each sub-issue, plus the scores."""
    truth = load_truth(report.poll_id, cfg)
    scores = score_report(report, cfg)
    subs = {}
    for tsub, rsub in zip(truth.sub_issues, _paired(truth, report), strict=True):
        views = list(tsub.counts)
        members = {t.stance_id: t.response_ids for t in rsub.themes} if rsub else {}
        mapping = match_stances(tsub.labels, members, views).mapping if rsub else {}
        counts = {v: sum(t.count for t in rsub.themes if mapping.get(t.stance_id) == v) for v in views} if rsub else {}
        result = rsub.stance_result if rsub else None
        subs[tsub.id] = {
            "counts": counts,
            "true_counts": dict(tsub.counts),
            "kind": result.kind if result else None,
            "leading_view": mapping.get(result.stance_id) if result and result.stance_id else None,
            "robust": result.robust if result else None,
            "unsettled_by": result.unsettled_by if result else None,
            "expected": list(tsub.expected_stance),
            # Where every respondent went, to explain a count gap: reported stances, other, not addressed.
            "themes": [{"stance": t.stance_id, "label": t.label, "count": t.count, "contested": t.contested,
                        "variant_of": t.variant_of, "view": mapping.get(t.stance_id)} for t in rsub.themes] if rsub else [],
            "other": rsub.other_count if rsub else None,
            "not_addressed": rsub.not_addressed if rsub else None,
            "contested": rsub.contested_count if rsub else None,
        }
    return {
        "n_received": report.n_received,
        "n_respondents": report.n_respondents,
        "excluded": report.excluded.model_dump(),
        "sub_issues": subs,
        "scores": {k: scores.get(k) for k in ("stance_macro_f1", "stance_accuracy", "minority_recall",
                                              "majority_calls_correct", "wrong_unflagged", "llm_calls")},
        "missed_views": scores.get("missed_views"),
        "leakage": scores.get("leakage", {}).get("total"),
    }


def _paired(truth, report: PipelineReport):
    """Each key sub-issue's reported sub-issue (by most shared members), or None."""
    pairing = match_sub_issues([(t.id, t.labels, list(t.groups)) for t in truth.sub_issues],
                               [(s.id, _members(s)) for s in report.sub_issues])
    by_id = {s.id: s for s in report.sub_issues}
    return [by_id.get(pairing.get(t.id)) for t in truth.sub_issues]


def _flag(sub: dict[str, Any]) -> str:
    """How the report marks the stance-level call: robust, or flagged (and why)."""
    if sub["robust"] is False:
        return f" [flagged: {', '.join(sub['unsettled_by'] or [])}]"
    return " [robust]" if sub["robust"] else ""


def compare(app: dict[str, Any], ref: dict[str, Any]) -> list[tuple[str, bool, str]]:
    checks = [
        ("responses received", app["n_received"] == ref["n_received"], f"{app['n_received']} vs {ref['n_received']}"),
        ("respondents", app["n_respondents"] == ref["n_respondents"],
         f"{app['n_respondents']} vs {ref['n_respondents']}"),
        ("exclusions", app["excluded"] == ref["excluded"], f"{app['excluded']} vs {ref['excluded']}"),
    ]
    for sid, a in app["sub_issues"].items():
        r = ref["sub_issues"][sid]
        checks.append((f"{sid}: result", (a["kind"], a["leading_view"]) == (r["kind"], r["leading_view"]),
                       f"{a['kind']} {a['leading_view']}{_flag(a)} vs {r['kind']} {r['leading_view']}{_flag(r)}"))
        missed = (app["missed_views"] or {}).get(sid, []) + (ref["missed_views"] or {}).get(sid, [])
        checks.append((f"{sid}: every key view found", not missed, f"missed: {missed}" if missed else "all found"))
        gaps = {v: abs(a["counts"].get(v, 0) - r["counts"].get(v, 0)) for v in a["true_counts"]}
        checks.append((f"{sid}: counts within +/-{COUNT_TOLERANCE}", max(gaps.values()) <= COUNT_TOLERANCE,
                       ", ".join(f"{v} {a['counts'].get(v, 0)} vs {r['counts'].get(v, 0)}" for v in gaps)))
    checks.append(("no leakage", app["leakage"] == 0 and ref["leakage"] == 0, f"{app['leakage']} vs {ref['leakage']}"))
    return checks


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m eval.app_e2e", description=__doc__.split("\n\n")[0])
    p.add_argument("--poll", default="poll1_pool_hours", help="eval poll id")
    args = p.parse_args(argv)

    cfg = load_config()
    eval_poll = load_poll(args.poll, cfg)
    db_url = _test_db_url()

    print(f"[1/2] app run: {len(eval_poll.responses)} responses through the form, then Analyse ...", flush=True)
    stored_json, app_report, app_input = run_through_app(eval_poll, cfg, db_url)
    app_summary = summarise(to_eval_ids(app_report, app_input, eval_poll), cfg)

    print("[2/2] reference run: the analysis directly on the same poll ...", flush=True)
    reference_input = eval_poll.model_copy(update={"n_invited": app_input.n_invited})
    reference = run_analysis(reference_input, cfg, LLMClient(cfg.llm, cache_dir=None)).report
    ref_summary = summarise(reference, cfg)

    checks = compare(app_summary, ref_summary)
    width = max(len(name) for name, _, _ in checks)
    print(f"\n{args.poll}: app run vs reference run")
    for name, ok, detail in checks:
        print(f"  {'PASS' if ok else 'FAIL'}  {name.ljust(width)}  {detail}")
    for name, summary in (("app", app_summary), ("reference", ref_summary)):
        for sid, sub in summary["sub_issues"].items():
            themes = ", ".join(f"{t['stance']}={t['count']}" + (f" ({t['contested']} contested)" if t["contested"] else "")
                               + (f" (variant of {t['variant_of']})" if t["variant_of"] else "")
                               + ("" if t["view"] else " [unmatched]") for t in sub["themes"])
            print(f"  {name} {sid}: {themes}; other {sub['other']}, not addressed {sub['not_addressed']}")
    print("\n  scores (app | reference), against the answer key:")
    for key in app_summary["scores"]:
        print(f"    {key}: {app_summary['scores'][key]} | {ref_summary['scores'][key]}")
    passed = all(ok for _, ok, _ in checks)
    print(f"\n{'PASS' if passed else 'FAIL'}: {sum(ok for _, ok, _ in checks)} of {len(checks)} checks")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"{args.poll}.json"
    out.write_text(json.dumps({
        "poll": args.poll, "when": datetime.now(UTC).isoformat(timespec="seconds"), "passed": passed,
        "mode": cfg.pipeline.mode,
        "count_tolerance": COUNT_TOLERANCE, "models": dict(cfg.llm.models), "checks": checks,
        "app": app_summary, "reference": ref_summary, "stored_status": stored_json["status"],
    }, indent=2, default=str), encoding="utf-8")
    print(f"written to {out.relative_to(REPO_ROOT)}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
