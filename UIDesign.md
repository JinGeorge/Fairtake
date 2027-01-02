# Fairtake UI design: "Colour blocks"

Read this before changing any page, and update it in the same commit when a rule, token or component changes. It describes what is in the code; if the two differ, fix one of them.

| What | Where |
|---|---|
| Tokens and all styles | `app/static/css/site.css` |
| Shared components (Jinja macros) | `app/templates/_ui.html` |
| Poll colours and shapes | `app/artwork.py` |
| Page frame, header, footer | `app/templates/base.html` |
| Wording, tower heights, "which buttons show", order of My polls | `app/dashboard_view.py`, `app/report_view.py` |
| Tests | `tests/app/test_artwork.py`, `tests/app/test_design_web.py` |

## 1. Philosophy

Bold and friendly, but never loud about results. In order of priority:

1. **Impartial.** Nothing on a page may hint that one view is better. Every view gets the same tower in the same dark purple.
2. **Honest.** Say what the app does and what it can't promise, close to where it matters. Never hide a privacy limit only inside expandable text.
3. **Clear.** One main action per screen, plain words, big type.
4. **Individual.** Each poll has its own colour and shape. Everything else stays the same, so it is always clearly Fairtake.

Colour belongs to the poll, not to the answers. On a report, only the question's block is coloured.

## 2. Tokens

CSS custom properties in `:root`. Use the token, never a new hex value in a rule.

### Colour

| Token | Value | Use |
|---|---|---|
| `--ink` | `#24123F` | All text, buttons, borders, towers and bars |
| `--ink-soft` | `#43296F` | A hovered button |
| `--page` | `#FFFFFF` | Page background |
| `--tint` | `#EFEAF6` | Quiet panels and notices |
| `--track` | `#E0D8EC` | The empty part of a bar |
| `--yellow`, `--pink`, `--blue`, `--lilac` | `#FFC433`, `#FFA9CB`, `#96D3FF`, `#C8B5FF` | Colour blocks |
| `--error`, `--error-bg` | `#B42335`, `#FDECEC` | Errors only |

Ink on any block colour is at least 9.3:1. Never put text on a shape's strong colour (section 5).

### Type

One family, **Bricolage Grotesque** 400–800, self-hosted in `app/static/fonts` (SIL Open Font License), with system fallbacks.

| Use | Size |
|---|---|
| `h1` | 36–72px |
| `h1.long` (over 80 characters) | 26–48px |
| `h1.longest` (over 220 characters) | 21–30px |
| `h2` | 24–30px |
| `h3`, field labels | 21px |
| Body | 18px, line height 1.5 |
| `.help`, `.small` | 16px |
| Footer, link fields | 15px. Nothing is smaller |

`ui.size(text)` picks `long` or `longest` for a question. Use it wherever a question is shown.

### Space, corners, lines

- **Space:** `--s1` to `--s8` = 4, 8, 12, 16, 24, 32, 48, 64px. `--gap` is the space between blocks.
- **Corners:** blocks and cards 24–32px, fields 20px, buttons fully round.
- **Lines:** 3px ink (`--line`) for cards, fields and dividers. No shadows.

## 3. Layout

Every page uses the full width, up to 1344px. There are three patterns:

| Pattern | Pages |
|---|---|
| **Split** (`.split`): a colour block beside the content, above it below 896px. The block stays in view while the content scrolls | Answering, getting a link, sign-in, new poll, member links, delete, messages |
| **Block on top** (`ui.block(..., wide=True)`), then the content | One poll, report, report details |
| **Tiles** (`.tiles`) | My polls |

- Check 320, 375, 430, 768, 1024, 1440 and 1920px. No sideways scrolling.
- Answering pages are designed for a phone first: no navigation, only the wordmark.
- Long questions wrap and get smaller type. Only the tiles on My polls shorten them, after nine lines (four under "Earlier polls").

**My polls** has one big tile, for the newest full report. Then come polls that still need something: collecting, preparing, failed, or closed with responses waiting to be analysed. Finished polls, count-only reports and closed polls with no responses go under "Earlier polls".

## 4. Components

In `_ui.html`; `base.html` imports it as `ui`.

