# Fairtake: Web App Spec (v0.1, draft for review)

This spec covers the web app around the pipeline: build-order steps 3–5 in `CLAUDE.md` (the response form and encrypted storage, the report page, the invite service and admin dashboard). The pipeline itself is specified in `Fairtake_pipelinev2.md` (v2.3); this spec only adds how the app feeds it and shows its output.

**Status:** draft. All open decisions in §13 were settled on 2026-12-09, including the implementation choices that were marked Proposed (§13, items 8–13). Nothing here is built yet.

---

## 1. Goal and scope

**MVP goal:** one organiser can run a real anonymous poll end to end:

1. Create a poll and get single-use links.
2. Members answer through those links.
3. The poll closes, and Analyse runs the pipeline once.
4. Members open a readable report, with a details view for anyone who wants to check the numbers.

**In scope for the MVP:**
- one free-text question per poll, with optional sub-questions (pipeline §4.0);
- member links by email from the organiser's list, through a group link, handed out by the organiser, or for anyone with a shared link (§2.1);
- English only;
- one organiser per poll.

**Out of scope for the MVP:**
- sending invites by SMS;
- organisations or teams;
- editing a submitted response;
- polls with several separate questions;
- translations;
- payments;
- an analytics dashboard;
- a public poll directory.

---

## 2. Roles and flows

| Role | Can | Can never |
|---|---|---|
| **Organiser** (admin, signed in by email magic link, §9) | See their polls on a "My polls" dashboard, create a poll, copy or download member links, see the **response count**, close the poll, run Analyse, share the report | See any response text, or which link produced which response |
| **Member** (respondent) | Open their link, submit one response, see a confirmation | Submit twice, see other responses |
| **Reader** (anyone with the report link) | Read the report: the simple view and the details view | See response text, ids or labels |

**Flows:**
1. **Create.** The organiser enters a question, optional sub-questions, the number of links needed and an optional closing time. The organiser must be signed in (§9). The poll needs at least 5 links or addresses (`app.min_links_per_poll`). A "Poll created" page then shows the member links (copy, or download as CSV) and adds the poll to "My polls".
2. **Respond.** A member opens their link, reads the question and a short privacy note (which says how many links were issued), writes a response and submits. The link is then used up. Reopening it shows "already used or not valid" and no content.
3. **Watch.** The organiser's page shows "N responses received" and nothing else.
4. **Close.** At the closing time, or when the organiser chooses, the poll stops accepting responses.
5. **Analyse.** The organiser clicks Analyse, and the pipeline runs once in the background. The organiser's page shows its progress, then the report.
6. **Share.** The organiser copies the report link and shares it with members.

### 2.1 How members get their links

**Decided and built 2026-12-28,** to make inviting people easy. The organiser picks one when creating the poll:

- **An email list.** The organiser pastes the members' addresses. Each address gets one single-use link. It can reach the member in two ways, and a poll can use both:
  - **Email everyone:** the worker emails each address its link.
  - **Group link:** one link to post in a group chat (`/join/<token>`). A member opens it and enters their address. If it is on the list, their link is emailed to them. Reading that inbox is the check of who they are, so there is no account and no separate verification email.
- **Separate links.** The organiser copies the links or downloads them as CSV and hands them out. The poll page shows them again until the poll closes.
- **Anyone with the link (added 2027-01-02),** for less serious questions. One link to share (`/join/<token>`), with no list. Anyone enters an email address and is emailed their own single-use link.

**Rules for a poll anyone can answer:**
- Each address gets one link, so it can answer once. Someone with two addresses can answer twice; the new-poll page says so.
- It stops at 200 responses (`app.max_open_poll_responses`, fixed in `polls.max_responses` when the poll is created). Submits to one poll take turns, so the cap can't be passed.
- Members see how many responses have arrived so far, on the shared link and on the response form. There is no number of links to show, and the report says the poll was open to anyone.
- The organiser sees the shared link and the count, never who asked for a link.
- The emails don't name the organiser, because strangers can ask for one.
- An organiser's open polls send at most 500 links a day (`app.member_emails_per_day`, counted in memory, apart from email lists).
- The 5-link minimum doesn't apply. The size gate (§3, rule 6) does.

**Showing separate links again (added 2027-01-02):** the links are stored encrypted under the poll's data key (`polls.links_ciphertext`) and deleted when the poll closes. The list always holds every link and never says which are used: the organiser knows who has each one, so that would show who has answered. Polls created before this can't show theirs. An organiser with an email list doesn't see members' own links, only the group link.

