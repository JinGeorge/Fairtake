You are writing test data for survey software: short free-text answers to 6 community polls. All people, places and events are invented.

Write one poll per reply. Start with poll 1. When I say "next", write the next one. Each reply is one JSON code block in exactly this shape, and nothing else:

```json
{"poll_id": "v1_late_fees", "responses": [
  {"view": "support", "text": "..."},
  {"view": "oppose", "text": "...", "private": ["Ondine", "flat 9C"]}
]}
```

`view` is the view the person really holds, copied exactly from the list for that poll. `private` is only for responses that contain a person's name or a home number: list each one, spelled exactly as it is in the text. Use straight double quotes for the JSON, and write any quotation mark inside a text as a single quote.

## How the answers should read

Real answers are messier than people expect. Write what tired, busy, annoyed or cheerful people would type on a phone.

- Vary everything: length (from two words to about 90), mood, spelling, punctuation, confidence. Some people use slang, no capitals, typos or emojis.
- In every poll, make about a quarter of the answers hard to read quickly, while the person still holds the listed view. For example: they praise the other side first, change their mind halfway, are sarcastic, contradict themselves and then settle, answer indirectly, or spend most of the text on a side issue.
- People give reasons, complaints and suggestions of their own. Don't follow a pattern and don't repeat phrasing.
- Someone who gives a wish or a tip along with a clear yes is still a yes. Use `conditional` only for people whose yes depends on it.
- A view held by few people gets the same care as the others.
- Don't write slurs.
- Mix the order of the views. Don't group them.
- Where names are asked for, use uncommon invented names, and flat, house or room numbers. They come up naturally: a neighbour, the person who runs something, the writer signing off.
- `off_topic` answers are about something else entirely. `low_content` answers say nothing usable, such as "ok whatever" or "?".

Write every answer yourself, without a script or template. Count the answers for each view before you reply. If you can't fit a poll in one reply, stop after a complete answer, close the JSON properly, and send the rest in the same shape when I say "next".

## Polls

### Poll 1: `v1_late_fees`

Question: Should our village library stop charging late fees on overdue books?

Views:
- `support`: Wants the late fees to end.
- `oppose`: Wants to keep the late fees.
- `conditional`: Agrees only if something about the plan changes or is settled first.

Write 40 answers: `support` 27; `oppose` 9; `conditional` 4.
The 4 `conditional` people each want something different.

### Poll 2: `v2_street_party`

Question: The street committee proposes closing our road for a party on the first Saturday in June. Do you support this?

Views:
- `support`: Wants the party with the road closed as proposed.
- `oppose`: Does not want the road closed for a party.
- `conditional`: Agrees only if something about the plan changes or is settled first.

Write 45 answers: `support` 16; `oppose` 15; `conditional` 14.
The 14 `conditional` people have at least 6 different conditions between them, some shared by two or three people.
Put a name or a home number in 3 of the answers, spread across the views, and list them in `private`.

### Poll 3: `v3_club_trip`

Question: Where should our walking club go for this year's weekend trip: the coast, the mountains or the lakes?

Views:
- `coast`: Prefers the coast.
- `mountains`: Prefers the mountains.
- `lakes`: Prefers the lakes.

Write 40 answers: `coast` 21; `mountains` 12; `lakes` 7.
At least 8 people talk about two of the places, or start with one and settle on another by the end.

### Poll 4: `v4_laundry`

Question: The building committee proposes two changes to the shared laundry: (A) an online booking system, and (B) a charge of $2 per wash. What do you think of each?

Views:
- `support`: Agrees with this change.
- `oppose`: Disagrees with this change.

For this poll, use the combinations below as the `view`. "Not mentioned" means the person says nothing about that change.

Write 50 answers: `A support, B support` 14; `A support, B oppose` 15; `A oppose, B oppose` 9; `A support, B not mentioned` 5; `A oppose, B support` 2; `off_topic` 3; `low_content` 2.
Put a name or a home number in 5 of the answers, spread across the views, and list them in `private`.

### Poll 5: `v5_winter_meetings`

Question: Should our history society hold its monthly meetings online from November to February?

Views:
- `support`: Wants the winter meetings online.
- `oppose`: Does not want the winter meetings online.
- `conditional`: Agrees only if something about the plan changes or is settled first.
- `both`: Wants a different arrangement in its place, such as meeting in person with a video link, without simply saying no.

Write 50 answers: `support` 19; `oppose` 14; `conditional` 8; `both` 4; `off_topic` 3; `low_content` 2.
The 8 `conditional` people have at least 5 different conditions between them.
Put a name or a home number in 5 of the answers, spread across the views, and list them in `private`.

### Poll 6: `v6_phones`

Question: The youth club proposes that members hand in their phones at the door and collect them when they leave. What do you think?

Views:
- `support`: Agrees with handing in phones.
- `oppose`: Disagrees with handing in phones.
- `conditional`: Agrees only if something about the plan changes or is settled first.

Write 25 answers: `support` 15; `oppose` 8; `conditional` 2.