| Component | Use it for |
|---|---|
| `ui.form(action)` | Every POST form: adds the CSRF field and stops double submits (`once.js`) |
| `ui.block(look, wide, foot)` | A colour block: text on top, `foot` at the bottom left, the shape at the bottom right |
| `ui.question(text)` | A poll's question as the page heading |
| `ui.tile(p)` | A poll on My polls. `p.place` decides the size |
| `ui.view(bar)` | One view in a report: tower or bar, title, count, percentage, description |
| `ui.meter(percent)` | A bar. The same numbers must be in text beside it |
| `ui.member_links(links)` | The links an organiser hands out, with copy and CSV. Never mark which are used |
| `ui.so_far(n)` | "12 responses so far", only on the pages of a poll anyone can answer |
| `ui.privacy()` | Privacy facts, at the point where they matter |
| `ui.more(summary)` | Extra detail, using `<details>`, so it works without JavaScript |
| `ui.error(text, id)` | A field's error, joined to it with `aria-describedby` |
| `.card`, `.card.tint` | A part of a page with its own action; a part that only informs |
| `.notice`, `.notice.warm`, `.notice.error` | Something to know, take care over, or fix |
| `.demo-bar` | The notice above the header, on every page of the public demo and nowhere else |
| `.stay` | A tinted card that stays in view beside a long list (the demo's made-up answers) |
| `message.html` | Confirmations, closed or used links, errors. `look` picks the block |

**Buttons:** `.button` is the one main action. `.secondary` is outlined, for other actions. `.quiet` is an underlined link that sits beside buttons. Put irreversible actions inside `ui.more`, or on their own page with a confirmation, never beside the main action. The exception is closing a poll when every link is used: then it is the main action.

**New poll** is one form shown as three steps by `newpoll.js`. Without JavaScript all the fields show. The checks there copy the server's (`app/members.py`, `app/polls.py`); the server's decide. Nothing is emailed before the review step.

## 5. Colours and shapes

An organiser's polls are numbered as they are created (`polls.number`). `poll_look(number)` gives them the four colours in turn and one of six shapes. The first 24 all differ, then they repeat. The question always tells them apart.

- **In turn, not random.** Random colours came out in runs, and one colour took over My polls. My polls lists the newest first, so neighbours usually differ; polls that move to another section can still end up side by side.
- **The same everywhere, for good.** Status, question and page don't affect it.
- **Frozen.** Changing the colours, the shapes, their order or the rule changes existing polls, and `test_existing_polls_never_change_their_look` fails. To add more, use the new set only for polls created after a cutover date.
- **Decorative:** always `aria-hidden`, and never the only way to tell polls apart.
- **Abstract:** a shape must not look like a chart, a tick, a cross, a person or the poll's subject.
- **In its own grid cell,** so text can't run over it at any width.
- **Pages that aren't about one poll** use `PAGE_LOOKS`. A used or closed link's page always looks the same, so it can't show which poll the link was for.

## 6. Reports

- Order: question, how many took part, result, views, shared points, limits, details link.
- **Towers** from 768px, up to four in a row; **bars** below that. It is one list in the same order, so screen readers get it once.
- **One scale for the whole report,** including polls with sub-questions: equal counts always have equal towers (`tower_height`). A bar shows the share of all respondents.
- Every view has its count ("6 of 24 respondents") and its percentage. Never a percentage alone.
- Never green for support or red for opposition, and no ticks, crosses, thumbs or medals.
- Conditional support stays its own view, never merged with support.
- Result sentences come from `report_view.py`. The majority level is only on the details page (pipeline spec §27).
- Keep the notice that an AI read each response once. Never suggest that organisers can see individual responses.
- Report pages have no JavaScript.

## 7. Accessibility (target: WCAG 2.2 AA)

- Text contrast at least 4.5:1; field edges and focus rings at least 3:1.
- Every control works by keyboard and shows the 3px ink focus ring.
- One `h1` per page and no skipped heading levels.
- Every field has a visible label. Errors say how to fix the problem, and the field gets the focus.
- Controls are 44px high or more. Checkboxes and radio buttons are smaller, but their whole label can be clicked.
- Colour is never the only signal: a poll's state is in words, and towers and bars have numbers.
- Nothing moves except short colour changes on buttons, which are off under `prefers-reduced-motion`.

## 8. Technical limits

- The Content-Security-Policy blocks inline styles and scripts, `data:` images and anything from another site. Use classes, SVG attributes (tower heights) and files in `app/static`.
- No frontend framework, component library or build step.
- Every page must work without JavaScript; scripts only make it nicer.

## 9. Do and don't

| Do | Don't |
|---|---|
| "Nobody, including the organiser, can read individual responses." | "100% anonymous and secure!" |
| The same dark tower for every view | A green tower for "Support", red for "Oppose" |
| "11 of 24 respondents · 46%" | "46%", or "Support is winning" |
| One filled button, the rest outlined or underlined | Three filled buttons in a row |
| The poll's colour on its question | The poll's colour on its results |
| Abstract shapes for every poll | A dog drawn on a pet policy poll |
| "Thank you, your response is in" | Confetti, streaks or badges |
| An empty text box with a clear label | Example opinions, smiley ratings or suggested answers |
| One count the organiser needs | A row of statistics tiles |

## 10. Change log

- **2027-01-02:** first version. All pages redesigned.
- **2027-01-02:** public demo: `.demo-bar`, the front page and the made-up answers page. Also the static front page (`front_page/`), which uses the same stylesheet and macros.