**Rules:**
- Asking again sends the **same** link, never a second one, so nobody can answer twice.
- The group page answers the same for listed and unlisted addresses. One address can ask 5 times an hour.
- Each address and its link are stored encrypted under the poll's data key (`poll_members`), and deleted when the poll closes. They are kept until then so the group link can resend. Nothing in them says whether the member has answered, and responses hold no reference to them.
- The organiser sees how many emails were sent and which addresses failed, but only after choosing "Email everyone". They never see who used the group link.
- The worker tries an email up to 5 times over about 30 minutes, then lists it as failed, with a retry button. "Sent" means the mail server accepted it; later bounces don't show.
- An organiser can add at most 500 addresses a day (`app.member_emails_per_day`).
- The response form says how the link was sent, that the address is deleted at closing, and that the email service sees both.

---

## 3. Anonymity model

**The promise (narrowed 2026-12-28):** Fairtake never records which link a response came from, and never shows an individual response to anyone, including the organiser. The residual risks are in §12.

**What it does not promise:** that nobody can work out a view from the report's counts. The organiser holds every link, and the app can't check who uses them. Someone who fills in several links with answers they know can subtract those from the counts and learn what the others think ("link stuffing", §12).

Even the organiser can't learn whether a given person answered; they only see how many did. An organiser who hands out links does know which link they gave to whom. That is unavoidable, so the guarantee must come from the server never connecting a link to a response.

**Rules, enforced in code and covered by tests:**
1. **Invites and responses are never linked.**
   - The `invites` and `responses` tables have no foreign key, shared id or shared value between them.
   - Submitting a response does two things in one transaction: it **deletes** the invite and inserts the response. Nothing records which invite produced which response.
   - **Why delete, not mark used (decided 2026-12-09):** Postgres stamps every row with the id of the transaction that wrote it (`xmin`), readable by anyone with SQL access. Marking the invite used in the same transaction as the insert would give both rows the same `xmin`, and one query would join every invite to its response. A deleted invite leaves nothing to join on. The cost: a used link and a mistyped or fake link look the same, so the page says "This link has already been used or isn't valid."
2. **No timing trail.**
   - Responses have no timestamp, and invites have no "used at" time.
   - Response ids are random UUIDs, not sequence numbers.
   - The pipeline gets responses in shuffled order.
   - **Responses are rewritten when the poll closes (decided 2026-12-09).** Each response's `xmin` would otherwise give its exact arrival order to anyone with SQL access. Closing rewrites all of the poll's responses in one transaction, so they share one `xmin` and the order is gone from SQL.
   - *Residual risk:* someone with direct access to the database files might infer insertion order from physical row order, and while a poll is open, from `xmin`. That is accepted for the MVP and listed in §12.
3. **Tokens are stored as hashes.**
   - A member link holds a random 128-bit token. The database stores only its SHA-256 hash.
   - The plain token exists only in the link itself. It is also stored encrypted until the poll closes: next to its address when it was emailed, or in the poll's list of links when the organiser hands them out (§2.1).
4. **No tracking.**
   - No IP addresses, user agents, analytics or third-party scripts.
   - Members get no cookie other than a CSRF cookie on the form. Organisers also get a session cookie (§9).
   - **Tokens never reach a log (decided 2026-12-09).** Member links carry the token in the URL path (`/r/<token>`), so the form works without JavaScript. The app's access logging is off for `/r/` routes, or a log filter rewrites them to `/r/[token]`; a test checks that no log line contains a token. Error reports and tracebacks redact the path the same way.
   - **Hosting logs:** before deploying, check whether the host or a proxy logs request paths. If those logs can't be turned off or filtered, switch member links to a URL fragment (`/r#<token>`, sent with the form by a few lines of JavaScript).
   - **Residual risk:** a logged copy of a link is worthless once used, because tokens are single-use. Only a link that is logged and still unused could be misused, and only by someone with log access who submits before the member does.
5. **The organiser sees counts only.** No organiser page or endpoint returns response text, labels or response ids. A test checks every organiser route against the stored response text.
6. **Very small polls get no views.** Changed 2026-12-30:
   - **A poll can't be created with fewer than 5 links or email addresses** (`app.min_links_per_poll`).
   - **A poll with 3 or more usable responses gets a full report, even when fewer than 5 people answer.** Low turnout is common, and a count alone is of no use to the group. Below 3, the pipeline's size gate (`too_few_responses`, `pipeline.min_respondents`) is honoured: the report shows the count only (pipeline §6.3).
   - **The cost:** with 3 or 4 respondents, the counts make views easier to guess. The response form tells members the rule before they answer.
   - It applies to responses received and again to usable responses. It was off (1) from 2026-12-10 to 2026-12-28, then 5 until 2026-12-30; reports made then keep what they showed.
   - It does not stop link stuffing (§12).
7. **Members see how many links were issued,** on the response form and on both report pages, so they can notice a poll with more links than the group has people. The number is fixed when the poll is created, so it says nothing about who has answered. A poll anyone can answer has no such number: members see the responses received so far instead (§2.1).

