# The business case

Rate and availability questions are the most common email a hotel gets, and the guest who waits
half a day often books somewhere else. The Quoter answers them with a priced draft in minutes,
and a person approves it in under a minute.

## What the roster promises

- **Output:** a priced, ready-to-approve quote for every rate question within minutes, and a
  record of each quote so the follow-up agent can chase it.
- **Illustrative ROI:** the roster ties this agent to "Direct enquiries that turn into bookings".
  That figure is an illustration, not a measurement. Measure your own, as below.

## What to measure

`make report` (`tools/report.py`) shows, for the last 30 days:

| Metric | Where it comes from | How to read it |
|---|---|---|
| Emails seen, and how many were filtered | `items` | How much of the inbox is not for this agent |
| Drafts prepared | `items` | The volume of rate questions |
| Draft to decision, minutes | `items.created_at` to `updated_at` | How fast your team clears the queue. This is the number that decides whether a guest waits |
| Needs a person first | `needs_human` count | How often a quote needs judgement: odd dates, unanswered questions, another language |
| Edit rate | `learnings` | Share of decided drafts a person rewrote. A falling rate is the sign of trust |
| Model calls, tokens, spend | `events` (`llm_call`) | Cost on the `anthropic` or `claude-code` provider; zero on `interactive` |
| Quotes by status | `quotes` | Draft, approved, sent, replied, accepted, declined |

Before you switch the agent on, write down two numbers from your own inbox: the median time to
first reply to a rate email, and the share of those enquiries that become a booking. After
30 days, compare. The Quoter moves the first; the follow-up agent and your own team move the
second. The Quoter cannot see whether a quote turned into a booking: the follow-up agent reads
the quote records and the PMS for that.

## Honest caveats

- The Quoter only ever prices from your rate sheet. If `rates.csv` is stale, every quote is stale.
  Refresh it as often as your rates change.
- It does not take a booking, hold a room or take a payment. A guest who says "yes" lands on
  a person.
- It does not know about promotions, corporate rates or packages unless they are rows in
  `rates.csv` or rules in `knowledge/rate-rules.yaml`.
- A quote is only as good as the first reply. A person still reads every draft in `shadow` mode,
  and in `live` mode too: guest-facing sends are locked to draft in this version.
