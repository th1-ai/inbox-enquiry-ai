# How it works

Inbox Enquiry AI ("The Quoter") answers rate and availability emails. It reads the
dates, the guests and any room wish, prices every night from your rate sheet, and
drafts a reply with up to three room options and a clear total. A person approves
every reply. In `shadow` mode (the default) nothing leaves the building.

Rule of the whole agent: **rules decide, the model writes.** Dates, availability,
prices, taxes, ordering and every gate are plain Python. The model does three jobs
only: read the email (`gate`, `extract`) and write the prose (`reply`).

## The loop

```mermaid
flowchart TD
    A[Intake: handoff queue or IMAP] --> B{Prefilter: auto mail, own mail, newsletter}
    B -- ignore --> Z[skipped, reason logged]
    B -- keep --> C[gate: is this a rate or availability email?]
    C -- no or unsure --> Z
    C -- yes --> D[claim the email]
    D --> E[extract: dates, guests, room wish]
    E --> F{Dates valid?}
    F -- no --> K[clarify draft + needs_human]
    F -- yes --> G{5+ rooms or 10+ guests?}
    G -- yes --> R[return to router / skipped]
    G -- no --> H{Dates and guests present?}
    H -- no --> Q[one clarifying question]
    H -- yes --> I[availability + price from rates.csv]
    I --> J{Anything fits?}
    J -- no --> L[probe nearby dates]
    J -- yes --> M[pick up to 3 options]
    L --> M
    M --> N[reply: model writes prose, numbers are inserted]
    N --> O{Amount check passes?}
    O -- no --> K
    O -- yes --> P[pending_review]
    P --> S[team approves, edits or rejects]
    S --> T[quote record for the follow-up agent]
```

## What runs when

| Workflow | Command | Cadence (from `schedule:`) | LLM tasks |
|---|---|---|---|
| Main loop | `python3 tools/run.py --once` | every 2 minutes | `gate` (imap mode only), `extract`, `reply` |
| Review | `python3 tools/review.py list` | whenever a person looks | none |
| Send approved drafts | `python3 tools/review.py send` | part of `run.py` in live mode | none |

## Intake: two ways to get work (`intake.mode`)

- `handoff`: read files the router wrote to `queue/enquiry/` in the shared folder.
- `imap`: fetch unread mail from the mailboxes in `config/agent.yaml`, run the shared
  prefilter and the `gate` task, and accept the email only when the gate is at least
  `intake.gate_confidence` sure it is ours.
- `auto` (default): `handoff` while the router heartbeat is fresh, else `imap`. The
  choice is printed on every pass.

Both paths produce the same item: `source = "email"`, `external_id = dedup_key`. A
double feed is therefore impossible; the second copy is a no-op.

## Stage rules

1. **Resumable stages.** `gate`, `extract` and `reply` results are cached on the item
   (`_gate`, `_extract`, `_reply`). With the `interactive` provider a later call can
   pause after an earlier one finished; a re-run continues at the pending stage.
2. **Markers come last.** The claim file is written after the gate resolves. The quote
   number is taken after the reply resolves. A paused run leaves neither behind.
3. **Idempotency.** `(source, external_id)` is unique; a processed email is skipped; the
   quote number comes from `store.next_sequence("quote")` and is never used on `--dry-run`.
4. **`--dry-run`** computes and prints. It works on a throwaway in-memory store, writes
   no handoff file, no claim, no heartbeat. The only trace is one `runs` row marked
   `dry_run`. With the `interactive` provider the pending prompt files in `data/pending/`
   still appear (that is core behaviour); use `--provider mock` for a pure rehearsal.

## Design decisions (where the spec was silent)

- **Relative dates.** The model gets the email's local date and weekday and returns ISO
  dates. A deterministic fallback (`quote_engine.resolve_relative`) handles "tonight",
  "tomorrow", "this weekend", "next weekend" and "the 12th" when the model returned a
  phrase but no date. Everything resolves against `received_at` in `hotel.timezone`.
- **Guest count missing, dates present.** Two adults are assumed and the quote says so. This wins over the
  other reading of the spec ("no guest count and no room preference" asks a question): a stay with dates is
  always priced. Only missing dates, or a start date with no length of stay, gets the clarifying question.
- **Size gate first.** It runs before the date checks, so a group is returned to the router even when its dates
  are unclear, and is never asked a clarifying question by this agent.
- **Plan variants.** `knowledge/rate-rules.yaml` lists optional plans. Each option shows
  the flexible total, and each plan as one extra line. Plans round to whole units.
- **Taxes.** The city tax is its own line: `city_tax_per_person_night x guests x nights`.
  `vat_included` only changes the wording ("taxes included" or "plus VAT").
- **Rank.** `rank` in `rooms.csv` is ascending: 1 is offered first.
- **Option total in the quote record.** The first option's total with taxes.
- **Quote number.** `Q-ENQ-<date>-<NNNN>`: the date is the day the email was written (hotel timezone), the
  number comes from `store.next_sequence("quote")`. The draft carries a placeholder until the number is taken.
- **Quote validity.** The draft says "valid for 48 hours". `valid_until` is set when the quote record is
  written: approval time in shadow mode, send time in live mode.
- **Weekends.** "This weekend" and "next weekend" mean Friday to Sunday, 2 nights.
- **Local quote status.** `quotes.status` also has `rejected` (the team rejected the draft) and `closed`.
  Neither is written to the shared folder except `closed` and `declined`.
- **Budget.** A budget in the email is read but does not filter or reorder the options.
- **Amount check.** Every required total (and the tax line) must appear exactly as
  formatted. Any other money amount in the draft must come from the computed options,
  the plan list or `knowledge/`. Otherwise the item is `needs_human`.
- **Accepted quote.** The agent never books. "Yes, book it" becomes a `needs_human` item.
- **Declined quote.** The quote is marked `declined`; no reply is drafted.
- **Currency.** `$`, `EUR` and `GBP` use symbols (`$`, `€`, `£`); any other code prefixes
  the amount (`NOK 1,245`). Whole amounts print without decimals.
- **Standalone folder.** Handoff files outside the repo are written only when
  `<handoff.dir>/CONTRACT` exists. Run `python3 tools/handoff.py init` to create it.
- **References header.** The email adapter sets `In-Reply-To` and `References` to the
  guest's message id only (see Core requests in the build report).

## Data

`items` (core) holds the email, its stage caches and the draft. `quotes` and
`quote_lines` (added with `store.migrate`) hold every quote. The shared handoff
folder holds the contract files (see `docs/integrations.md`).