---

## 4. Encryption and data retention

- **Response text is encrypted in the app before it reaches the database.**
  - **Decided (2026-12-09):** envelope encryption.
  - Each poll gets a random 256-bit data key. The data key is stored encrypted under a master key from `.env` (`FAIRTAKE_MASTER_KEY`).
  - Each response is encrypted with AES-256-GCM using the poll's data key. The poll id and response id are bound to the ciphertext as associated data, so a ciphertext can't be moved to another poll unnoticed.
  - Library: `cryptography`.
- **Only the Analyse job decrypts.** No web route decrypts response text. Decrypted text lives in memory only while the pipeline runs (pipeline §4.1 persistence rule).
- **The LLM provider sees plaintext.** This is how the product works: the AI is the one trusted reader. The member form must say so plainly.
- **No LLM cache in production.**
  - The eval cache writes prompts and model output to disk, which would break the "no plaintext persistence" rule.
  - The app must start with `llm.cache_dir: null`, and must refuse to start in production if a cache directory is set.
- **Retention.**
  - **Decided (2026-12-09): 14 days, with early delete.** Encrypted responses are kept for 14 days after the first report is stored, so a logged re-run is still possible (pipeline §6.1).
  - On day 14 a daily cleanup job deletes the responses and the poll's data key (crypto-shredding). The report stays; it holds no response text.
  - **Backups are kept for at most 14 days (decided 2026-12-09).** A backup holds the poll's wrapped data key as well as its ciphertext, and the master key can still unwrap it, so shredding only makes the data unreadable once every backup taken before the shred has expired. With backups capped at 14 days, a shredded poll stays recoverable from a backup for at most 14 days after the shred, and never indefinitely. Deleted rows can also stay on the live Postgres disk and in its write-ahead log until they are reused; this is covered by the same limit and listed in §12.
  - **Early delete:** once a report exists, the organiser's poll page offers "Delete responses now". It is irreversible, asks for confirmation, and ends any chance of a re-run.
  - Every shred is recorded in `poll_events` (when, and whether it was automatic or early).
  - **The form tells members:** "Your response is encrypted, and deleted no later than 14 days after the report is made."
  - After a shred, the re-run button is gone and the report page can say "Responses deleted on <date>".
  - A poll that never gets analysed is shredded 14 days after it closes, so responses can't sit forever.

---

## 5. Data model (Postgres)

| Table | Columns | Notes |
|---|---|---|
| `polls` | `id` (uuid), `number` (per organiser, picks the colour), `question`, `sub_questions` (json, nullable), `status`, `closes_at` (nullable), `n_invited`, `wrapped_key`, `owner_id`, `group_token_hash` (nullable), `max_responses` (nullable), `links_ciphertext`, `links_nonce` (nullable), `emailed_all` (bool), `created_on` (date only), `demo_sample` (nullable, §14) | Status is one of draft, open, closed, analysing, analysed, failed |
| `organisers` | `id` (uuid), `email` (unique, lowercased), `created_on` (date only), `demo_expires_at` (nullable, §14) | Organisers only |
| `login_tokens` | `token_hash` (unique), `organiser_id`, `expires_at`, `used` (bool) | Magic-link tokens: single use, about 15 minutes |
| `sessions` | `id_hash`, `organiser_id`, `expires_at` | Signed-in sessions, about 30 days; deleting rows signs out everywhere |
| `invites` | `poll_id`, `token_hash` (unique) | Unused links only: a link's row is deleted when it is used (§3). No timestamps, no response reference |
| `poll_members` | `id`, `poll_id`, `address_hash` (keyed), `ciphertext`, `nonce`, `status`, `resend`, `attempts`, `next_try_at` (nullable) | A poll's email list (§2.1): each address with its link, encrypted. Status is one of waiting, queued, sent, failed. Deleted when the poll closes |
| `responses` | `id` (random uuid), `poll_id`, `ciphertext`, `nonce` | No timestamps, no invite reference |
| `reports` | `poll_id`, `run_index`, `report_json`, `rerun_reason` (nullable), `created_at` | Stores the cleaned report (§7.4) |
| `share_links` | `poll_id`, `token_hash`, `revoked` (bool) | Report link; can be revoked and replaced |
| `jobs` | `id` (uuid), `poll_id`, `status`, `stage` (nullable), `rerun_reason` (nullable), `error` (nullable), `created_at`, `started_at` (nullable), `finished_at` (nullable) | Analyse runs (§7). Status is one of queued, running, done, failed. `stage` shows progress. `error` holds an error type only, never response text |
| `poll_events` | `poll_id`, `event`, `detail`, `created_at` | Audit log: created, opened, closed, analysed, re-run with reason, shredded. Never holds response content. |
| `demo_usage` | `day`, `analyses` | Analyses started in the public demo each UTC day (§14) |

