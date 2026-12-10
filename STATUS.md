# Fairtake status

Last updated: 2026-12-10. Update this file at the end of every build step, in the same commit.

## Done

- **Evaluation set** (`evalset/`): 5 synthetic polls, 40 responses each, with hidden answer keys.
- **AI pipeline, Milestone 1 (MVP):** two-pass stance coding, code-only counting and majority calls, robustness check (including mismatched-group responses), privacy review, report JSON. Scorer, overlays and baselines in `eval/` and `baseline/`. CI runs the tests on every PR.
- **Web app** (`Fairtake_app.md` §11):
  1. Data model, envelope encryption, tokens (PR #8)
  2. Poll creation and the member response form (PR #9)
  3. Analyse job, worker and cleaned report storage (PR #10)
  4. Report pages: simple and details views, report links (PR #11)
  5. Organiser sign-in and pages: magic-link sign-in (console or SMTP email), sessions, My polls, create poll (links on the page or as CSV), poll page with count only, close, Analyse / re-run, progress, the organiser's own report view, report links (make, stop all), early delete, and automatic shredding at day 14 (run by the worker). Tests walk every route for response text and for cross-organiser access.
  6. End-to-end check: eval polls through the member form, the worker and report storage, compared with the pipeline's own run. CI test `tests/app/test_end_to_end.py` (all 5 polls, fake text-only LLM, reports must be identical); live check `python -m eval.app_e2e --poll <id>` (real LLM, both runs live, scored against the key). See the step 6 notes.

- **Pipeline v2.4, Call 1 view splitting** (PR #14): the app end-to-end check found Call 1 sometimes splits the leading answer into small variants (poll 1: `extend` 23 + 3 + 1 + 1), giving a narrow majority marked robust instead of a clear one. Poll 1 is a `choice` question, so no group links the variants. Call 1 now links each variant to its main stance (`variant_of`, checked in code); the stance-level robustness check also recounts with variants folded in and flags a call that changes; `unsettled_by` (`labels` / `variants`) names the reason in the summary, the text render and the app's report pages. Counts and themes are unchanged. Spec updated to v2.4 (§4.2, §4.7, §5, §12, §15).

## Next

The app MVP steps are all built. Candidates, to choose from:
- A clean final run of all 5 polls on the current prompts (v2.4), with the naive baseline.
- Pipeline Milestone 2: new polls, a locked test set, judge calibration.
- Anti-stuffing options (`deferrals.md` §8), then set the size gate back to 5.

## Step 6 notes (end-to-end check)

- **App fidelity:** the CI test submits each eval poll's 40 responses through the form over HTTP, runs the worker's job, and checks the stored report equals the pipeline's own run cleaned the same way (only `poll_id`, `base_seed`, `run_index`, latency and cost may differ). The fake LLM answers from response text only, so the app's random response order and its own seed can't explain a difference. It fails if a single response is changed.
- **Live check (poll 1):** two live runs (app, reference) can't match exactly: different seeds, and the model is not deterministic. Pass criteria, fixed before the first run: same received / respondents / exclusions, same stance-level result and leading view, every key view found, each view's count within ±2, no leakage. The script keeps the app run's uncleaned report in memory only to score it, and checks it cleans to the stored report.
- **Results, 2026-12-10:** run 1 failed (counts: `extend` 25 vs 28); run 2 failed (result: the reference split `extend` into 23 + 3 + 1 + 1, a narrow majority marked robust, wrong and unflagged). Both failures came from Call 1 splitting a view, on either side, not from the app; this led to PR #14. Run 3, after #14: passed 7 of 7 (both majority `extend`, robust; 27 vs 28 / 8 / 4; F1 0.99 vs 1.00; 5 calls each). The new variant flag did not fire live in run 3.
- **Test-only setting:** the form's rate limit is raised in the test and the script, because all 40 submits come from one client.

## Step 5 notes (differences from the app spec)

- **No HTMX yet.** Analyse progress uses a 5-second `<meta refresh>`, so no JavaScript library is vendored. The response count updates on reload.
- **An organiser row is created when a sign-in link is requested,** not when it is used (the `login_tokens` foreign key needs it). This keeps the answer and the work the same for new and known addresses, but stores addresses that never sign in. Pruning those is deferred.
- **Report links:** "stop all, then make a new one" replaces a link. No per-link revoke, because links are stored only as hashes, with no label.
- **Closing time:** entered as local time plus a UTC offset (preselected from the browser); shown in UTC.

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

**v2.4 check (2026-12-10), pipeline only, 2 runs per poll, same model:** macro-F1 0.950, minority recall 1.00, majority calls correct 20 of 20, wrong and unflagged 0, flag rate 0, leakage 0, 5.2 LLM calls per poll (unchanged). Call 1 split poll 1 once (`extend` 25 + `seasonal_extend` 3) and linked the variant; 25 of 40 is already a clear majority, so the call stayed robust, correctly. No link was dropped. The flag itself was not triggered live in these 10 runs; it is shown by tests replaying the 23 + 3 + 1 + 1 codebook. Tokens per poll about 9–13k input, 3–8k output; Call 1 about 2.9k input. No cost figure (`prices` is empty). Too few runs to compare rates with earlier results.

## Known gaps (deferred)

- No clean, single-config final run of all 5 polls; no naive baseline in the latest eval.
- No locked test set (pipeline Milestone 2), so results are dev-set only.
- Summary quality (faithfulness, fairness, `must_mention`) is not scored; the LLM judge is not built.
- `prices` in `config.yaml` is empty, so there are no cost figures.
- Shared misreadings (both passes agree on a wrong label) cannot be flagged.
- A split of one answer that Call 1 does not link with `variant_of` is still not caught (v2.4).
- App: unused organiser rows (sign-in requested, never used) are not pruned; the SMTP sender is untested against a real server.
- **Size gate off (2026-12-10):** `pipeline.min_respondents` is 1 (spec default 5), so small polls get full reports and their counts can show who said what. Reason: the organiser can fill links with known answers to get past any gate, so the gate wasn't a real guarantee. Code and tests are kept; revisit with the anti-stuffing options in `deferrals.md` §8, then set it back to 5.

Detailed notes are kept locally in `deferrals.md` (not tracked).
