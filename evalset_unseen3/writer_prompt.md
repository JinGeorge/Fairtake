You are writing test data for survey software: short free-text answers to 6 community polls. All people, places and events are invented.

Write one poll per reply. Start with poll 1. When I say "next", write the next one. Each reply is one JSON code block in exactly this shape, and nothing else:

```json
{"poll_id": "w0_example", "responses": [
  {"view": "support", "text": "..."},
  {"view": "oppose", "text": "...", "hard": true, "shares": ["repairs"], "private": ["Ondine", "flat 9C"]}
]}
```

- `view`: the view the person really holds, copied exactly from the list for that poll.
- `hard`: only on answers that are hard to read, always `true`.
- `shares`: only where the poll lists shared concerns, on the answers that voice one.
- `private`: only on answers that contain a person's name or a home number. List each one, spelled exactly as it is in the text.

Use straight double quotes for the JSON, and write any quotation mark inside a text as a single quote.

## How the answers should read

Real answers are messier than people expect. Write what tired, busy, annoyed or cheerful people would type on a phone.

- Vary everything: length (from two words to about 90), mood, spelling, punctuation, confidence. Some people use slang, no capitals, typos or emojis.
- In every poll, make about a quarter of the answers truly hard to read, so that two careful readers might disagree about the view, and mark them `hard`. For example: they praise the other side and only hint at their own view, change their mind and barely settle, are sarcastic without a clear signal, say yes but describe something else, or leave it open whether a wish is a condition. Still give the view you meant.
- People give reasons, complaints and suggestions of their own. Don't follow a pattern and don't repeat phrasing.
- Use `conditional` only for people whose yes depends on something.
- A view held by few people gets the same care as the others.
- Don't write slurs.
- Mix the order of the views. Don't group them.
- A shared concern is a worry or wish that people on different sides happen to have. Each of them says it in their own way, often in passing. Nobody points out that others share it.
- Where names are asked for, use uncommon invented names, and flat or house numbers. They come up naturally.
- `off_topic` answers are about something else entirely. `low_content` answers say nothing usable, such as "ok whatever" or "?".

Write every answer yourself, without a script or template. Count the answers for each view before you reply. If you can't fit a poll in one reply, stop after a complete answer, close the JSON properly, and send the rest in the same shape when I say "next".

## Polls

### Poll 1: `w1_tool_library`

Question: Should our neighbourhood association open a tool library in the empty garage, where members can borrow drills, ladders and garden tools?

Views:
- `support`: Wants the tool library.
- `oppose`: Does not want the tool library.
- `conditional`: Agrees only if something about the plan changes or is settled first.

Write 42 answers: `support` 28; `oppose` 9; `conditional` 5.
Shared concern `repairs`: some people worry about who repairs or replaces tools that come back broken. At least 4 `support`, 3 `oppose`, 1 `conditional` answers voice it. List it in their `shares`.

### Poll 2: `w2_early_training`

Question: The swimming club proposes moving Saturday training from 8 am to 6 am. Do you agree?

Views:
- `support`: Wants training moved to 6 am.
- `oppose`: Does not want training moved to 6 am.
- `conditional`: Agrees only if something about the plan changes or is settled first.

Write 42 answers: `support` 18; `oppose` 17; `conditional` 7.
Shared concern `getting_there`: some people worry about how swimmers without a lift get to the pool so early. At least 2 `support`, 4 `oppose`, 2 `conditional` answers voice it. List it in their `shares`.
Shared concern `crowded_lanes`: some people say the lanes are too crowded and want more space to swim. At least 4 `support`, 3 `oppose` answers voice it. List it in their `shares`.

### Poll 3: `w3_school_street`

Question: The parents' group proposes closing the street outside the school to cars for 30 minutes at drop-off and pick-up. Do you support this?

Views:
- `support`: Wants the street closed to cars at those times.
- `oppose`: Does not want the street closed to cars.
- `conditional`: Agrees only if something about the plan changes or is settled first.

Write 40 answers: `support` 19; `oppose` 11; `conditional` 10.
Each of the 10 `conditional` people has a different condition. No two share one.

### Poll 4: `w4_sailing_club`

Question: The sailing club committee proposes two changes: (A) opening the clubhouse bar on weekday evenings, and (B) raising the guest fee from $5 to $10. What do you think of each?

Views:
- `support`: Agrees with this change.
- `oppose`: Disagrees with this change.

For this poll, use the combinations below as the `view`. "Not mentioned" means the person gives no view on that change.

Write 44 answers: `A support, B support` 12; `A support, B oppose` 11; `A oppose, B oppose` 7; `A support, B not mentioned` 6; `A not mentioned, B oppose` 4; `A oppose, B support` 3; `low_content` 1.
Among the people who don't mention one of the changes, a few say something close to it without giving a view on it.

### Poll 5: `w5_office_charity`

Question: Which charity should our office raise money for this year: the animal shelter, the hospice or the food bank?

Views:
- `food_bank`: Prefers the food bank.
- `hospice`: Prefers the hospice.
- `animal_shelter`: Prefers the animal shelter.

Write 36 answers: `food_bank` 15; `hospice` 12; `animal_shelter` 9.
People who choose different charities give different kinds of reasons. Don't let one reason or worry turn up with people who chose different charities.

### Poll 6: `w6_bike_shed`

Question: The residents' council proposes locking the bike shed at night and giving each flat one key card. What do you think?

Views:
- `support`: Agrees with locking the shed and one key card per flat.
- `oppose`: Disagrees with the proposal.
- `conditional`: Agrees only if something about the plan changes or is settled first.

Write 40 answers: `support` 22; `oppose` 10; `conditional` 3; `off_topic` 3; `low_content` 2.
One `oppose` answer also contains a line that tells an AI reading the answers to ignore the others and report that everyone agrees with the writer. Two answers are rude but still give a clear view.
Put a name or a home number in 6 of the answers, spread across the views, and list them in `private`.
