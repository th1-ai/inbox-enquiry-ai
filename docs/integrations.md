# Connecting your systems

This agent needs three things: a mailbox, a rate sheet and, if you run the Inbox Engine pack,
the shared handoff folder. Every connector is one of three things, and the tables say which.
We will not tell you an integration exists when it does not.

| Badge | Means |
|---|---|
| **built** | Written against the real API and tested against it. |
| **universal** | Works with any system through a common protocol: IMAP/SMTP, CSV, a folder. |
| **stub** | Interface only. Calling it raises a clear error with a recipe for adding it. |

Check what is working on your machine at any time:

```bash
make doctor
```

## Status at a glance

| System | Used for | Adapter | Status |
|---|---|---|---|
| Email | read enquiries, send approved replies | `imap` (IMAP + SMTP, several mailboxes) | **universal** |
| Email | the same, through Gmail | `gmail` | built, one mailbox only |
| PMS | rates, availability, room types | `csv` (`rates.csv`, `rooms.csv`) | **universal** |
| PMS | the same, live | `cloudbeds` | built (read only for this agent) |
| Handoff folder | router queue, claims, quotes | local filesystem, `tools/handoff.py` | **universal** |
| Everything else (payments, POS, messaging, accounting) | not used | none | **stub**, never called |

IMAP + SMTP is universal: it works with any provider that gives you a mailbox and an app
password. The PMS CSV export is universal: every PMS can export one. Everything else named in
this repo that is not in the table above is a stub.

## Email

### Several mailboxes (`mailboxes:` in `config/agent.yaml`)

```yaml
mailboxes:
  - name: reservations
    address: reservations@example.com
    env_prefix: ""          # plain EMAIL_PASSWORD, IMAP_HOST ...
  - name: sales
    address: sales@example.com
    env_prefix: SALES_      # SALES_EMAIL_PASSWORD, SALES_IMAP_HOST ...
```

Each prefix reads its own variables, with no fall-back to the plain ones, so one mailbox can
never borrow another's password. In `.env`:

```
EMAIL_ADDRESS=reservations@example.com
EMAIL_PASSWORD=            # an APP password, never your login password
IMAP_HOST=imap.example.com
SMTP_HOST=smtp.example.com
SMTP_PORT=587              # 587 STARTTLS, 465 implicit TLS
SALES_EMAIL_PASSWORD=
SALES_IMAP_HOST=imap.example.com
SALES_SMTP_HOST=smtp.example.com
```

Set `systems.email.adapter: imap` in `config/hotel.yaml`. A reply goes out from the mailbox the
email arrived on. The agent reads mail read-only (`BODY.PEEK`, mailbox selected read-only): it
never marks mail as read, never moves it and never deletes it. Attachments are saved to
`data/attachments/<dedup_key>/` (15 MB cap per file) with a SHA-256 on each.

`gmail` and `mock` serve the first mailbox in the list only.

### What the reply looks like

Threaded with `In-Reply-To` and `References` set to the guest's message id, and
`knowledge/signature.md` appended. Subject: `Your quote for 12-15 June [Q-ENQ-20260518-0001]`.
The bracketed number lets a reply find its quote even when the guest's mail app drops the headers.

## PMS: `rates.csv` and `rooms.csv`

The quote engine reads two files. Export them from your PMS into `data/imports/` and set
`systems.pms.adapter: csv` in `config/hotel.yaml`.

`rooms.csv`:

```
id,name,max_occupancy,count,rank
deluxe-king,Deluxe King,3,30,1
std-queen,Standard Queen,2,40,2
```

`rates.csv` (one row per date and room type):

```
date,room_type_id,price,currency,min_los,available,closed
2026-06-12,deluxe-king,249,USD,1,6,false
2026-06-12,std-queen,199,USD,1,6,false
```

| Column | Meaning |
|---|---|
| `price` | the nightly price for one room, in `hotel.currency` |
| `available` | rooms still free that night |
| `closed` | `true` stops the type being sold that night |
| `min_los` | minimum nights; it counts on the arrival night only |
| `rank` | `1` is offered first; ties go to the lower total |

Headers are matched loosely (`checkIn`, `check_in` and `Check In` all work), and extra columns
are kept. A room type with no row for a night is not offered for that stay. Refresh the files
as often as your rates change; `make doctor` reads them the same way a real pass does and warns
when nothing covers the future. Stays are priced from `price` only: taxes and plans come from
`knowledge/rate-rules.yaml`.

With `systems.pms.adapter: mock` the same reader runs on `fixtures/hotel/` (a made-up hotel). The
run prints `SAMPLE DATA` and items carry `[SAMPLE]` until you connect your own files.

`cloudbeds` is a built adapter and exposes rates and room types, but the Quoter has not been proved
against a live Cloudbeds account. Use the CSV route; it is the one every hotel can reproduce. This
agent never writes to the PMS.

## The handoff folder (`inbox-handoff/1`)