The response count is `SELECT count(*) FROM responses WHERE poll_id = …`. `n_invited` is the number of links issued.

---

## 6. Poll lifecycle

```
draft → open → closed → analysing → analysed
                            └──→ failed → (retry) analysing
```

- **Draft → open:** the organiser publishes the poll, and the member links start working.
- **Open → closed:** at `closes_at`, or manually. Links stop accepting responses: once `closes_at` has passed, submits are refused even before the status is updated. Closing rewrites the poll's responses in one transaction (§3) and deletes its unused invites and its email list.
- **Closed → analysing:** the organiser clicks Analyse. This needs at least one response; the pipeline handles the size gate itself.
- **Analyse runs once** (pipeline §6.1).
  - The first report is *the* report.
  - A re-run needs a written reason, which goes to `poll_events`. It keeps the earlier report and increments `run_index`; the report page then shows "analysis run 2".
  - The pipeline derives its seed from the poll id, so a re-run sees the same response order.
- **A failed run** (for example the LLM provider is down) is recorded as `failed`, with an error class but no response text, and can be retried. A retry is not a re-run, because no report was stored.

---

## 7. Pipeline integration

1. **A separate input path.**
   - `pipeline/loader.py` stays as it is: it reads `evalset/` only and refuses answer keys.
   - **Decided (2026-12-09):** the app builds a `PollInput` in memory in `app/analyse.py`, and never writes a poll file to disk. Writing a temporary poll file for the loader would put decrypted text on disk (pipeline §4.1).
2. **Building the input.**
   - Decrypt the poll's responses and order them by their random database id (built in step 3). That order carries no arrival order and is the same on every run, so a re-run sees the same input; the pipeline then shuffles with its seed.
   - Assign them ids `r01…rNN`. The mapping to database ids is never stored.
   - Pass the `question`, the `sub_questions`, and `n_invited` = the number of links issued.
   - `roster_names` is not used in the MVP (decided 2026-12-09), so Fairtake stores no member names.
3. **Running it.**
   - Call `run_analysis(poll, settings, client)` with the production config: no cache, and the production models. It makes three LLM calls (pipeline §16).
   - It runs as a background job, because it takes up to about a minute.
   - **Decided (2026-12-09):** a `jobs` row plus a worker process, not inside the web request. The worker claims a job with `SELECT … FOR UPDATE SKIP LOCKED`, so no two workers run the same job. FastAPI background tasks were rejected (a restart loses the job silently), and so was Redis (one more service, not needed at this scale).
4. **Storing the result.**
   - First, for each common-ground point, record which groups its respondents belong to and how many there are (§8.4, item 4).
   - Then store the report JSON **without** `response_ids` (in themes and in common-ground points), `response_groups`, `contested_ids`, `other_ids`, `not_addressed_ids` or `meta.excluded_ids`.
   - These are internal per-response fields (pipeline §5). Once the id mapping is gone they point nowhere, but they are still per-response data, so they aren't kept.
   - Keep the counts, the kinds, the robustness flags and the meta totals.
   - The pipeline's `trace` (pass outputs, evidence quotes) is discarded, never stored.
5. **Respecting the result.** A `too_few_responses` report shows the response count only.

---

## 8. Report pages (two layers)

Both layers are rendered by templates from the same stored report JSON. **No LLM is involved in rendering**, so the LLM never writes about counts.

### 8.1 Simple view (the default page at the report link)

- **The question,** as a heading, and "N members gave a view". If `n_invited` is known: "M links were issued; N usable responses came back". It counts links, not members, because the app can't tell who used a link (§3). The pipeline's own text headline (pipeline §4.9) keeps its wording; the app doesn't show it.
- **The result as counts,** from a fixed template (changed 2026-12-30, pipeline spec §27): the largest view and the next one, with counts and shares. Example: "Support is the largest view, with 20 of 35 respondents (57%). Next is Against, with 10 (29%)."
  - the majority level isn't stated here, only in the details view;
  - a close split says "No view is clearly ahead" and gives both counts; a tie says the views are level;
  - a call that isn't robust is never stated as settled. Example: "Support is the largest view, but a few responses were hard to classify, so it isn't clear whether this is a majority."
- **One bar per view,** in report order, with "X of Y". **Every view is shown, including those held by one or two people.**
- **One line per view on why people hold it.** This is the first sentence of the theme summary, or a `gist` field if one is added (§8.4). Views below `min_group` show their definition, as in the pipeline.
- **"Shared across views":** the common-ground points, each saying who shares it, for example "9 respondents who are against or in favour with conditions". Never worded as what most people agree on unless its groups make up a majority.
- **"N responses weren't counted (off-topic or no clear view)",** when there are any.
- **For a report whose responses were read once** (every new report): a note that an AI read each response once and its sorting wasn't double-checked, so a close result could change.
- **For polls with several sub-issues:** one block per sub-issue, each with its own result. Never one overall "winner".
- A link: "See full details and how this was counted".

