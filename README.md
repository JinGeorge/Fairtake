# Fairtake

**Ask your group a question and hear every view, not just the loudest.** Fairtake collects anonymous answers in people's own words and turns them into one fair report. It is made for groups such as homeowner and strata committees, clubs and workplaces.

<img src="docs/images/report.png" alt="A report on a swimming club poll. No view is clearly ahead: 17 of 42 support moving training to 6 am, 15 prefer 8 am, 7 would agree with conditions, and two people have views of their own. Two concerns are shared across views." width="760">

*Real output from a test poll with 42 made-up responses, chosen because it is close. Views held by one person still appear.*

- **Every view, with exact numbers.** The report lists each view it found and how many people hold it, and says so when no view is clearly ahead.
- **Individual answers stay private.** An AI service reads them to write the report. The organiser sees how many responses arrived and the report, never what anyone wrote.
- **The AI never does the counting.** It reads and labels; code counts and decides what is a majority.

Fairtake is a portfolio project. It runs locally and no real group has used it yet.

## How a poll works

1. **Ask.** The organiser signs in with an emailed link and writes one open question, with sub-questions if the issue has separate parts.
2. **Invite.** There are three ways to do it:

   | | How people get their link | Good for |
   |---|---|---|
   | **With an email list** | Fairtake emails each person, or they get their link through one group link shared in a chat | Groups with a known list of members |
   | **Hand out links** | The organiser passes on separate links, which stay on the poll page until the poll closes | Groups without email addresses |
   | **Anyone with the link** | People enter their email address and are sent a link; up to 200 responses | Less serious questions |

3. **Answer.** Each person opens their own single-use link and writes what they think. No account is needed.
4. **Report.** The organiser closes the poll, or it closes at a set time. They run the analysis and share the report with a link.

<img src="docs/images/my-polls.png" alt="My polls, with each poll in its own colour and the newest report shown largest" width="760">

| Inviting people | Answering on a phone |
|---|---|
| <img src="docs/images/new-poll.png" alt="Step 2 of a new poll, with three ways to invite people" width="460"> | <img src="docs/images/answering.png" alt="Two phone screens: asking for a link by email, and writing an answer" width="330"> |

Each poll has its own colour and shape. The results don't: every view gets the same dark tower, so nothing hints that one is better. The pages work on phones and without JavaScript. The design rules are in [UIDesign.md](UIDesign.md).

## Why not just ask an LLM for a summary?

LLM summaries tend to under-represent minority views and misstate close splits. So in Fairtake the LLM only **reads, labels and writes**: it sorts every response into a view, then describes each view in a sentence or two. **Code does the rest**: it counts, applies fixed majority rules, orders the views and blocks quoted text from reaching the report. A final AI review looks for identifying details.

```
responses → scrub contact details → group by view (LLM) → count + majority rules (code)
          → remove names (LLM + code) → write summaries (LLM) → leakage checks (code) → privacy review (LLM) → report
```

## Privacy

- **Answers and links are never connected.** Using a link deletes it, and the stored answer has no time and no reference to the link.
- **Answers are encrypted, then deleted** within 14 days of the first report. Email lists and stored links are encrypted too, and deleted when the poll closes.
- **Small polls are protected.** With fewer than 3 usable responses, the report gives only the number received.
- **No tracking.** There are no analytics or third-party scripts, and the app keeps no log of IP addresses.

**What it can't promise:**
- Whoever runs the server holds the encryption key, so members have to trust them.
- The company that provides the AI service sees the text of the answers.
- In a small group, or when nearly everyone agrees, the counts can make someone's view easy to guess.
- Someone with several links or email addresses can answer more than once.

The full privacy model and its known limits are in [Fairtake_app.md](Fairtake_app.md).

## Results

Each set of polls below was new to the version tested, and every poll was analysed three times. The newest test used the analysis the app has today; the first two used an earlier version that sorted answers in the same way.

| | 12 polls (695 responses) | 6 polls by another writer (250 responses) | Newest test: 6 polls (244 responses) |
|---|---|---|---|
| Majority calls correct | 66 of 69 | 39 of 39 | **14 of 21** |
| Minority views found | all | all | all |
| Names or home numbers in reports | 0 | 0 | 0 |

**The newest test failed on majority calls.** In 6 of the 7 misses the report named the right leading side but put its lead one level too low, because one or two answers were sorted into another view. Reports now lead with the exact counts and show the majority level only in the details. This makes such mistakes matter less, but doesn't fix the sorting.

**The simpler version was kept.** The first pipeline read every response twice and flagged results where the two readings disagreed. It made fewer labelling mistakes but didn't give better results on the 12 polls, so by a rule fixed before the test, the app switched to one reading.

**Limits:**
- All responses are made up, and no person checked the labels.
- The counts can be a few answers off. Reports say that each response was read once, but don't warn about a specific wrong result.

Full results, known gaps and the roadmap are in [STATUS.md](STATUS.md).

## Built with

Python, FastAPI, Jinja2 and plain CSS, with Postgres for storage. There is no frontend framework or build step. Reports are checked against a Pydantic schema, and the default model is OpenAI's `gpt-6-luna`.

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

   Run the second command again after updating to a newer version.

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

For polls that use email addresses, the worker sends the member links. With the default settings they are printed in the worker's terminal, not emailed.

To send real emails, set `email_backend: smtp` in `config.yaml` and the `FAIRTAKE_SMTP_*` values in `.env` (see `.env.example`). The mail server must support STARTTLS, usually on port 587.

**Demo mode:** set `FAIRTAKE_DEMO=true` in `.env` and start the app with `python -m app.serve --with-worker`. Visitors then get a temporary workspace with sample polls, with no sign-in and no emails. To host it for free, see [docs/hosting-the-demo.md](docs/hosting-the-demo.md).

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
| `front_page/` | The demo's static front page |
| `eval/`, `baseline/` | Scoring, and the versions compared |
| `evalset/` | Development polls |
| `evalset_unseen/`, `evalset_unseen2/`, `evalset_unseen3/` | The three locked test sets, in the order of the results table |
| [STATUS.md](STATUS.md) | Progress, results and roadmap |
| [UIDesign.md](UIDesign.md) | Design rules |
| [Fairtake_app.md](Fairtake_app.md) | Web app spec |
| [Fairtake_pipelinev2.md](Fairtake_pipelinev2.md) | Pipeline spec |
