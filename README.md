# Inbox Enquiry AI — "The Quoter"

Answers rate and availability questions by email with a real quote in minutes.

Part of the Inbox Engine pack: 1 router and 8 agents that share one handoff folder. It works on its
own, or fed by the router. It runs on your own Claude Code subscription or your own API key.

## What it does

**Does.** Answers rate and availability questions by email with a real quote in minutes. It reads the dates, the number of guests and any room wish, checks your rates and availability, prices each night, and drafts a reply with up to three room options and a clear total. If the dates are full, it suggests the nearest dates that work.

**Won't.** Never invents a price or a free room: every number comes from your rate sheet or PMS export. Never sends without your team's OK. Group requests (5 rooms or more) go to the groups agent, and anything unclear gets one short question back instead of a guess.

**Why it matters.** Rate questions are the most common email a hotel gets, and the guest who waits half a day often books somewhere else.

**What to expect.** A priced, ready-to-approve quote for every rate question within minutes, and a record of each quote so the follow-up agent can chase it.

In plain terms: a guest writes "do you have a room for 3 nights in June, two of us?". Within a few
minutes your team finds a draft like this waiting for one click:

```
Hello Dana,

Thank you for writing. We have rooms for 12-15 June (3 nights, 2 adults):

- Deluxe King: $738 in total ($717 for the room plus $21 city tax). Non-refundable: $666. With breakfast: $846.
- Standard Queen: $588 in total ($567 for the room plus $21 city tax). Non-refundable: $531. With breakfast: $696.

The quote is valid for 48 hours. A quote is a price, not a reservation, so it does not hold a room.

Quote reference: Q-ENQ-20260518-0001
```

Every number in that draft was computed from your rate sheet, night by night. The model wrote the
sentences; a check compares each amount in the text with the computed numbers before a person sees it.

## Who it's for

- Independent hotels, small groups and serviced apartments where one or two people answer the
  reservations inbox, and rate questions pile up between check-ins.
- Properties that can export rates and availability from their PMS as a CSV file. Every PMS can.
- Teams that want a person to approve every price that leaves the building, and only want the
  typing and the arithmetic taken off their hands.

It replaces the first ten minutes of every rate email: reading the dates, checking the sheet,
working out the total, typing the reply. It does not replace the person who decides.

It is not for you if you need live booking on a website (it only drafts email replies), if your
rates cannot be put in a nightly price table (complex packages and per-guest pricing need a
person, or your own rules in `knowledge/rate-rules.example.yaml`), or if you want replies sent
without anyone looking. In this version every guest-facing reply is a draft, always.

## How it works

```mermaid
flowchart TD
    A[Mail: your mailboxes, or the router's queue] --> B{Auto mail, our own mail, newsletter?}
    B -- yes --> Z[Skipped with a reason]
    B -- no --> C{Is this a rate or availability email?}
    C -- no --> Z
    C -- yes --> D[Read the dates, guests and room wish]
    D --> E{5+ rooms or 10+ guests?}
    E -- yes --> R[Back to the router: group desk]
    E -- no --> F{Dates and length of stay clear?}
    F -- no --> Q[One short question back]
    F -- yes --> G[Check every night: free, open, minimum stay, fits]
    G --> H{Any room type fits?}
    H -- no --> L[Try nearby dates]
    H -- yes --> M[Up to 3 options, priced night by night]
    L --> M
    M --> N[Model writes the words; numbers are inserted]
    N --> O{Every amount matches?}
    O -- no --> P[Flagged for a person]
    O -- yes --> S[Draft waits for your team]
    S --> T[Approve, edit or reject]
    T --> U[Quote record for the follow-up agent]
```

Rules decide, the model writes. Dates, availability, prices, taxes and the order of the options are
plain code you can read and test (`tools/quote_engine.py`). The model does three small jobs: decide
whether an email is a rate question, read the dates and guests out of free text, and write the reply
around the numbers it was given. Each decision logs one line you can check, for example
`Deluxe King: 3 x 249 = 747 USD, 6 free`.

### The two modes