### 8.2 Details view

- **Both denominators per sub-issue:** of all respondents, and of those who addressed it.
- **The majority level,** after the counts and worded as a label: "By Fairtake's cut-offs, this is a narrow majority, not a clear one." When responses were read once, it adds that a count near a cut-off could change the label.
- **The side-level call** (for, against, conditional, alternative) beside the stance-level call, also counts first.
- **Robustness:** settled or not, with the alternative outcomes (`alt_kinds`), and how many labels were contested. When responses were read once it says "Not checked", and the "Hard to classify" column is left out.
- **What the terms mean:** majority ≥ 60%, narrow majority above 50%, plurality = a lead of at least 10 points, no clear majority.
- **Excluded responses** by reason, and the contested-exclusion count.
- **Redaction, leak and privacy replacement counts.**
- **"How this report was made":** an AI sorts the responses once; on older two-pass reports, it read and labelled each response twice (following `meta.mode`); code does all the counting and majority calls; nobody saw individual responses.
- **"Analysis run N" and the re-run reason,** if `run_index` > 1.

### 8.3 Never shown, in either view

- Response text or quoted evidence.
- Response ids, per-response labels or per-response groups.
- Names, unit numbers or other identifying details. The pipeline's leakage check and privacy review enforce this before the report is stored.

### 8.4 Pipeline changes needed for the simple view

**Decided (2026-12-09):** items 1, 2 and 4 are in the MVP; item 3 is deferred. Item 4 was built in step 3 and item 1 in step 4. **Item 2 is deferred (decided 2026-12-09)** until its eval re-run (paid LLM calls) is approved: the report pages show the labels the pipeline writes today.

1. **Question text in the report output.** The report carries the poll's `question` (built in step 4); a report stored without it falls back to the poll's question. Code only.
2. **Short, plain stance labels (deferred).** Add a rule to Call 1's labels: about 5 words, in members' plain language, saying the position (for example "Only at entrances/car park" instead of "Support limited coverage"). The definitions stay as they are. Because the coding passes also see the labels, re-run the 5 eval polls once (about 30 calls) to check that labelling scores don't drop.
3. **One-line `gist` per theme (deferred).** The simple view uses the first sentence of each summary. Add a `gist` from Call 3 only if that reads badly on real reports; it would also need the leakage and privacy checks.
4. **Say who shares each common-ground point.** The existing rule already requires at least `MIN_GROUP` respondents across at least two different groups (pipeline §4.9), and stays. Before per-response ids are stripped (§7.4), code records each point's groups and respondent count, so the page can say who shares it. The heading is "Shared across views", not "What most agree on". Code only, no prompt change. **Built in step 3** (`app/analyse.py`), because it must happen before the ids are stripped: each stored point carries `n_respondents`, `groups` and `stance_ids`.

---

## 9. Organiser access

**Decided (2026-12-09): email magic-link sign-in** for organisers. Members never sign in; their single-use poll links are unchanged.

**Sign-in flow:**
1. The organiser enters their email on the sign-in page.
2. The app makes a random token, stores only its hash with a 15-minute expiry, and emails a sign-in link. The first sign-in creates the organiser; there is no separate sign-up and no password.
3. The link opens a page with a **Sign in** button. Only pressing it (a POST) uses the token, so email security scanners that open links automatically can't use it up.
4. The app checks the token (exists, unused, not expired), marks it used, and sets a session cookie (about 30 days).
5. Signed in, the organiser sees **My polls**: every poll they created, on any device where they have signed in.

**Rules:**
- Tokens are single-use, short-lived and stored only as hashes. Session ids are stored as hashes too.
- The session cookie is `HttpOnly`, `Secure`, `SameSite=Lax`. "Sign out everywhere" deletes all of the organiser's sessions and their unused sign-in links.
- No account discovery: the sign-in page always answers "If that address can sign in, we've sent a link."
- Rate limits per email and per IP address, held in memory only. IP addresses are never stored (§3).
- Every organiser route checks that the signed-in organiser owns the poll.
- The worker deletes an organiser's row once they have no polls, no live session and no unexpired sign-in link. Past sign-ins aren't recorded, so this covers addresses that never signed in and people who signed out without making a poll. Signing in again recreates the row.
- The privacy page says: Fairtake stores organisers' email addresses so they can sign in, and nothing that identifies members.

