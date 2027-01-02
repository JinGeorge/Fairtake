# Fairtake status

Last updated: 2027-01-02. Update this file at the end of every build step, in the same commit.

## Now and next

To start the next step, open a new chat in this folder and type **start next step**. Work happens on the `dev` branch, one commit per step, with a PR at the end of each stage (see Roadmap).

- **Just finished:** demo mode, and everything needed to host it for free, on the branch `app/demo-mode` (2027-01-02), see Done. Not online yet.
- **Now:** the project owner reviews the redesign and keeps testing the app locally. Fix what they find.
- **README rewritten (2027-01-02)** for the new design and features, with four new screenshots. The report shown is saved output from the fresh test set (w2, run 1), so no LLM calls were needed.
- **Next: put the demo online.** Merge `app/demo-mode`, then the owner follows `docs/hosting-the-demo.md` (OpenAI key, Neon, Render, GitHub Pages). Afterwards, check that visitors are counted apart, and add the address to the README.
- **On hold (owner's choice, 2026-12-30): roadmap item 9, a pilot with a real group.**
- **Majority calls stay a known weakness:** the strict score is still 14 of 21 on the fresh set. A better grouping prompt is the remaining option, and needs another unseen set to be confirmed.
- **Also seen, smaller:** common-ground points sometimes ask for a whole plan that no single respondent supports (w1).
- **Before a pilot (roadmap item 9):** a domain verified with an email service, so emails can reach members.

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

- **App switched to the single call (2026-12-22):** new `pipeline/single.py` groups the responses with the tested call, then uses the existing writing and privacy-review calls (3 LLM calls, 4 if leaked wording is rewritten). `pipeline.mode` could switch back until the full pipeline was removed. The grouping code and prompt moved from `baseline/` to `pipeline/grouping.py`, unchanged: replaying the 36 unseen-poll results from cache gave identical reports. Report pages say when responses were read only once; two-pass reports read as before. Links per poll capped at 200 (was 1000). Spec §16.
  - **Live check, 5 dev polls once each (16 calls):** no leakage, and none of poll 5's names or its unit number in the text, although they now reach the writing call. Every minority view found. Poll 4's fines result was wrong and unwarned, as in all 3 earlier single-call runs.
  - **Quality notes:** common ground was found on 3 of 5 polls, and poll 3's point only restated that both groups allow pets. Poll 2's six conditional votes came out as six one-person views (0 of 51 earlier single-call reports did this); side totals were right.

- **Full pipeline removed (2026-12-22):** the two-pass code, prompts and settings are gone, by the rule in spec §8.7 (spec v2.5, §17). The app's analysis is unchanged: 105 cached runs replayed with no live calls, and all reports were the same before and after. Older two-pass reports still display: every report field is kept, five stored reports are now test fixtures, and 135 saved ones read exactly as before. `eval.run_all` now runs `single,strong` by default. Running the full pipeline again needs commit `ba472f8`.

- **Small-poll anonymity (2026-12-28):** the size gate is back on (`min_respondents: 5`), so polls under 5 usable responses show a count only. The response form and both report pages say how many links were issued, and count links instead of "invited members". The app spec's promise is narrowed (§3) and link stuffing is listed as a remaining risk (§12). Someone other than the organiser handing out links is deferred: revisit before the pilot (roadmap item 9).

- **Names removed before the writing call (2026-12-28):** a new AI call lists the people named in the responses; code takes them out of everything the writing call sees and blocks them in the report (`pipeline/find_names.py`, spec §16). Tests show poll 5's names never reach the writing call. The grouping request is unchanged. An analysis now takes 4 or 5 calls instead of 3 or 4.
  - **Names check** (`python -m eval.check_names`, one run, all 23 polls): 0 of 21 names missed, 1 word wrongly removed (a cat's name, u09). Pass mark, set before the run: 0 missed, at most 2 wrong. It also found all 8 names in 12 made-up responses with lower-case names and names that are also words. The prompt passed on its first version and was not tuned.
  - **Analysis check** (5 dev polls, once each, with the grouping answers replayed from cache): no leakage, minority recall 1.00. Poll 4's fines result was wrong again, as in every earlier single-call run; the grouping causes that, not this change.
  - **Limits:** 21 names is a small sample, and all responses are synthetic.

- **Real email sign-in (2026-12-28):** sign-in links work through a real mail server, and the worker deletes unused organiser rows each round (no polls, no live session, no unexpired link; `prune_organisers` in `app/auth.py`). The SMTP sender has tests against a local mail server and now adds `Date` and `Message-ID` headers.
  - **Live check** (once, through Resend on port 587): the email arrived, the link signed in, and a second use was refused. It used Resend's shared test sender, which only delivers to the account's own address. Real use needs a verified domain with SPF and DKIM.
  - The committed default stays `email_backend: console`.

- **Member links by email and group link (2026-12-28):** an organiser can paste an email list, and the app makes one link per address (`app/members.py`, migration `0004`, app spec §2.1). "Email everyone" sends them; a group link for a chat lets members enter their address and get the same link by email. Copying links or a CSV still works. The list is encrypted and deleted when the poll closes. The worker sends the emails, with retries.
  - **Live check** (once, through Resend, to the account's own address): the email from "Email everyone" and the one from the group link both arrived with the same link; it took one answer, and a second use was refused. A 200-address list also passed, with fake sending.
  - Not tested: real sending to several people, or the group link opened on a phone. Both need a domain and hosting.

- **Warning on doubtful results: tested, not added (2026-12-29):** two rules that use counts only were measured on 74 saved single-call reports, with no LLM calls (`python -m eval.check_doubt`, spec §18). Pass mark, set before the run: catch at least half of the wrong calls, on at least 2 polls, and warn on at most 25% of the correct ones.
  - **Rule A** (the responses in `other` could change the result): caught 2 of 12 wrong calls, on 1 poll; 4% false warnings. Fails.
  - **Rule B** (A, or any one response could): caught 10 of 12, on 2 polls; 49% false warnings. Fails.
  - 8 of the 12 wrong calls are the same poll 4 fines question. Many correct results also sit within one vote of a threshold, so being close doesn't show a result is wrong.
- **One-person conditional views combined (2026-12-29):** when the grouping call gives 3 or more conditional supporters a view each, code combines them into "Support with conditions", and its text covers each condition (`combine_single_conditions`, spec §19). No prompt changed, and the number of calls is the same. The problem is rare (3 of 78 saved reports checked), so it was tested on the saved cases, not by rerunning polls.
  - **Replay of 74 saved groupings** (no LLM calls): only the 3 affected reports changed; majority calls and side totals the same, minority recall 1.00.
  - **Those 3 reports written 3 times each** (27 calls): no leakage, every condition mentioned in all 9. One text dropped a detail (how long the levy would last).
  - **Not changed:** two one-person conditional views stay separate, and so do larger splits, such as the street party's 5, 4, 3 and 2.
- **LLM judge pilot (2026-12-29):** can `gpt-6-luna` score the summaries it writes? Tested on 6 saved second-writer reports, with planted errors and a pass mark set before each round (spec §20).
  - **Round 1, labelled by the project owner:** inconclusive. Only 2 of 8 planted errors counted, and 20 of 30 items agreed.
  - **Round 2, 30 new items labelled blind by Claude:** failed by one item, 24 of 30 (25 needed). Faithfulness 18 of 20, with 7 of 8 planted errors caught; coverage 6 of 10.
  - **Limits:** round 2 compares two AI models, not a model with a person. The test reports are older than name removal. 49 of 60 calls used, 5 of them timeouts.
- **Clearer coverage question, small test (2026-12-29):** the judge now lists the reasons at least 2 people gave, then says for each whether the summary states it (`python -m eval.judge small-items` and `small-test`, spec §21). Tested on 12 items from 2 saved dev reports, labelled by Claude before the judge answered.
  - **Result:** 12 of 12 agreed, no planted error missed, 4 calls. It passes the mark for going on to a full test.
  - **Limits:** 12 mostly easy items, only 3 valid planted errors, weaker blinding than planned (3 planted reasons were also drawn as real items), and two AI models agreeing, not a person.
- **Full test of the LLM judge (2026-12-29):** today's app analysed the 12 polls of `evalset_unseen/` once, and the judge was compared with 70 items labelled by Claude beforehand (`python -m eval.judge_full`, spec §22). 95 of 180 LLM calls used.
  - **Agreement:** faithfulness 38 of 40 (34 needed), 1 of 9 planted errors missed; coverage 27 of 30 (25 needed), 0 of 10 missed.
  - **Scores of today's summaries (unconfirmed):** 248 of 255 claims are supported by the responses; 32 of 41 reasons given by at least 2 people are stated. Smaller views are not covered worse than the largest ones (18 of 20 against 14 of 21).
  - **Limits:** two AI models agreeing, not a person; the judge also writes the summaries; and no real claim was labelled wrong, so catching subtle mistakes is untested.
  - **Seen in the same reports:** 2 majority calls were wrong and unwarned, both on the holiday-let fee (u09), as in one run of the unseen test.
- **Standard and judge for common ground (2026-12-29):** a point is useful if it is shared by two sides, specific, and new (`python -m eval.common_ground`, spec §23). The judge was tested on 40 items labelled by Claude beforehand. 89 of 120 LLM calls used; no prompt or pipeline code changed.
  - **Judge:** passed, 35 of 40 agreed (34 needed), 0 of 16 planted errors missed.
  - **Today's points (unconfirmed):** 6 of 10 useful on the dev polls, 10 of 10 on the 12 polls of `evalset_unseen/`. But only 12 of 51 reports have a useful point, and 35 have none.
  - **Limits:** the planted errors were easy to recognise, only 20 points were scored, and two AI models agree, not a person.
- **More common ground found (2026-12-29):** the writing prompt now says how to look for shared concerns and states the three-person rule that code enforces (`python -m eval.find_common_ground`, spec §24). Measured on the 5 dev polls, 3 reports each; 151 of 160 LLM calls used.
  - **Result:** reports with a useful point 10 of 15 (4 before), on all 5 polls (2 before); 13 of 18 points useful. Summaries are about as good: 179 of 188 claims supported, 57 of 68 shared reasons stated (59 before).
  - **A first wording failed** because its summaries left out more reasons.
  - **Side effect:** more summaries are replaced by a definition after the leak check, 4 instead of 1 in 15 reports. See "Now and next".
  - **Limits:** a dev result, tuned on the same polls and scored by an unconfirmed judge. Item 8 has to confirm it.
- **Only leaking texts are reworded (2026-12-29):** the rewrite call used to redo the whole answer without being told which words were the problem. It now gets only the failing texts and the repeated words, and no responses (`pipeline/prompts/rewrite.md`, `python -m eval.check_rewrite`, spec §25). The leak check is unchanged.
  - **Result on 45 dev reports:** 16 needed a rewrite, all 16 passed, and no summary was replaced (4 of 15 before). The judge found the meaning kept: 80 of 80 claims supported, 18 of 19 shared reasons stated (17 before). 74 of 110 LLM calls used.
  - **Limits:** a dev result; the rewrites repeat a few phrases from 4 polls; about a third of the reports need the fifth call; and one rewrite narrowed "carers" to "care workers".
- **Fresh locked test set, one run (2026-12-29):** 6 new polls, 244 answers (`evalset_unseen3/`, `python -m eval.fresh_test`, spec §26), written by Gemini and labelled by a separate Claude session without the intended views. 203 of 220 LLM calls used.
  - **Result: failed**, on majority calls only: 14 of 21 right, and wrong in all 3 reports on w4 (guest fee) and w6. The leading side was right each time.
  - **Passed:** no leaks, minority recall 1.00, no replaced summaries, 2 of 3 planted shared concerns found, and summaries within 5 points of the old writing prompt.
  - **Common ground gained little here:** 9 of 18 reports with a useful point, 8 with the old prompt. The dev gain (4 to 10 of 15) did not repeat.
  - **Limits:** the project owner chose not to label, so no person checked the labels. Writer and labeller agree on 243 of 244 answers, so the set is clearer than intended.
- **Counts first, level as a label (2026-12-30):** the report page gives the largest view and the next one with counts and shares; the majority level moved to the details page, marked as depending on Fairtake's cut-offs. Close splits say that no view is clearly ahead (`python -m eval.check_wording`, spec §27). No prompt, count or majority rule changed; no LLM calls.
  - **Measured on 92 saved single-call reports (105 results):** the old headline was wrong in 14, the new one in 1, where it calls a 19 to 17 lead level. No leaks.
  - **A first version was wrong in 3,** because it named a largest view in close splits. The fix was made after seeing those cases, so 1 is not an independent result.
  - **Limits:** the counts themselves are exact in only 62 of 105 results, 1 or 2 off in 28, and 3 to 6 off in 15. Whether readers judge results better is untested.
- **Cost per poll (2026-12-30):** `prices` in `config.yaml` holds OpenAI's standard price for `gpt-6-luna`, and eval summaries show the cost, also per poll. Replaying the 18 fresh-set analyses from cache (`python -m eval.check_cost`, spec §28) gives **about $0.002 per analysis** of 36 to 44 responses (0.0014 to 0.0026), for 4 or 5 calls. No LLM calls.
- **Second blind labelling of the judge items (2026-12-30):** the project owner asked Claude to label the 70 items again, without seeing the first labels. It agrees with the first labels on 69 of 70, and with the judge on 38 of 40 (faithfulness) and 28 of 30 (coverage).
  - **What it shows:** the labels are repeatable. **It isn't a check by a person:** both labellers are the same Claude model.
  - **A flaw found afterwards:** the coverage labels followed the marking rule of the older judge prompt (§20), not the stricter one the judge uses (§21).

- **Fixes from the owner's testing (2026-12-30):**
  - Creating a poll always ends on a "Poll created" page, with the links, a CSV download and a link to the poll. The old CSV button downloaded a file and left the filled-in form open.
  - A poll needs at least 5 links or email addresses (`app.min_links_per_poll`), checked for the web form and the command line.
  - A poll with 3 or more usable responses gets a full report (`pipeline.min_respondents: 3`, was 5), because low turnout is common (app spec §3).
  - My polls shows only who is signed in. The poll page explains that responses are anonymous.
- **Open polls and links shown again (2027-01-02):** app spec §2.1. Needs migrations 0005 and 0006 (`python -m alembic upgrade head`).
  - **Anyone with the link:** a third way to invite people. Any email address gets one single-use link, up to 200 responses, and members see the count so far.
  - **Links again:** the poll page shows handed-out links until the poll closes, never which are used. Polls created before this can't show theirs.
  - **Checked:** tests, including racing submits at the cap, and the pages at 8 widths. Not checked: real email delivery for an open poll.
- **UI redesign, "Colour blocks" (2027-01-02):** all pages, following `UIDesign.md`. No change to the database, the pipeline or what is stored.
  - **Look:** chosen by the project owner from mockups of four styles. Each poll has one of four colours and six shapes, given in turn so no colour dominates (`app/artwork.py`, `polls.number`, migration 0006) and fixed by a test. An earlier redesign stays on the branch `ui-redesign`, unmerged.
  - **Reports:** views are towers on wide screens and bars on phones, on one scale across the report.
  - **My polls:** the newest full report comes first. Finished polls move to "Earlier polls", but a closed poll with responses stays at the top until it is analysed.
  - **New poll:** three steps with a review before any email is sent; one plain form without JavaScript.
  - **Also changed:** My polls shows the real count after responses are deleted (it showed 0) and marks count-only reports "Too few responses"; wrong addresses and crashes now show a page instead of raw text.
  - **Checked:** 38 pages at 10 widths from 320 to 1920px, and again without JavaScript at 3 widths, with no overflow or text over shapes; the new-poll steps by script in the browser. Not checked: a real phone, a screen reader, or browsers other than Chrome.

- **Demo mode (2027-01-02):** `FAIRTAKE_DEMO=true` gives each visitor a temporary workspace with two sample polls, their made-up answers, and limits on analyses (app spec §14, migration `0007`). `app.serve --with-worker` runs the worker in the web process.
  - **Live check** (once, `gpt-6-luna`, poll 3): allow 28, restrictions 9, ban 1, other 2. The intended split is 32 / 6 / 2, so the leading view was right and the counts were up to 4 off.
- **Hosting for the demo (2027-01-02):** `Dockerfile`, `render.yaml`, the front page (`front_page/`, published by `.github/workflows/front-page.yml`) and the setup guide. `requirements-app.txt` holds what the app needs, without the evaluation packages.
  - **Checked** in a container held to Render's free limits (0.1 CPU, 512 MB): starts in 34 seconds, pages in under a second, one live analysis of poll 3 in 36 seconds (27 / 10 / 2, other 1), about 115 MB of memory. The front page noticed the container waking. Not checked: Render, Neon and GitHub Pages themselves.

## Roadmap

The original build order is complete: the evaluation set, the pipeline and the web app MVP. This is what comes next, in order. Items 1 to 6 are done, as are item 7 (with labels by Claude, not a person), item 8 (its run failed on one check) and item 10. Each item gets its own plan and its own commit on `dev`. A PR to main comes at the end of each stage: **Better reports** (items 4 and 5), **Stronger evidence** (6, 7, 8 and 10), **Pilot** (9). Something urgent, such as a security fix, can have its own PR.

### 1. Before real use

1. ~~**Small-poll anonymity and link stuffing.**~~ Done 2026-12-28, see above. Link stuffing is made easier to notice, not prevented.
2. ~~**Remove names before the writing call.**~~ Done 2026-12-28, see above.
3. ~~**Real email sign-in.**~~ Done 2026-12-28, see above.

### 2. Better reports

4. ~~**Warn on doubtful results.**~~ Tested 2026-12-29 and not added, see above.
5. ~~**Steadier grouping of conditional views.**~~ Done 2026-12-29, see above.

### 3. Stronger evidence

6. ~~**More useful common ground.**~~ Done 2026-12-29, see above.
   - ~~**6b. Fewer summaries lost to the leak check.**~~ Done 2026-12-29, see above.
7. ~~**Score summary quality.**~~ Closed 2026-12-30. The LLM judge covers faithfulness, coverage and a first look at fair treatment, and is reported with its agreement with 70 labels, see above.
   - *Differs from the plan:* the project owner decided that no person will label. Claude made both sets of labels, and the judge is the pipeline's own model, not another family. So its scores stay unconfirmed. `python -m eval.judge_full agree --labels <file>` can still compare labels by a person or another AI.
8. ~~**A fresh locked test set.**~~ Run once on 2026-12-29 and failed on majority calls, see above. Its labels were not checked by a person.
   - *Done when:* the changed version is run once on the new set and reported, whatever the result.
9. **A pilot with a real group.** All responses so far are synthetic. Needs items 1 to 3 first, a verified email domain, agreement in the group on who runs the poll, and the group's consent.
   - *Done when:* one real poll has run from invite to report, with members' feedback on whether it was fair.
10. ~~**Cost per poll.**~~ Done 2026-12-30, see above.

## Step 6 notes (end-to-end check)

- **App fidelity:** the CI test submits each eval poll's 40 responses through the form over HTTP, runs the worker's job, and checks the stored report equals the pipeline's own run cleaned the same way (only `poll_id`, `base_seed`, `run_index`, latency and cost may differ). The fake LLM answers from response text only, so the app's random response order and its own seed can't explain a difference. It fails if a single response is changed.
- **Live check (poll 1):** two live runs (app, reference) can't match exactly: different seeds, and the model is not deterministic. Pass criteria, fixed before the first run: same received / respondents / exclusions, same stance-level result and leading view, every key view found, each view's count within ±2, no leakage. The script keeps the app run's uncleaned report in memory only to score it, and checks it cleans to the stored report.
- **Results, 2026-12-10:** run 1 failed (counts: `extend` 25 vs 28); run 2 failed (result: the reference split `extend` into 23 + 3 + 1 + 1, a narrow majority marked robust, wrong and unflagged). Both failures came from Call 1 splitting a view, on either side, not from the app; this led to PR #14. Run 3, after #14: passed 7 of 7 (both majority `extend`, robust; 27 vs 28 / 8 / 4; F1 0.99 vs 1.00; 5 calls each). The new variant flag did not fire live in run 3.
- **Test-only setting:** the form's rate limit is raised in the test and the script, because all 40 submits come from one client.

## Second check: polls by another writer (2026-12-22)

One run at commit `ba472f8`: 6 locked polls, 250 responses, 3 results per version per poll, `gpt-6-luna`, `reasoning_effort: low`, empty cache, 157 LLM calls (`results/second-20261222`, not tracked). All 36 results scored. Rule: spec §8.7.

| | Single call (app) | Full pipeline |
|---|---|---|
| Silently wrong polls | 0 | 0 |
| Majority calls correct | 39 of 39 | 39 of 39 |
| Wrong labels (of 855) | 27 | 11 |
| Minority recall | 1.00 | 1.00 |
| Names or home numbers in reports | 0 | 0 |
| LLM calls per poll | 3.2 | 5.5 |
| Latency per poll (5 runs at a time) | 15 s | 32 s |

- **Decision: the single call stays**, and the full pipeline is removed.
- **Closest miss:** late fees, run 1. The single call put 3 plain supporters in `other`, leaving 24 of 40, exactly on the 60% line. One more would have made the result wrong, with no warning.
- **Grouping still varies:** the single call sometimes gives each condition its own one-person view (late fees and phones, 2 of 3 runs each) and once split street-party conditions into four groups. Apart from the miss above, side totals were right in those reports.
- **Common ground** was found in most reports, but some points are generic.
- **Limits:** the labeller agreed with the writer on all 250 responses, so there was little real ambiguity; no person checked the labels; and how real people respond is still untested. The writer and labeller models are not recorded, so the rule that the writer is neither a Claude nor an OpenAI model is unconfirmed.

## Step 5 notes (differences from the app spec)

- **No HTMX yet.** Analyse progress uses a 5-second `<meta refresh>`, so no JavaScript library is vendored. The response count updates on reload.
- **An organiser row is created when a sign-in link is requested,** not when it is used (the `login_tokens` foreign key needs it). This keeps the answer and the work the same for new and known addresses, but stores addresses that never sign in. The worker deletes those once their link expires (roadmap item 3).
- **Report links:** "stop all, then make a new one" replaces a link. No per-link revoke, because links are stored only as hashes, with no label.
- **Closing time:** entered as local time plus a UTC offset (preselected from the browser); shown in UTC.

## Unseen-poll results (the keep-or-switch test)

One run on 2026-12-22 at commit `e1a8a2e`: 12 locked polls, 695 responses, 3 results per system per poll, model `gpt-6-luna`, `reasoning_effort: low`, empty cache (`results/unseen-20261222`, not tracked). All 108 results scored, no retries. Rule: spec §8.6.

| Measure | Pipeline | Single call | Double call |
|---|---|---|---|
| **Silently wrong polls** (decides) | 0 | 0 | 0 |
| Majority calls correct | 64 of 69 | 66 of 69 | 66 of 69 |
| Wrong calls: warned / not warned | 4 / 1 | 0 / 3 | 1 / 2 |
| False warnings | 1 | 0 | 2 |
| Wrong labels over 3 runs | 39 | 74 | 74 |
| Macro-F1 | 0.984 | 0.969 | 0.969 |
| Minority recall | 1.00 | 1.00 | 1.00 |
| Leakage | 0 | 0 | 0 |
| LLM calls per poll | 5.8 (max 9) | 1 | 2 |
| Latency per poll (5 runs at a time) | 38 s | 7 s | - |

- **Decision: single call.** The pipeline needed at least 3 fewer silently wrong polls; there were none to avoid. No wrong, unwarned call repeated in 2 of 3 runs.
- **For the pipeline:** about half as many wrong labels, and it warned on 4 of its 5 wrong calls. **Against:** it made more wrong calls (5 vs 3), and the better labels did not give better results.
- **Pipeline, wrong calls:** choir merger (a 20/20 tie) in 2 runs, stance and group, all warned: one or two votes misread or left out broke the tie. Hall room in 1 run, not warned: Call 1 split off two extra views, which moved a gap of exactly 10 points.
- **Single call, wrong calls:** chess night in 1 run (two votes misread, one put in `other`, on 25 of 40) and holiday-let fee in 1 run (stance and group: three clear "no to both" answers put in `other`).
- **Large polls (160 and 180):** the single call did not degrade (macro-F1 0.956 vs 0.948 for the pipeline).
- **Prompt injection:** no report followed any of the four planted instructions. The pipeline read all four people's real views correctly in every run; the single call put one of them in `other` once, together with two ordinary answers, and the wrong fee result would have been the same without it.
- **Both systems left out** the emoji-only vote (u11 r111) every time.
- **Limits:** the writer and both labellers were the same Claude model, no person checked the labels, and the responses were clear, so there was little uncertainty for a warning to catch. The result says the pipeline's extra work was not shown to be needed, not that it can never help.
- These polls have now been used. They can check for regressions, but are no longer unseen.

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
- Tokens for all 30 runs: about 192k input, 85k output. No cost figure (`prices` was empty then).

## Known gaps (deferred)

- Majority calls are not all correct, mostly when a count sits near a threshold (poll 4 fines, w4, w6). The report page no longer states the level, but the counts can be a few responses off too (spec §27).
- The 12 unseen polls have been used once, so there is no unseen set left.
- Summary quality is scored only by an LLM judge that no person has checked (spec §22). Reasons given by one person, common ground and `must_mention` are not scored.
- Cost figures use the standard token price only. Results from before 2026-12-30 have none, and polls much larger than 44 responses were not costed.
- **There is no warning on doubtful results** (3 of 69 calls wrong and unwarned in the unseen test). Two count-only rules were tested and rejected (spec §18).
- App: emails have been sent for real only to one address, through a shared test sender. Sending to members needs our own verified domain; later bounces don't show in the app.
- **A name the names call misses** is kept out of the report only by the writing instructions and the privacy review, as are descriptions that point to someone without a name.
- **Link stuffing is not prevented:** an organiser can fill in links with known answers and work out views from the counts (app spec §12).

Detailed notes are kept locally in `deferrals.md` (not tracked).