| Mode | What happens |
|---|---|
| `shadow` (the default) | The agent reads, prices and drafts. It never sends. Approving a draft records your decision and writes the quote record for the follow-up agent, marked as a rehearsal. |
| `live` | An approved draft is sent from the mailbox the email arrived on, threaded, with your signature. Drafts still never send themselves. |

### Two ways to get work

| `intake.mode` | Where the email comes from |
|---|---|
| `imap` | Your own mailboxes. The agent runs the shared prefilter and its own gate question first. |
| `handoff` | Files the router wrote to a shared folder. The router already decided the email is a rate question. |
| `auto` (default) | `handoff` while the router is running, else `imap`. The choice is printed on every pass. |

Both ways produce the same item for the same email, so a double feed can never produce two drafts.

### What runs when

| Workflow | Command | Cadence | Model tasks |
|---|---|---|---|
| Main loop (`workflows/10-quote.md`) | `python3 tools/run.py --once` | every 2 minutes (`schedule.main` in `config/agent.example.yaml`) | `gate` (imap mode only), `extract`, `reply` |
| Review (`workflows/80-review.md`) | `python3 tools/review.py list` | whenever your team looks | none |
| Guest replies (`workflows/20-quote-replies.md`) | part of the main loop | every 2 minutes | `extract`, `reply` |

## What you need

| You need | For | How long |
|---|---|---|
| Python 3.11 or newer | running the tools | already there on most Macs and Linux boxes |
| A rate sheet: `data/imports/rates.csv` and `data/imports/rooms.csv` exported from your PMS | the prices | 15 minutes the first time, then a refresh whenever rates change |
| A mailbox with IMAP and SMTP access and an app password | reading enquiries and sending approved replies | 10 minutes |
| A Claude Code subscription, or an Anthropic API key | the three model tasks | none if you already have one |
| Someone who reads the review queue | approving drafts | a minute per quote |

You do not need a PMS integration, a website change or a developer. You do need to keep the CSV files fresh.
Time to a first real draft: about an hour, most of it exporting your rates.

## Quick start (5 minutes, no credentials)

```bash
git clone <your copy of this repo>
cd inbox-enquiry-ai
make setup
make demo
```

`make demo` runs the whole loop on 10 sample emails for a made-up hotel, with the model mocked. It needs
no mailbox, no rates export and no API key, and it never sends anything. You should see this:

```
Inbox Enquiry AI demo - sample emails from fixtures/inbound/ for a made-up hotel,
rates from fixtures/hotel/rates.csv. Sample data only.

intake: imap (no router heartbeat)
  enq-01-june-rates: 'Rates for 3 nights in June' -> drafted (Q-ENQ-20260518-0001)
  enq-02-weekend: 'A room for the weekend of the 20th' -> drafted (Q-ENQ-20260519-0002)
  enq-03-six-rooms: 'Rates for 6 rooms in July' -> returned: 5+ rooms: group desk
  enq-04-book-the-deluxe: 'Re: Your quote for 12-15 June [Q-ENQ-2026051' -> needs_human
  enq-05-italian: 'Prezzo camera giugno' -> needs_human (Q-ENQ-20260520-0003)
  enq-06-no-dates: 'Availability?' -> drafted
  enq-07-king-with-dog: 'King room Tuesday, with our dog' -> drafted (Q-ENQ-20260520-0004)
  enq-08-towels: 'Towels in room 412' -> skipped: not for the Quoter: other (0.97) complaint about a past stay, not a rate question
  enq-09-newsletter: 'Spring offers for hoteliers' -> skipped: automatic mail (auto-reply, bounce or bulk)
  enq-10-out-of-office: 'Out of office: Rates for June' -> skipped: automatic mail (auto-reply, bounce or bulk)

The first priced draft (Q-ENQ-20260518-0001):

   Hello Dana,
   
   Thank you for writing. We have rooms for 12 to 15 June (3 nights, 2 adults):
   
   - Deluxe King: $738 in total ($717 for the room plus $21 city tax). Non-refundable: $666. With breakfast: $846.
   - Standard Queen: $588 in total ($567 for the room plus $21 city tax). Non-refundable: $531. With breakfast: $696.
   
   Nightly rates include taxes; the city tax is shown separately.
   
   The quote is valid for 48 hours. A quote is a price, not a reservation, so it does not hold a room.
   
   Quote reference: Q-ENQ-20260518-0001

Approved in shadow mode: nothing was sent. The quote record for the follow-up agent:
   data/demo/handoff/quotes/Q-ENQ-20260518-0001.json  status=open shadow=True total=738 USD

2 of 6 drafts need a person to look first (see docs/safety.md).
Nothing was sent: mode is shadow, and the demo never calls send().
Next: `make review` to see the drafts, or read workflows/10-quote.md.

DEMO OK — 10 items processed, 6 drafted, 0 sent (shadow)
```

