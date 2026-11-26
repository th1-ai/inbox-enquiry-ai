# Workflow: guest replies to a quote

Objective: handle the guest's answer to a quote without ever taking a booking.

A reply is recognised three ways: the router sends it as `quote_reply` or `thread_reply`;
the reply answers a message id this agent sent (`threads/`); or the subject or text carries a
quote number such as `Q-ENQ-20260518-0001`. In every case the quote must exist in the local
store (`python3 tools/review.py quotes`).

## What the agent does

| The guest says | Result |
|---|---|
| Yes, book it | A short hand-over reply is drafted. The item is `needs_human` with the reason `guest accepted quote <id>: book it in the PMS`. The quote becomes `accepted` in the local store. |
| A new question | The question is answered from `knowledge/` only. An unanswered question sets `needs_human`. The quote becomes `replied`. |
| A clear no | The quote is marked `declined` (also in the shared folder). No reply is drafted. The item is `skipped`. |

## What a person does

1. `make review`, then `python3 tools/review.py show <id>`.
2. For an accepted quote: book the stay in your PMS yourself, then approve or edit the
   hand-over reply. The Quoter never books and never holds a room.
3. If the guest booked another way, close the quote so nobody chases it:
   ```bash
   python3 tools/review.py close-quote Q-ENQ-20260518-0001 --reason "booked by phone"
   ```

## Chasing quotes that get no answer

That belongs to the follow-up agent (`inbox-follow-up-ai`). It reads the quote records this
agent writes when you approve a draft. Without it, `python3 tools/review.py quotes` lists
what is still open.