**Email sending:**
- Production: a transactional email service (for example Postmark, Resend or Amazon SES) or SMTP, set in `.env`, with SPF and DKIM set up for the sending domain.
- Development and demos: no email service. The app prints the sign-in link to the server console (`email.backend: console`), and refuses that setting in production.

**Later:** organisations or teams (several organisers per poll), and moving a poll to another organiser.

---

## 10. Stack and layout

**Decided (2026-12-09):**
- **Web:** FastAPI with server-rendered Jinja2 templates (autoescaped), plus HTMX for small live updates such as the response count and Analyse progress. The response form must work on mobile and without JavaScript.
- **Styling:** a deliberate visual design, not a bare default: Tailwind (built with its standalone CLI, so no Node.js app is needed) or hand-written CSS, with self-hosted fonts. No third-party scripts, fonts or CDNs. Report bars are drawn on the server as CSS or inline SVG, with no chart library.
- **Why not a JavaScript frontend now:** the hard parts (encryption, unlinkable invites, run-once, jobs) are on the server, the app has about 6 simple pages, and the response form should not depend on JavaScript. A richer frontend stays possible later (below).

**Migration-ready rules,** so a richer frontend (React islands on one page, or a separate frontend over JSON routes) only replaces templates:
1. **Route handlers stay thin.** All logic lives in service modules (`polls.py`, `responses.py`, `analyse.py`, `report_view.py`). A route calls a service and renders a template, so a later JSON route can call the same service.
2. **Pages are built from Pydantic view models.** For example, `report_view.py` turns a stored report into a `SimpleReportView`; the template only displays it. A JavaScript page can later receive the same model as JSON.
3. **No business logic in templates.** Counting, ordering and wording decisions (including the hedged result wording) happen in tested Python view models, never in Jinja.

**Also decided (2026-12-09):**
- **Database:** Postgres through SQLAlchemy 2, with Alembic migrations. **Tests run on Postgres only (decided 2026-12-09):** a Postgres started with Docker Compose locally, and a Postgres service container in CI. Testing on SQLite was dropped, because the tests that matter most (two submits racing for one link, and the worker claiming jobs with `SKIP LOCKED`) need Postgres's locking, and CI should check the database that is deployed. Database tests are skipped locally when no test database is set, and fail in CI. SQLite for the app itself was rejected too: weaker under concurrent submits and two writing processes (web and worker), and `CLAUDE.md` names Postgres.
- **Crypto:** `cryptography`, for AES-GCM.
- **Jobs:** a `jobs` table plus a worker process (`python -m app.worker`). No queue service for the MVP.

**Hosting (decided 2026-12-09):**
- **Now: local only, with Docker Compose** running the web app, the worker and Postgres. Email uses the console setting (§9), so no email provider is needed yet.
- **Later: a small VPS** (for example Hetzner or DigitalOcean) running the same Compose setup, with Caddy in front for HTTPS. Caddy is configured so request logs hold neither tokens nor IP addresses, which keeps §3 true end to end.
- **Before going live:** a domain and an email provider (SPF and DKIM); backups, kept for at most 14 days (§4), since they hold encrypted responses and wrapped data keys; a privacy notice and terms (what is stored, the 14-day deletion, responses sent to an AI provider); a check of where the server and the AI provider are located if members are in places with strict privacy laws; and the production checks from §4 (no LLM cache, no console email).
- Platform hosts (Fly.io, Render, Railway) are not planned, because their request logs usually can't be controlled; using one would mean moving member tokens to a URL fragment (§3). The public demo is the exception (§14).

**Layout:**

```
app/
  main.py          # FastAPI app, routes wiring, security headers
  settings.py      # app config (DB URL, master key from .env), production checks (no LLM cache)
  db.py, models.py # SQLAlchemy models (§5), Alembic migrations in app/migrations/
  crypto.py        # data keys, AES-GCM encrypt/decrypt
  tokens.py        # token generation and hashing
  auth.py          # magic-link sign-in, sessions, ownership checks
  email.py         # send emails (SMTP, or console in development)
  members.py       # email lists, group links, sending member links
  polls.py         # create, publish, close, lifecycle rules
  responses.py     # submit (mark invite used + insert response, one transaction)
  analyse.py       # build PollInput in memory, run pipeline, clean and store report
  worker.py        # runs analyse jobs, sends member emails
  report_view.py   # turn stored report JSON into simple/details view models
  templates/, static/
tests/app/         # app tests (§11)
```

**Security basics:**
- CSRF protection on every form.
- A response length limit of **1,000 characters** (decided 2026-12-09), checked on the server, with a character counter on the form that is not needed for the form to work. The longest eval-set response is 141 characters.
- Rate limiting on submit and on token lookup.
- Strict security headers: CSP with no third-party sources, `Referrer-Policy: no-referrer` so tokens don't leak through Referer headers, and HSTS when deployed.