What the ten emails show: a normal quote (01), a full weekend with the nearest free dates offered (02),
a group sent back to the router (03), a guest saying "yes, book it" handed to a person (04), a language the
hotel does not serve, drafted in English and flagged (05), a missing date answered with one question (06),
a king-bed request for three guests with a pet question answered from your own notes (07), a complaint
that is not a rate question (08), and a newsletter and an out-of-office reply that are ignored (09, 10).

Then run the tests and the health check:

```bash
make test
make doctor
```

`make doctor` shows one `FAIL` right after setup: the hotel name is still the placeholder. That is expected.

## Set up with Claude Code

Open Claude Code in this folder (`claude`) and paste one prompt per phase. Claude reads `CLAUDE.md`
and the workflow named in each prompt, runs the tools, and tells you what it did in plain words.

**Phase 1: install, check and demo** (`workflows/00-setup.md`)

> Read CLAUDE.md and workflows/00-setup.md. Run make setup, make doctor and make demo. Tell me what
> passed, what the one expected FAIL is, and what you would do next. Do not change any config yet.

**Phase 2: describe the property** (`workflows/00-setup.md`, step 3)

> Read workflows/00-setup.md step 3. Ask me for my hotel's name, timezone, currency and languages,
> then fill config/hotel.yaml. Copy the knowledge templates and fill knowledge/property.md,
> knowledge/policies.md and knowledge/faq.md from what I tell you. Show me the policies you wrote
> before you save them: guests will read them.

**Phase 3: tax rules and rate plans** (`knowledge/rate-rules.example.yaml`)

> Read knowledge/rate-rules.example.yaml. Ask me about city or tourist tax, whether my nightly rates
> include taxes, and which rate plans I sell (non-refundable, breakfast). Write knowledge/rate-rules.yaml.
> Then explain, with one worked example, how a three-night total is built.

**Phase 4: connect rates** (`docs/integrations.md`)

> Read docs/integrations.md, the PMS section. I will export rooms.csv and rates.csv from my PMS and
> put them in data/imports/. Check the columns, set systems.pms.adapter to csv, run make doctor, and
> tell me if anything is missing. Do not guess a price.

**Phase 5: connect the mailbox** (`workflows/00-setup.md`, step 5)

> Read docs/integrations.md, the Email section. Help me create an app password and set up mailboxes in
> config/agent.yaml and .env. Never print the password back to me. Run make doctor and show me the
> mailbox line.

**Phase 6: watch it in shadow** (`workflows/10-quote.md`)

> Read workflows/10-quote.md and workflows/80-review.md. Run make run once with --dry-run, then for real.
> For each draft explain who wrote, what they asked, what was quoted and why anything is flagged. I will
> approve, edit or reject. Check one price against my own rate sheet with me.

**Phase 7: schedule it** (`README.md`, section Run it)

> Run make schedule ARGS="--all" and explain the output for this machine. Tell me exactly where to paste it.
> Keep mode: shadow.

**Phase 8: go live** (`workflows/90-go-live.md`)

> Read workflows/90-go-live.md. Go through the checklist with me one line at a time and tell me which
> boxes are not ticked. Do not change mode until I say so.

If you set `llm.provider: interactive` (the default), Claude will also answer the agent's model
questions itself. The run stops with exit code 3, Claude reads the parked prompt in `data/pending/`,
writes the answer, and runs the same command again. That costs nothing beyond the session you
already pay for.

## Connect your systems