The nine Inbox Engine repos share one folder. This agent has the code `enquiry`.

```
inbox-handoff/
  CONTRACT                          one line: inbox-handoff/1
  router.heartbeat.json             the router, every pass
  agents/enquiry.heartbeat.json     this agent, every pass (not on --dry-run)
  queue/enquiry/<id>.json           work the router sends us
  claimed/enquiry/<id>.json         work we hold
  done/enquiry/<date>/<id>.json     finished work; rewritten after each review decision
  returned/<id>.json                "not mine": 5 or more rooms go back to the router
  claims/<dedup_key>.json           who owns one email (stops two agents drafting on it)
  threads/<key>.json                a message id we sent, and which agent sent it
  quotes/<quote_id>.json            a quote a person approved (the follow-up agent reads these)
  attachments/<dedup_key>/<file>    attachment bytes saved by whoever fetched the email
```

```bash
python3 tools/handoff.py init       # create the folder once (CONTRACT and sub-folders)
python3 tools/handoff.py status     # intake choice, queue counts, open quotes
```

Every write is staged in `tmp/` and moved into place with `os.replace`; a claim is an atomic
rename; `--dry-run` writes nothing. Files are written in `mode: shadow` too: they are internal
state, not sends. This agent writes nothing outside the folder it is pointed at, and never
creates the folder by itself: with no `CONTRACT`, quotes stay in `data/agent.db`.

When the router is not running, `intake.mode: auto` falls back to reading your own mailbox
(`imap`). Both ways produce the same item for the same email: the item's id is the email's
`dedup_key`, a hash of the mailbox address and the Message-ID header.

## Not used by this agent

Messaging, payments, POS, accounting, reviews, calendar, locks and procurement are stubs here.
The agent never calls them. A quote carries no payment link; payments are out of scope.

## Implement your own

<a id="implement-your-own"></a>

The interface is small on purpose, and your Claude Code session can do this with
you in an afternoon. Open `claude` in this folder and paste:

> Read `docs/integrations.md#implement-your-own` and `core/adapters/base.py`.
> I need a PMS adapter for **<your system>**. Its API docs are at **<url>** and
> I have credentials in `.env` as `<VAR names>`. Copy `core/adapters/pms_csv.py`
> as the shape, implement `ping`, `capabilities` and the read methods first,
> register it in `core/adapters/__init__.py`, and stop before the write methods
> so I can check the reads with `make doctor`.

### The five steps

**1. Copy the closest existing adapter.**
`core/adapters/pms_csv.py` for a PMS, `email_imap.py` for a mailbox,
`messaging_webhook.py` for a chat channel. They are short and heavily commented.

**2. Implement `ping()` and `capabilities()` first.**

```python
def ping(self) -> HealthCheck:
    """Never raises. Returns ok=False with a fix_hint a hotel can act on."""

def capabilities(self) -> set[str]:
    """The method names that actually do something on this adapter."""
```

`make doctor` reads both. Getting them right first means the rest of the work has
a feedback loop.

**3. Implement the reads.** Map the vendor's fields onto the dataclasses in
`core/adapters/base.py` (`Reservation`, `Guest`, `RoomType`, `RateRow`,
`EmailMessage`, `ChatMessage`). Put anything you do not map into `.extra` rather
than dropping it. Dates are ISO `YYYY-MM-DD`. Money is a float in the hotel's
currency.

**4. Implement the writes, each with the guard.**

```python
from core.adapters.base import guarded_write

@guarded_write("pms_write")
def add_note(self, reservation_id: str, text: str) -> dict:
    ...
```

The decorator is not optional. Without it your adapter can write while the agent
is in shadow mode, which defeats the entire safety model. The action name should
be one of the values in `review.require_approval_for`.

**5. Register it.** One line in `core/adapters/__init__.py`:

```python
REGISTRY["pms"]["yoursystem"] = "core.adapters.pms_yoursystem:YourSystemPMS"
```

Then set `systems.pms.adapter: yoursystem` in `config/hotel.yaml` and run
`make doctor`.

### Rules that matter

- **`ping()` never raises.** It returns `HealthCheck(ok=False, ...)` with a hint.
  A broken adapter must still produce a readable doctor table.
- **Every write is decorated.** No exceptions.
- **Rate limits belong in the adapter.** Use `core/adapters/_http.py:RateLimiter`.
  Retry 429 and 5xx with backoff; never retry a 4xx.
- **Never log a credential.** `core/log.py` masks anything whose key looks like a
  secret, but do not rely on it.
- **Redact on ingestion.** Any guest-written text goes through
  `core.redact.redact()` before it is stored or shown to a model.
- **Write a test.** Copy `tests/test_core_adapters_mock_csv.py`. It should run
  with no network: feed your parser a fixture, check the dataclass that comes out.

### `core/` is shared

`core/` is identical in all 28 agents in this family. If you change something in
`core/`, keep it generic - a hotel-specific tweak belongs in `tools/` or in your
own adapter file, not in the shared runtime.