---

## 11. Build order and acceptance criteria

The app is built as a thin end-to-end slice, then filled out:

1. **Data model and crypto.** Models, migrations, `crypto.py`, `tokens.py`. Tests:
   - the database holds no plaintext;
   - a ciphertext moved to another poll fails to decrypt;
   - tokens are stored only as hashes.
2. **Poll creation and the response form.** Create a poll and get links from the command line (`python -m app.cli create-poll`), without the dashboard UI yet. Then the form, submit, and "already used or not valid". Tests:
   - single use, including two submits at once;
   - no link between invites and responses: schema check, plus a check that submitting writes nothing correlatable (no invite row shares an `xmin` with a response, and responses share one `xmin` after closing);
   - no token reaches a log line;
   - closed polls reject responses;
   - length limit and CSRF.
3. **Analyse.** Job, worker, in-memory `PollInput`, cleaned report storage. Tests:
   - runs once, and a re-run needs a reason;
   - a stored report contains none of the stripped fields;
   - no cache in production;
   - `too_few_responses` is honoured.

   Use a fake LLM transport in tests.
4. **Report pages.** Simple and details views, and the §8.4 pipeline tweaks after approval. Tests:
   - every view appears;
   - the hedged wording survives;
   - the never-shown fields (§8.3) are absent from the HTML.
5. **Organiser sign-in and pages.** Magic-link sign-in, sessions, My polls, poll page (count only), close, Analyse, share link, shred. Tests:
   - no organiser route ever returns response text;
   - an organiser can't open or change another organiser's poll;
   - sign-in tokens are single-use, expire, and are only used by the POST, not by opening the link;
   - the sign-in page answers the same for known and unknown emails;
   - responses and the data key are gone after early delete and after day 14, and a re-run is then refused;
   - share links can be revoked.
6. **End-to-end check.** Run one eval poll through the app (its responses submitted through the form) and compare the stored report with the pipeline's own output for the same poll.

**MVP done when:**
- an organiser can run a real poll from creation to a shared report;
- all anonymity and encryption tests pass;
- the report pages show every view with exact counts and the correct hedged wording.

---

## 12. Known limits (accepted for the MVP)

- **At most 200 links per poll** (`app.max_links_per_poll`). The largest poll tested had 180 responses, and the grouping call reads them all at once.
- **The LLM provider sees response text.** This is disclosed on the form; there is no way around it while the AI reads responses.
- **Physical row order** in the database could hint at submission order to someone with database file access (§3.2). Responses carry no timestamps and the pipeline shuffles them, but this ordering isn't removed.
- **Postgres's own records keep traces for a while.**
  - While a poll is open, each response's transaction id (`xmin`) shows its arrival order to anyone with SQL access. Closing removes this (§3.2).
  - A used invite's row is deleted, but the dead row stays in the table file, stamped with the same transaction id as its response, until Postgres's cleanup (vacuum) reclaims the space.
  - The write-ahead log records the delete and the insert under one transaction id. WAL archives and file-level backups keep that link for as long as they are kept (at most 14 days, §4). Plain `pg_dump` backups don't.
  - None of this is visible through SQL after vacuum and closing; it needs the database files or file-level backups.
- **Someone watching the database live** while a member submits sees one invite disappear and one response appear at the same moment. No design avoids this; it needs live database access.
- **The organiser knows who received which link,** and can see the count change after handing one out. This shows that someone answered, never what they said.
- **While a poll with an email list is open,** someone with the server and its master key could see which addresses' links are used up, and with the raw database files or a backup might match an address to a response. This ends when the poll closes, except in backups (at most 14 days, §4).
- **Whoever controls an organiser's inbox can manage their polls,** as with any password reset. They still can't see responses.
- **A name the AI misses is not removed by code.** An AI call lists the people named in the responses; code then removes them before the report is written and blocks them in the finished text (pipeline §16, added 2026-12-28). If that call misses a name, only the writing instructions and Call 4's privacy review keep it out. On the 23 eval polls it missed none of 21 names. Descriptions that point to someone without naming them also rely on those two. An optional, encrypted member list can be added later for a guaranteed check on listed names (the pipeline already supports `roster_names`).
- **Shredding takes effect after backups expire.** For up to 14 days after a shred, a backup taken before it, together with the master key, can still decrypt that poll's responses. Deleted rows can also linger on the live Postgres disk and in its write-ahead log until the space is reused. The 14-day backup cap (§4) bounds this; it does not remove it.
- **Link stuffing.** An organiser can fill in links themselves with known answers, then work out the real members' views from the counts. No size gate stops this.
  - Showing the number of links lets members notice when there are more links than people. It doesn't expose an organiser who keeps a real member's link and uses it, because the total still looks right; that member would only notice that they never got a working link.
  - With an email list the organiser never sees the links, but still chooses the addresses. For a pilot, the group should agree on who runs the poll.
