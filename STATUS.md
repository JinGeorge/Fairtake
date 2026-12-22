# Fairtake status

Last updated: 2026-12-22. Update this file at the end of every build step, in the same commit.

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

- **Clean dev results run (2026-12-22):** pipeline vs strong baseline, all 5 polls, 3 runs each, current v2.4 prompts, empty cache. Spec §7, §8 and §10 changed to match (naive baseline optional, 3 runs instead of 5). `eval/run_all.py` runs jobs in parallel (`eval.workers`), adds a per-poll table and `run_info.json`, and has `--fresh-cache`. Results below: two Milestone 1 targets missed, both on majority calls.

- **Milestone 2, decision rule and tooling (2026-12-22):** the spec now says how 12 unseen polls decide between the pipeline, the single call (strong baseline) and the double call (§8.6). Added `baseline/double_call.py`, acceptable calls in the scorer (a second mark; the strict one is unchanged), `eval/decide.py`, and one automatic retry for failed eval runs. No prompt, pipeline or key changed.

## Next

**The pipeline is frozen** (prompts, rules, thresholds) until the Milestone 2 decision. The five dev polls are now a regression check, not a score to improve, so poll 4 fines stays as recorded.

1. **Done 2026-12-22:** 12 unseen polls (695 responses) written, labelled blind by two separate sessions and locked in `evalset_unseen/`. Both labellers matched the key on all 739 labels. All three were Claude and no person checked them; say so with any result.
2. Run once: `python -m eval.run_all --unseen --systems pipeline,strong,double --fresh-cache` (about 260 LLM calls), then `python -m eval.decide <scores.json>`. Publish the result either way.
3. If the rule picks a single or double call, plan the app switch separately.

Before real use: anti-stuffing options (`deferrals.md` §8), then set the size gate back to 5; test the SMTP sender against a real server.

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

Run of 2026-12-22: model `gpt-6-luna`, `reasoning_effort: low`, 5 polls x 3 runs, empty cache, all 30 runs scored (`results/final-20261222`, not tracked). **Dev-set results:** the prompts were tuned on these same 5 polls. Mean ± sd over polls and runs.

| Metric | Target | Pipeline | Strong baseline |
|---|---|---|---|
| Macro-F1 | ≥ 0.90, not below strong | 0.953 ± 0.046 | 0.941 ± 0.070 |
| Minority recall | ≥ 0.95 | 1.00 | 1.00 |
| Majority calls correct | 100% | **23 of 30 (missed)** | 23 of 30 |
| Wrong and unflagged calls | 0 | **2 (missed)** | 7 (it has no flag) |
| Leakage | 0 | 0 | 0 |
| LLM calls per poll | ≤ 6 typical, ≤ 10 | 5.3 (max 6) | 1 |
| Latency per poll (5 runs at a time) | - | 33 s | 8 s |

Majority calls leave out the group level of the two `choice` polls (1 and 3), where there is no group call to make. With them the scorer counts 29 of 36 for both; `summary.md` averages per run, so it shows 0.867.

- **Macro-F1 is a tie.** The paired difference is +0.011 with an sd of 0.045. By poll the pipeline is ahead on poll 4 (0.898 vs 0.821) and within 0.012 on the others.
- **The pipeline's gain is the flag, not more correct calls.** It flagged 5 of its 7 wrong calls. It also flagged 4 correct ones (9 flags in 36 calls).
- **Poll 4 fines, 6 of the 7 wrong calls (stance and group, all 3 runs).** 24 of 40 oppose instead of 22, which is exactly the 60% line, so a narrow majority became a majority. The two extra are r14 and r23, who propose another scheme and reject or criticise fines. The overlay accepts "oppose" for both as a label, but the expected call still assumes 22. In run 2 both passes agreed, so the call was marked robust: these are the 2 unflagged ones. The baseline is wrong here for another reason: it splits the opposers (17-18) into `conditional` and `alternative` and reports a plurality.
- **Poll 5, 1 wrong call (run 2).** Call 1 split `support` into 17 + 3 (`support_with_safeguards`), giving a plurality instead of a narrow majority. The v2.4 variant check flagged it, its first catch in a live run.
- **Labels wrong in all 3 runs:** poll 3 r25, r28 and r34 (allow, with a mild suggestion, read as allow with restrictions) and poll 4 r03 (supports both, after a warning period, read as conditional on fines). Both passes agreed, so none was contested. None changed a call.
- The v2.4 check of 2026-12-10 had 20 of 20 calls correct over 2 runs per poll. No prompt or pipeline change since then explains the drop; poll 4 fines sits on the threshold, and 2 runs were too few to show it.
- Tokens for all 30 runs: about 192k input, 85k output. No cost figure (`prices` is empty).

## Known gaps (deferred)

- Majority calls are not all correct, and a call on a threshold can still be wrong and marked robust when both passes agree (poll 4 fines).
- No locked test set (pipeline Milestone 2), so results are dev-set only.
- Summary quality (faithfulness, fairness, `must_mention`) is not scored; the LLM judge is not built.
- `prices` in `config.yaml` is empty, so there are no cost figures.
- Shared misreadings (both passes agree on a wrong label) cannot be flagged.
- A split of one answer that Call 1 does not link with `variant_of` is still not caught (v2.4).
- App: unused organiser rows (sign-in requested, never used) are not pruned; the SMTP sender is untested against a real server.
- **Size gate off (2026-12-10):** `pipeline.min_respondents` is 1 (spec default 5), so small polls get full reports and their counts can show who said what. Reason: the organiser can fill links with known answers to get past any gate, so the gate wasn't a real guarantee. Code and tests are kept; revisit with the anti-stuffing options in `deferrals.md` §8, then set it back to 5.

Detailed notes are kept locally in `deferrals.md` (not tracked).
