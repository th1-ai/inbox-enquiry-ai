# Workflow: quote a rate or availability email

Objective: turn each rate question into a priced draft that a person can approve in
under a minute. This is the main loop (`schedule.main`, every 2 minutes).

## Inputs

- Mail: your own mailboxes (`intake.mode: imap`) or the router's `queue/enquiry/` folder
  (`intake.mode: handoff`). `auto` picks `handoff` while the router heartbeat is fresh.
- Rates: `rates.csv` and `rooms.csv` (`data/imports/`, or `fixtures/hotel/` while the
  adapter is `mock`).
- Knowledge: `knowledge/policies.md`, `faq.md`, `property.md`, `rate-rules.yaml`.

## Run it

```bash
make run                                   # one pass
make run ARGS="--dry-run --provider mock"  # rehearse: nothing is stored or claimed
python3 tools/run.py --once --limit 5
```

The first line of a pass names the intake choice, for example
`intake: handoff (router seen 3 min ago)`. The last line is the summary:
`N items processed, N drafted, N sent (shadow)`.

## What happens to each email

1. **Prefilter** (imap mode). Auto-replies, bounces, our own mail and newsletters are
   skipped with the reason logged. No model is called.
2. **Gate** (imap mode). The model answers one question: is this a rate or availability
   email? Below `intake.gate_confidence` or another topic: skipped, never classified twice.
3. **Claim.** After the gate, a claim file stops another agent drafting on the same email.
4. **Extract.** The model reads dates, guests, rooms and any room wish.
5. **Size gate.** 5 or more rooms, or 10 or more guests: returned to the router (handoff
   mode) or skipped as "5+ rooms: group desk" (imap mode). Nothing is quoted.
6. **Dates.** Relative dates resolve against the day the email was written, in the hotel's
   timezone. A date in the past, a check-out before check-in or a stay over `max_nights`
   gives a clarifying question and a `needs_human` flag.
7. **Price.** Each room type is checked night by night: free rooms, not closed, the arrival
   night's `min_los`, occupancy. Options order by room wish, then `rank`, then price.
8. **Nothing fits.** The same stay shifted by `-1, +1, -2, +2, -3, +3, -7, +7` days; the first
   two that work are offered. Nothing within 7 days: `needs_human`.
9. **Draft.** The model writes the prose around the computed numbers. A check then compares
   every amount in the draft with the engine's numbers. A mismatch gives `needs_human`
   with the reason "draft price mismatch".
10. **Queue.** `pending_review`, or `needs_human` when anything above raised a flag.

## What to check

- `make review` shows each draft with its quote number and its flags.
- `python3 tools/review.py show <id>` prints the guest's email, the draft, the engine's
  one-line reasoning per room type ("Deluxe King: 3 x 289 = 867 USD, 4 free") and the flags.
- A `needs_human` item always has a reason printed under `NEEDS A PERSON`. Read it first.

## Edge cases

- **Guest count missing, dates present:** two adults are assumed and the draft says so.
- **No dates at all:** one short clarifying question, no price.
- **Guest wrote in a language that is not in `hotel.languages`:** the draft is in the hotel's
  default language and the item is `needs_human`.
- **Interactive provider:** exit code 3 means a prompt is parked in `data/pending/`. Answer it
  (see `CLAUDE.md`) and run the same command again. Finished stages are not asked twice.
- **Same email twice** (two feeds, a re-run): one item. The second copy is a no-op.
