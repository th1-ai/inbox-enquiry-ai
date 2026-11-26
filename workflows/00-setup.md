# Workflow: first-run setup

Objective: get Inbox Enquiry AI ("The Quoter") from a fresh clone to a working demo,
then to your own rates and mailbox, in one sitting.

## Steps

1. **Install and check.**
   ```bash
   make setup
   make doctor
   ```
   `make setup` creates the virtualenv, installs `requirements.txt`, and copies
   `.env.example` to `.env` and every `config/*.example.yaml` to `config/*.yaml`
   (never overwriting your own copies). Right after setup `make doctor` shows a `FAIL`
   on "hotel identity": the property name is still the placeholder `The Marlow House`.
   That is expected. Everything else should be `ok` or `warn`.

2. **Run the demo.** No credentials needed.
   ```bash
   make demo
   ```
   Expect 10 sample emails, a priced draft with a quote number, and the line
   `DEMO OK — 10 items processed, 6 drafted, 0 sent (shadow)`. If you do not see it,
   read `workflows/99-troubleshooting.md` before going further.

3. **Fill in the property.** Edit `config/hotel.yaml` (name, timezone, currency,
   languages, contacts). Then copy the knowledge templates and replace the sample
   content with the real property:
   ```bash
   for f in knowledge/*.example.*; do cp -n "$f" "${f/.example/}"; done
   ```
   `knowledge/policies.md` and `knowledge/rate-rules.yaml` matter most: the Quoter
   states those policies in every quote and adds the city tax and rate plans from the
   rules file. `knowledge/README.md` says how to write them.

4. **Give it your rates.** Export two CSV files from your PMS into `data/imports/`:
   `rooms.csv` (`id, name, max_occupancy, count, rank`) and `rates.csv`
   (`date, room_type_id, price, currency, min_los, available, closed`). Then set
   `systems.pms.adapter: csv` in `config/hotel.yaml`. `docs/integrations.md` shows the
   exact columns and a ten-line example. Without this step the Quoter quotes the sample
   hotel's prices, and it labels every item `[SAMPLE]` to say so.

5. **Name your mailboxes.** Edit `mailboxes:` in `config/agent.yaml`. Each entry has a
   `name`, an `address` and an `env_prefix`. Put the credentials in `.env` as
   `<env_prefix>EMAIL_PASSWORD`, `<env_prefix>IMAP_HOST` and `<env_prefix>SMTP_HOST`
   (a prefix `SALES_` reads `SALES_EMAIL_PASSWORD`). Then set `systems.email.adapter: imap`.

6. **Pick how the agent thinks.** `llm.provider` starts as `interactive`: each model
   question is parked in `data/pending/` for this Claude Code session to answer.
   `docs/safety.md` explains `claude-code` and `anthropic` for scheduled runs.

7. **Decide where work comes from.** Alone, leave `intake.mode: auto` (it reads your
   mailbox). With the router (`inbox-router-ai`), both repos point `handoff.dir` at the
   same folder; `python3 tools/handoff.py init` creates it. `docs/integrations.md` has
   the folder layout.

8. **Re-check.**
   ```bash
   make doctor
   ```
   Then move on to `workflows/10-quote.md`.