`make doctor` tells you what works. Every connector is one of three badges: **built** (tested against the
real API), **universal** (works with any system through a common protocol) or **stub** (an interface
only, never called by this agent). `docs/integrations.md` has the full detail.

| System | Adapter | Badge | Env vars |
|---|---|---|---|
| Email | `imap` (IMAP read, SMTP send, several mailboxes) | **universal** | `EMAIL_PASSWORD`, `IMAP_HOST`, `SMTP_HOST` (and `SALES_EMAIL_PASSWORD` and so on per mailbox) |
| Email | `gmail` | built | `GOOGLE_CREDENTIALS_FILE`, `GOOGLE_TOKEN_FILE` |
| PMS | `csv` (`data/imports/rates.csv`, `data/imports/rooms.csv`) | **universal** | none |
| PMS | `cloudbeds` | built, not proved for this agent | `CLOUDBEDS_*` |
| Handoff folder | local filesystem (`tools/handoff.py`) | **universal** | none |
| Payments, POS, messaging, accounting | none | **stub**, never called | none |

IMAP and SMTP are universal: they work with any provider that issues an app password. The PMS CSV export
is universal: every PMS can produce one. Everything else this agent could touch is a stub.

### Rates and rooms

Two CSV files in `data/imports/`:

```
rooms.csv   id, name, max_occupancy, count, rank
rates.csv   date, room_type_id, price, currency, min_los, available, closed
```

One row per date and room type. `available` is the rooms still free, `closed` stops a night being
sold, `min_los` is the minimum stay counted on the arrival night, and a lower `rank` is offered first.
Set `systems.pms.adapter: csv` in `config/hotel.yaml`, then `make doctor`. Until you do, the Quoter prices
the sample hotel and says so: every item carries a `[SAMPLE]` marker.

### Mailboxes

```yaml
# config/agent.yaml
mailboxes:
  - name: reservations
    address: reservations@example.com
    env_prefix: ""
  - name: sales
    address: sales@example.com
    env_prefix: SALES_
```

Credentials come from `.env`: `<env_prefix>EMAIL_PASSWORD`, `<env_prefix>IMAP_HOST`, `<env_prefix>SMTP_HOST`.
A reply leaves from the mailbox the email arrived on. The agent only reads mail: it never marks it as
read, moves it or deletes it.

### The shared handoff folder

If you run the router, point `handoff.dir` in `config/agent.yaml` at the same folder in every repo, then:

```bash
python3 tools/handoff.py init
python3 tools/handoff.py status
```

Without a router you can skip this. Quotes stay in `data/agent.db` and the agent reads your own mailbox.

## Run it

```bash
make run                              # one pass
make run ARGS="--dry-run"             # compute and print, store nothing, claim nothing
make run ARGS="--limit 5"             # at most five emails
make watch                            # keep running every two minutes
make review                           # what is waiting for your team
make report                           # volumes, edit rate, time to decision, spend
```

A pass prints the intake choice first (`intake: handoff (router seen 3 min ago)`), one line per email, and a
summary line such as `3 items processed, 2 drafted, 0 sent (shadow)`.

### Work the review queue

```bash
python3 tools/review.py list
python3 tools/review.py show <id>
python3 tools/review.py approve <id>
python3 tools/review.py edit <id> --body-file my-version.txt
python3 tools/review.py reject <id> --reason "wrong tone"
python3 tools/review.py quotes
```

`show` prints the guest's email, the draft, the engine's reasoning for each room type and every flag. A draft
marked `needs_human` always says why. In shadow mode approving records your decision and sends nothing.

### Schedule it

The main loop runs every two minutes. `config/agent.yaml` lists it under `schedule:`, and
`make schedule ARGS="--all"` prints a ready snippet for this machine:

```bash
make schedule ARGS="--all"                     # cron
make schedule ARGS="--all --target launchd"    # a Mac laptop
make schedule ARGS="--all --target systemd"    # a Linux box or VPS
```

On a Mac, `launchd` is the right tool; on a server, cron or systemd. `scheduler/crontab.example` shows the
cron line: `*/2 * * * *` running `tools/run.py --once`. Start in shadow mode and only add a schedule after
you have watched a few passes by hand.

