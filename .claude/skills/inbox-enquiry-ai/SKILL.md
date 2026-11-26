---
name: inbox-enquiry-ai
description: Run Inbox Enquiry AI ("The Quoter") - answers rate and availability emails with a priced quote draft for a person to approve. Use when the user asks to run the quoter, quote a rate email, check or work the quote queue, approve or reject a quote draft, list open quotes, or asks how many quotes were drafted. Trigger phrases: "run the quoter", "/inbox-enquiry-ai", "quote this enquiry", "what quotes are waiting", "approve that quote", "open quotes".
---

# Inbox Enquiry AI ("The Quoter")

Runs the Quoter and works its review queue. Everything happens from the repo root;
every command below exists and works. The Quoter drafts and prices. It never sends on
its own, never books and never holds a room.

## Before anything else

Read `README.md` if you have not this session, and `workflows/10-quote.md` for the main
loop and `workflows/20-quote-replies.md` for guest replies. If the user has never run this
agent, start at `workflows/00-setup.md` instead.

## The loop

**1. Check the agent is healthy.**

```bash
make doctor
```

Any `FAIL` line has a fix hint. `WARN` lines are worth mentioning. Note the `intake` line:
it says whether work comes from the router's folder or from the mailbox, and a `rates and
rooms` warning means the quotes would use sample prices.

**2. Run one pass.**

```bash
make run                        # one pass over new work
make run ARGS="--limit 5"       # just the first five items
make run ARGS="--dry-run"       # compute everything, write nothing
```

The first output line names the intake choice. If `llm.provider` is `interactive`, the
run stops with exit code 3 and parks prompts in `data/pending/`. That is expected. Read each
`*.prompt.md`, write your answer as JSON to the matching `*.answer.json` following the schema
exactly, then run the same command again. Three kinds of prompt exist: `gate`, `extract`
and `reply`. For `reply`, use the prices in the `options` text exactly; never round or invent.

**3. Show what is waiting.**

```bash
make review
python3 tools/review.py show <id>
```

Summarise it for the user in plain language: who wrote in, what they asked, which room
types and totals are quoted, and why anything is flagged `needs_human`. Read the flags under
`NEEDS A PERSON` first. Do not paste raw JSON at them.

**4. Act on their decision.**

```bash
python3 tools/review.py approve <id>
python3 tools/review.py edit <id> --body-file <path>
python3 tools/review.py reject <id> --reason "<why>"
```

Read the draft back to them before approving. If they want changes, write the new
version to a file and use `edit` — the before/after is stored and is what teaches
the agent their voice.

**5. Quotes and report.**

```bash
python3 tools/review.py quotes            # open quotes, local store and shared folder
python3 tools/review.py close-quote <id> --reason "booked by phone"
make report
```

## Rules

- **Never send in shadow mode**, and never work around a blocked write. The error
  message says what to do.
- **Going live is the hotel's decision.** Only raise it after
  `workflows/90-go-live.md` has been worked through.
- **Confirm before anything irreversible** — a guest email, a PMS write, a
  payment — even when it is approved.
- **Never print or paste a credential.**
- If a run fails, read the whole error, fix the cause, re-run, and note what you
  learned in `workflows/99-troubleshooting.md`.
