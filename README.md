# Fairtake

Anonymous feedback consolidator for groups such as HOAs/strata committees, clubs and workplaces.

Members say what they think in their own words, through single-use links. Nobody, including the organiser, can read individual responses in the app: they are encrypted, read by an AI service, and deleted within 14 days of the report. When the poll closes, Fairtake produces a report with every view it found, how many people hold each one, whether there is a majority, and any common ground.

| Member's response form | Report |
|---|---|
| <img src="docs/images/response-form.png" alt="Response form with one text box and a privacy summary" width="400"> | <img src="docs/images/report.png" alt="Report showing five views with counts, and no majority" width="400"> |

*A made-up poll with 24 made-up responses, run through the app. The report is shown as it came out; since then, the pages have been redesigned and the result line has changed to lead with exact counts.*

## The idea

LLM summaries tend to under-represent minority views and misstate close splits. So in Fairtake the LLM only **reads, labels and writes**: it sorts every response into a view, then describes each view in a sentence or two. **Code does the rest**: it counts, applies fixed majority rules, orders the views, and blocks quoted text from reaching the report. A final AI review looks for identifying details.

```
responses → scrub contact details → group by view (LLM) → count + majority rules (code)
          → remove names (LLM + code) → write summaries (LLM) → leakage checks (code) → privacy review (LLM) → report
```

## Results

The version the app uses was tested on two sets of polls it had not been tuned on, three times per poll:

| | 12 unseen polls (695 responses) | 6 polls by another writer (250 responses) |
|---|---|---|
| Majority calls correct | 66 of 69 | 39 of 39 |
| Minority views found | all | all |
| Names or home numbers in reports | 0 | 0 |

**The simpler version was kept.** The first pipeline read every response in two independent passes and flagged results the passes disagreed on. It made fewer labelling mistakes, but on the 12 unseen polls it did not produce better results, so by a rule fixed before the test the app switched to one reading. The second set agreed, and the two-pass code was removed.

**Limits:**
- All responses are synthetic, and no person checked the labels. No real group has used Fairtake yet.
- A later test on 6 new polls got 14 of 21 majority calls right: a few misread answers can move a result across a cut-off. Reports now lead with exact counts and show the majority level as a label in the details, but the counts can be a few answers off too.
- The 3 wrong majority calls came with no specific warning. Reports only carry a general note that responses were read once.
- In a small poll, the counts can make someone's view easy to guess.

Full results, known gaps and the roadmap are in [STATUS.md](STATUS.md).

## Run it locally

You need Python 3.14, Docker, and an OpenAI API key (other providers can be set in [config.yaml](config.yaml)). The commands are for PowerShell.

1. Install the packages:

   ```powershell
   python -m venv .venv
   .venv\Scripts\activate
   python -m pip install -r requirements.txt
   ```

2. Create `.env` (gitignored), and make a key for encrypting responses:

   ```powershell
   Copy-Item .env.example .env
   python -c "import base64, os; print(base64.b64encode(os.urandom(32)).decode())"
   ```

   In `.env`, set `FAIRTAKE_MASTER_KEY` to the printed key and `OPENAI_API_KEY` to your own.

3. Start the database and create its tables:

   ```powershell
   docker compose up -d --wait db
   python -m alembic upgrade head
   ```

4. Start the web app:

   ```powershell
   python -m app.serve
   ```

5. In a second terminal, start the worker that runs the analysis:

   ```powershell
   .venv\Scripts\activate
   python -m app.worker
   ```

Then open http://127.0.0.1:8010/signin and enter any email address. No email is sent: the sign-in link is printed in the web app's terminal. Create a poll, answer through a few of its member links, close it, and choose **Analyse the responses**. An analysis makes 4 or 5 calls to the AI provider, which are billed to your key: about $0.002 for a poll of 40 responses, at the price on 2026-12-30.

When you create a poll with an email list, the worker sends the member links. With the default settings they are printed in the worker's terminal, not emailed.

To send real emails, set `email_backend: smtp` in `config.yaml` and the `FAIRTAKE_SMTP_*` values in `.env` (see `.env.example`). The mail server must support STARTTLS, usually on port 587.

## Tests and evaluation

```powershell
python -m pytest -q
```

The tests never call an LLM. The database tests need the database from step 3, and clear only the separate `fairtake_test` database.

```powershell
python -m eval.run_all --fresh-cache
```

This runs the evaluation on the five development polls and does call the LLM. The polls are in `evalset/polls/`; the answer keys are read only by the scorer, never by the pipeline.

## Where things are

| Path | What it holds |
|---|---|
| `app/` | Web app: organiser pages, member invites, response form, reports, encryption, worker |
| `pipeline/` | The analysis: grouping, counting, writing, checks |
| `schema/` | Report format |
| `eval/`, `baseline/` | Scoring, and the versions compared |
| `evalset/`, `evalset_unseen/`, `evalset_unseen2/` | Development polls and the two locked test sets |
| [Fairtake_app.md](Fairtake_app.md) | Web app spec |
| [Fairtake_pipelinev2.md](Fairtake_pipelinev2.md) | Pipeline spec |
