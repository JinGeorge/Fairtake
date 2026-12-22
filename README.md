# Fairtake

Anonymous feedback consolidator for groups such as HOAs/strata committees, clubs and workplaces.

Members submit free-text views on an issue through single-use links. Only the AI ever sees individual responses; the admin sees only a response count. When the poll closes, an AI pipeline produces a fair report: every view held, with exact "X of Y respondents" counts, a correct majority / no-majority call, and common ground.

## The idea

LLM summaries tend to under-represent minority views and misstate close splits. In Fairtake the LLM only **reads and labels**: it proposes a codebook of stances, then sorts every response into one of them. **Code does the rest**: it counts, applies fixed majority rules, orders the views, and blocks quoted text from reaching the report. A final AI review looks for identifying details.

The first version read every response in two independent passes and flagged results the passes disagreed on. On 12 unseen polls that extra work was not shown to be needed, so by a rule fixed in advance the app switched to one reading. A second check on polls by another writer agreed, and the two-pass pipeline was removed. Reports it made still display.

An evaluation harness compares the versions with the same counting code. The full spec is in [Fairtake_pipelinev2.md](Fairtake_pipelinev2.md) (v2.5). The earlier [FAIRTAKE_PIPELINE.md](FAIRTAKE_PIPELINE.md) (v2.1) is kept for history only.

## Components

1. Admin dashboard: create poll, invite links, response count only
2. Anonymous, mobile-friendly response form (single-use link)
3. Shareable report page
4. Invite/anonymity service: single-use tokens, never linked to responses
5. Encrypted response storage (Postgres)
6. AI pipeline: scrub contact details, group the responses by view, count and apply majority rules, write per-view summaries and common ground, run leakage and privacy checks, assemble report
7. Evaluation harness

## Evaluation set

`evalset/polls/` holds five synthetic polls of 40 responses each with known opinion splits. Answer keys in `evalset/answer_keys/` are used only by the scorer and are never given to the pipeline.

Metrics include per-response stance accuracy (macro-F1), share error, minority recall, majority-call correctness, confident-wrong calls (wrong and not flagged as fragile), privacy leakage and `must_not` compliance (poll 5), plus stability across runs and cost.

## Status

The evaluation set, the AI pipeline (Milestone 1) and the web app MVP are built. Results so far come from the 5 polls the prompts were tuned on, not a held-out test set. Current progress, results and known gaps are in [STATUS.md](STATUS.md).

## Setup

```powershell
python -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
```

Put API keys in `.env` (gitignored).
