# Fairtake status

Last updated: 2026-12-09. Update this file at the end of every build step, in the same commit.

## Done

- **Evaluation set** (`evalset/`): 5 synthetic polls, 40 responses each, with hidden answer keys.
- **AI pipeline, Milestone 1 (MVP):** two-pass stance coding, code-only counting and majority calls, robustness check (including mismatched-group responses), privacy review, report JSON. Scorer, overlays and baselines in `eval/` and `baseline/`. CI runs the tests on every PR.
- **Web app** (`Fairtake_app.md` §11):
  1. Data model, envelope encryption, tokens (PR #8)
  2. Poll creation and the member response form (PR #9)
  3. Analyse job, worker and cleaned report storage (PR #10)

## In progress

- **App step 4, report pages** (simple and details views): branch `app/report-pages`, not yet committed.

## Next

- App step 5: organiser sign-in and pages (magic link, My polls, close, Analyse, share link, shred).
- App step 6: end-to-end check of one eval poll through the app.

## Dev results (pipeline vs strong baseline)

Model `gpt-6-luna`, `reasoning_effort: low`, 3 runs per poll. **Dev-set results:** the prompts were tuned on these same 5 polls.

| Metric | Pipeline | Strong baseline |
|---|---|---|
| Macro-F1 | ~0.94 (poll 4: 0.905) | ~0.93 (poll 4: 0.77) |
| Minority recall | 1.00 | 1.00 |
| Majority calls correct | 29 of 30 (before the last prompt change) | 25 of 30 |
| Wrong and unflagged | 0 after the mismatch-robustness fix (re-scored from cache) | 8, never flagged |
| Leakage | 0 | 0 |
| LLM calls per poll | 5–7 | 1 |

Caveat: polls 1–3 and 5 were last run live before the latest prompt change. A clean run of all 5 polls on the current prompts is still owed.

## Known gaps (deferred)

- No clean, single-config final run of all 5 polls; no naive baseline in the latest eval.
- No locked test set (pipeline Milestone 2), so results are dev-set only.
- Summary quality (faithfulness, fairness, `must_mention`) is not scored; the LLM judge is not built.
- `prices` in `config.yaml` is empty, so there are no cost figures.
- Shared misreadings (both passes agree on a wrong label) cannot be flagged.

Detailed notes are kept locally in `deferrals.md` (not tracked).
