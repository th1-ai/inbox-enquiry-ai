# Workflow: working the review queue

Objective: turn a queued draft into a decision (approve, edit or reject) and, in live mode,
send it. Nothing reaches a guest without this step.

## Steps

1. **See what is waiting.**
   ```bash
   make review
   ```
   Each line shows the item id, its status (`pending_review` or `needs_human`), the kind of
   reply, the quote number and the subject. Items from the sample fixtures carry `[SAMPLE]`.

2. **Read one in full.**
   ```bash
   python3 tools/review.py show <id>
   ```
   It prints the guest's email, the draft, the engine's reasoning per room type and every
   flag. Summarise it for the hotel in plain words: who wrote, what they asked, what the
   quote says and why anything is flagged. Add `--json` for the raw record.

3. **Check the numbers against your own rate sheet** the first few times. The amount check
   guarantees the draft matches the engine; only you can say the rate sheet is right.

4. **Decide.**
   ```bash
   python3 tools/review.py approve <id>
   python3 tools/review.py edit <id> --body-file my-version.txt [--subject "New subject"]
   python3 tools/review.py reject <id> --reason "wrong tone"
   ```
   An edit stores the before and after text as a learning, so you can see what the agent keeps
   getting wrong. If you change a price in an edit, you take responsibility for it: the amount
   check does not run again on edited text.

5. **What approval does.**
   - In `mode: shadow` (the default) it records your decision. Nothing is sent, ever. The quote
     record for the follow-up agent is written with `"shadow": true`.
   - In `mode: live` the approved draft waits for the next send. `make run` sends at the end
     of every pass; `python3 tools/review.py send` sends now. The reply goes out from the
     mailbox the email arrived on, threaded, with `knowledge/signature.md` appended. The quote
     record is then written with the real send time, and the sent message id is registered so
     the router sends the guest's reply back here.

6. **A failed send.** The item shows `failed` with the error. Fix the cause (usually a mailbox
   credential, see `make doctor`), then `python3 tools/review.py retry <id>`.

## Rules

- Only `tools/review.py` writes `approved`, `edited` and `rejected`.
- A `needs_human` item must be read, not just approved.
- Every guest-facing action is a draft. There is no setting that makes the Quoter send on its own.