### Subscription or API

- **Your Claude Code subscription** (`llm.provider: interactive` or `claude-code`): flat cost, and the best
  way to learn how the agent thinks. Automated use of a personal Pro or Max subscription is subject to
  Anthropic's usage policy and rate limits. A few scheduled passes a day is a normal way to work; a busy inbox
  every two minutes around the clock may hit limits.
- **The Anthropic API** (`llm.provider: anthropic` with your own key): pay per token, clear rules for
  automated use. The right choice for production volume. `make report` shows what you spend.

Start on the subscription. Move to the API when the Quoter becomes part of how the hotel runs. Each guest email
costs two or three small model calls (one extra in `imap` mode for the gate).

## Go live

Going live is your decision. `workflows/90-go-live.md` has the full checklist. The short version:

- `make doctor` has no `FAIL`, and no `[SAMPLE]` item appears in the queue.
- At least 20 real quotes went through review and you checked prices against your own sheet.
- `knowledge/signature.example.md` became `knowledge/signature.md`, with the AI disclosure line.
- You cleared the shadow-era queue: `python3 tools/review.py stale`.

Then set `mode: live` in `config/hotel.yaml`:

```yaml
mode: live
```

What changes: an approved draft is sent from the mailbox the email arrived on, threaded, signed, and the
quote record is written with the real send time. What does not change: the agent never sends a draft
nobody approved, and no setting turns that on. Go back at any time with `mode: shadow`.

## Guardrails & safety

**The agent never:**

- invents a price or a free room. Every number comes from your rate sheet and your rate rules.
- sends without your team's OK. Every guest-facing reply is locked to `draft`. A config that says `send`
  stops the tools at startup.
- books, holds or releases a room, takes a payment or asks for card details.
- quotes a group. 5 rooms or more, or 10 guests or more, go back to the router.
- marks mail as read, moves it or deletes it.

**It always hands to a person (`needs_human`) when:**

- it is under 80 percent sure it read the dates and numbers right,
- the dates are in the past, check-out is not after check-in, or the stay is over 21 nights,
- the guest wrote in a language your hotel does not serve (the draft is in your default language),
- the draft contains an amount that does not match the computed numbers,
- a question in the email is not answered by your `knowledge/` notes,
- nothing is free within 7 days of the requested dates,
- the guest accepted a quote ("yes, book it"),
- the router flagged a complaint, a refund, a legal or safety topic.

**Data.** Card numbers and IBANs are masked before anything is stored or sent to a model. Everything lives in
`data/` in this folder, which is gitignored. There is no cloud service behind this repo and no telemetry.
With `mock` or `interactive` nothing leaves your machine; with `claude-code` or `anthropic` the email and your
property notes go to Anthropic. Under GDPR you are the controller and your model provider is a processor.
`docs/safety.md` has the practical summary and how to erase a guest's data.

**Tell guests it is AI.** The EU AI Act (Article 50) asks that people know when they deal with an AI system.
Put this line in `knowledge/signature.md`, which is added to every outgoing email:

> This reply was drafted with AI assistance and checked by our team. Reply to this email and a person will help you.

## Sub-agents in this repo

None. The Quoter is one agent with one job. In the Inbox Engine pack it works beside the router and the other
agents (groups, events, changes, OTA, concierge, follow-up, invoices). It has no coach layer.

## Customising

- **Policies, tax and plans:** edit `knowledge/policies.md` and `knowledge/rate-rules.yaml`. The agent states
  your policies in quotes and adds the city tax and plan variants from the rules file.
- **Tone:** `prompts/reply.md` holds the tone and the hard rules. Edit the wording, not the rule that prices
  must be used exactly as written.
- **How many options, how long a quote lasts, how far to look for nearby dates:** `enquiry:` in
  `config/agent.yaml` (`max_options`, `quote_valid_hours`, `alt_date_steps`, `alt_date_keep`, `max_nights`).
- **What counts as a group:** `groups:` in `config/agent.yaml` (`min_rooms`, `min_guests`).
- **How sure the gate must be:** `intake.gate_confidence` in `config/agent.yaml`.
- **A new language:** add its code to `hotel.languages` in `config/hotel.yaml`. Drafts in that language use your
  `knowledge/` notes as they are, so write them in a language your team can read.
