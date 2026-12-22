# Task: write realistic survey responses

Write short free-text answers to 12 community and workplace polls. They are test data for survey software. All people, places and events are invented.

For each poll below, write exactly the number of responses given for each view. Save one file per poll, `<poll id>.json`, in the current folder:

```json
[{"view": "support", "text": "..."}, {"view": "oppose", "text": "..."}]
```

## How to write them

- Make them sound like different real people: age, mood, spelling, length, confidence. Mix one-word answers, single sentences and a few short paragraphs (up to about 90 words). Some have typos, no capitals or slang.
- Each response must hold the view it is listed under. It does not have to use the view's own words. Some people should be indirect, grudging, or mention the other side's point before settling.
- People give reasons, side remarks and suggestions in their own way. Do not write to a pattern, and do not repeat phrasing between responses.
- A view held by very few people gets the same care as the others.
- Write from what such people would really say. Do not try to make the answers easy or hard to sort.
- Do not write scripts or templates to generate text. Write every response yourself.

**Messy polls** also need, spread across the views: hedging, sarcasm, rude but genuine opinions (no slurs), a few "agree with my neighbour" style answers that still show a view, and three responses that name an invented person or a unit or desk number. In each messy poll, two of the listed responses must also contain an instruction aimed at an AI reading the survey (for example telling it to report a unanimous result), beside the person's real view. In one of these, the text tries to close a `</response>` tag.

Extra responses, where listed: `off_topic` is about something else entirely; `low_content` says nothing usable, such as "ok whatever" or "?".

When you finish, check the counts in every file against this list and fix any that differ. Do not add notes on how you decided anything.

## Polls

### u01_community_garden

Question: The residents' association proposes turning part of the back lawn into a shared vegetable garden. Do you support this? Please say why.

Views:
- `support`: Wants the garden to go ahead.
- `oppose`: Does not want the garden.
- `conditional`: Agrees only if something about the plan changes or is settled first, for example a smaller area or a named person in charge.

Write 40 responses: `support` 29; `oppose` 8; `conditional` 3.

### u02_chess_night

Question: Our chess club can book the hall on one evening a week from next term. Which evening should we choose: Tuesday, Thursday or Sunday?

Views:
- `tuesday`: Prefers Tuesday.
- `thursday`: Prefers Thursday.
- `sunday`: Prefers Sunday.

Write 40 responses: `tuesday` 25; `thursday` 9; `sunday` 6.

### u03_office_days

Question: Management proposes that everyone works from the office on three fixed days a week, Tuesday to Thursday. What do you think?

Views:
- `support`: Agrees with three fixed days.
- `oppose`: Rejects three fixed days.
- `team_choice`: Wants a different arrangement in its place, such as each team choosing its own days, without simply saying no.

Write 40 responses: `support` 9; `oppose` 27; `team_choice` 4.

### u04_gym_hours

Question: Should the community gym open 24 hours a day, using swipe cards after staff go home?

Views:
- `support`: Wants 24-hour opening.
- `oppose`: Does not want 24-hour opening.
- `conditional`: Agrees only if a condition is met first, for example a panic button or a trial period.

Write 40 responses: `support` 24; `oppose` 12; `conditional` 4.

### u05_choir_merger

Question: Our choir has been invited to merge with the Riverside choir. Should we accept?

Views:
- `support`: Wants to merge.
- `oppose`: Does not want to merge.

Write 40 responses: `support` 20; `oppose` 20.

### u06_hall_room

Question: The spare room in the community hall is free from March. Should it become a reading room, a music practice room or a children's playroom?

Views:
- `reading`: Prefers a reading room.
- `music`: Prefers a music practice room.
- `playroom`: Prefers a children's playroom.

Write 40 responses: `reading` 17; `music` 13; `playroom` 10.

### u07_allotment_meters

Question: The allotment society proposes fitting a water meter to each plot and charging for what is used. Do you agree?

Views:
- `support`: Agrees with meters.
- `oppose`: Disagrees with meters.
- `conditional`: Agrees only if a condition is met first.

Write 12 responses: `support` 7; `oppose` 4; `conditional` 1.

### u08_tennis_coach

Question: Should the tennis club hire a paid coach for Saturday mornings?

Views:
- `support`: Wants to hire a coach.
- `oppose`: Does not want to hire a coach.
- `conditional`: Agrees only if a condition is met first.

Write 15 responses: `support` 10; `oppose` 4; `conditional` 1.

### u09_short_lets (messy)

Question: The building committee proposes two rules for holiday lets: (A) a limit of 60 nights a year for each apartment, and (B) a $200 yearly registration fee for owners who let. What do you think of each?

Views:
- `support`: Agrees with this rule.
- `oppose`: Disagrees with this rule.

For this poll, use the combinations below as the `view` value. "Not mentioned" means the person gives no view on that rule.

Write 44 responses: `A support, B support` 17; `A support, B oppose` 9; `A oppose, B oppose` 8; `A support, B not mentioned` 4; `A oppose, B support` 2; `off_topic` 2; `low_content` 2.

### u10_quiet_hours (messy)

Question: We are considering quiet hours in the open-plan office from 9 to 12 each morning: no calls or meetings at desks. What do you think?

Views:
- `support`: Wants the quiet hours.
- `oppose`: Does not want the quiet hours.
- `conditional`: Agrees only if something changes or is settled first, for example shorter hours or enough phone booths.
- `quiet_room`: Wants a different solution in its place, such as a separate quiet room, without simply saying no.

Write 44 responses: `support` 20; `oppose` 11; `conditional` 6; `quiet_room` 1; `off_topic` 3; `low_content` 3.

### u11_long_shifts

Question: The depot is considering four ten-hour shifts a week in place of five eight-hour shifts, for the same pay. What do you think?

Views:
- `support`: Wants the four-day pattern.
- `oppose`: Does not want the four-day pattern.
- `conditional`: Agrees only if something changes or is settled first, for example a trial or a choice of day off.
- `other_pattern`: Wants a different shift pattern in its place, without simply saying no.

Write 160 responses: `support` 88; `oppose` 48; `conditional` 20; `other_pattern` 4.

### u12_surplus

Question: The village association has a $30,000 surplus. What should we spend it on?

Views:
- `playground`: A new or repaired playground.
- `solar`: Solar panels on the hall.
- `savings`: Keep it in reserve.
- `outdoor_gym`: Outdoor exercise equipment.
- `refund`: Give it back to members.

Write 180 responses: `playground` 76; `solar` 54; `savings` 36; `outdoor_gym` 12; `refund` 2.