- **Counts can identify people in small or lopsided groups.** This is inherited from the pipeline, which reduces it with the size gate and the small-group rule (pipeline §12). It is strongest with 3 or 4 respondents, which get a full report since 2026-12-30 (§3).

---

## 13. Open decisions

1. ~~**Stack**~~ **Decided:** FastAPI + Jinja2 + HTMX + Postgres, built migration-ready (§10).
2. ~~**Organiser access**~~ **Decided:** email magic-link sign-in with a My polls dashboard (§9).
3. ~~**Keeping tokens out of logs**~~ **Decided:** token in the URL path, with app logs redacted; switch to a URL fragment if the host's logs can't be controlled (§3).
4. ~~**Retention**~~ **Decided:** shred 14 days after the report (or after closing, if never analysed), with an early-delete button (§4).
5. ~~**Hosting**~~ **Decided:** local with Docker Compose now; a small VPS later for a live demo (§10).
6. ~~**Roster names for scrubbing**~~ **Decided:** left out of the MVP; names are found by an AI call and removed by code (§7, §12). Can be added later as an optional, encrypted member list with no pipeline changes.
7. ~~**The §8.4 pipeline changes**~~ **Decided:** 1 (question text), 2 (plain labels) and 4 (who shares each common-ground point) in the MVP; 3 (`gist`) deferred (§8.4).
8. ~~**Encryption**~~ **Decided:** envelope encryption, a data key per poll wrapped by the master key, with the `cryptography` library (§4).
9. ~~**Pipeline input**~~ **Decided:** built in memory in `app/analyse.py`, never written to disk (§7).
10. ~~**Database**~~ **Decided:** Postgres with SQLAlchemy 2 and Alembic; tests also run on Postgres only (§10).
11. ~~**Jobs**~~ **Decided:** a `jobs` table plus a worker process, claimed with `SKIP LOCKED` (§5, §7).
12. ~~**Response length**~~ **Decided:** 1,000 characters (§10).
13. ~~**Backup retention**~~ **Decided:** at most 14 days, so a shredded poll stays readable from a backup for at most 14 days after the shred (§4, §12).
14. ~~**Who hands out the member links**~~ **Decided (2026-12-28):** the app can email them from the organiser's list, and a group link lets members ask for theirs; handing them out by hand stays possible (§2.1).

---

## 14. Public demo (decided 2027-01-02)

A way to show the working app to recruiters, on free hosting. On only when `FAIRTAKE_DEMO=true`; without it none of the routes below exist. Code: `app/demo.py`, `app/demo_web.py`, `app/demo_data/`. Limits: `app.demo` in `config.yaml`.

- **Workspaces.** One click on the front page makes an organiser row with no real address (`demo-…@demo.invalid`, `demo_expires_at` set), a session, and two sample polls. The worker deletes the row and everything under it after 24 hours, or at its next round if it wasn't running then.
- **Samples.** One has its report (fresh test, poll w2, run 1); the other (dev poll 3) is ready to analyse. They are copies in `app/demo_data`, so the app never reads an eval folder.
- **Made-up answers are shown, stored ones never are.** `/polls/{id}/sample` reads the sample file, not the database, and works only for a poll copied from a sample. §3.5 still holds for every other poll.
- **No sign-in and no emails.** `/signin` leads to the front page, and polls that need email addresses are refused. `prod` therefore allows `email_backend: console` in the demo.
- **Limits on AI cost:** analyses per workspace, and per day over all visitors. The daily count has its own table (`demo_usage`), so deleting a workspace can't lower it. Also limited: workspaces per visitor and in total, polls, and links per poll.
- **One process.** `python -m app.serve --migrate --with-worker` updates the database and runs the worker in a thread, for hosts with no free background workers.
- **Visitors behind the proxy** are told apart by the header named in `FAIRTAKE_CLIENT_IP_HEADER`. Render's docs don't say which header to trust; `CF-Connecting-IP` is used, and must be checked once it is live. The first entry of `X-Forwarded-For` can be faked. The daily limit doesn't depend on any of this.
- **The image** (`Dockerfile`, `.dockerignore`) holds only the app, pipeline and schema: no evaluation sets or answer keys.
- **Front page** (`front_page/`): a static page built from the finished sample with the app's own view model and styles. It asks `/healthz` until the demo is awake, for at most three minutes.
- **Hosting: Render and Neon (free), with a GitHub Pages front page.** Setup: `docs/hosting-the-demo.md`. §10 rules out Render for real polls because its logs may hold member links. That is accepted for the demo only, and its front page says so. Never run a real group's poll on it.