- **More mailboxes:** add entries under `mailboxes:` and the matching variables in `.env`.
- **Your own room names for the guest's wishes:** a guest who writes "king" or "suite" matches a room type whose
  name or id contains that word. Name your room types the way guests talk.

## Troubleshooting & FAQ

`make doctor` first. `workflows/99-troubleshooting.md` has a full table. The common ones:

- **"handoff folder ../inbox-handoff not found"**: you set `intake.mode: handoff` but no router has created the
  folder. Run `python3 tools/handoff.py init`, start the router, or set `intake.mode: imap`.
- **Every item says `[SAMPLE]`**: a system is still on the `mock` adapter. Connect your rates and mailbox.
- **Exit code 3**: a model question is parked in `data/pending/`. Answer it (Claude does this for you) and run again.
- **"draft price mismatch"**: the model wrote an amount that is not in the computed numbers. A person fixes the
  draft. If it repeats, tighten `prompts/reply.md`.
- **A guest email was never quoted**: it was skipped, and the run said why. The mailbox is untouched.
- **Can it quote a group?** No. Five rooms or more go to the groups agent or a person.
- **Does it hold the room?** No. A quote is a price, not a reservation, and the draft says so.
- **Can I change a price in a draft?** Yes, with `edit`. You then own that price; the amount check does not run on
  your edit.
- **Does it need the router?** No. Alone it reads your mailbox. Beside the router it reads the router's queue.

## Measuring the benefit

Before you switch it on, note two numbers from your own inbox: the median time to first reply on a rate email,
and the share of those enquiries that become a booking. Then run `make report` after a month:

- emails seen, filtered and drafted,
- how many needed a person first,
- time from draft to your team's decision,
- edit rate (how often your team rewrote a draft),
- model calls and spend.

The Quoter shortens the first reply. Whether a quote becomes a booking depends on your price and your team, and the
follow-up agent chases the quotes that get no answer. `docs/benefits.md` explains each number and what it can and
cannot tell you.

## About

Built by [TH1](https://th1.ai).

### Other agents in the pack

This repo is part of the Inbox Engine pack: 1 router and 8 agents that share one handoff folder
(contract inbox-handoff/1, implemented in `tools/handoff.py`). Each repo also works on its own.

| Repo | Job |
|---|---|
| [inbox-router-ai](https://github.com/th1-ai/inbox-router-ai) | reads every mailbox and hands each email to the right agent |
| [inbox-groups-ai](https://github.com/th1-ai/inbox-groups-ai) | turns group and corporate requests into priced group quotes |
| [inbox-events-ai](https://github.com/th1-ai/inbox-events-ai) | drafts wedding and meeting proposals |
| [inbox-changes-ai](https://github.com/th1-ai/inbox-changes-ai) | date changes, cancellations and small booking edits, policy checked first |
| [inbox-ota-ai](https://github.com/th1-ai/inbox-ota-ai) | matches Booking.com and Expedia notification emails to the PMS |
| [inbox-concierge-ai](https://github.com/th1-ai/inbox-concierge-ai) | pre-arrival requests: transfers, tables, special occasions |
| [inbox-follow-up-ai](https://github.com/th1-ai/inbox-follow-up-ai) | follows up quotes nobody answered, on day 2 and day 5 |
| [inbox-invoices-ai](https://github.com/th1-ai/inbox-invoices-ai) | routes supplier bills to accounts |

**How they connect.** Clone the repos side by side in one parent folder, so that
inbox-router-ai, inbox-enquiry-ai and the others sit next to each other. They all default to the
same shared folder, inbox-handoff next to them (`handoff.dir` in `config/agent.yaml`), which the
router creates with its own handoff-init step. The router writes work there and each agent takes its
own share. When the router is not running, an agent falls back to its own intake (`intake.mode: auto`).

Licence: MIT (see `LICENSE`). Want it set up and run for you? Say hello at [th1.ai](https://th1.ai).

Changelog: 1.0.0, first release.
