# Workflow: troubleshooting

Start with `make doctor`. Every `FAIL` line says what to fix.

| Symptom | Likely cause | Fix |
|---|---|---|
| `make demo` does not print `DEMO OK` | Python older than 3.11, or dependencies missing | `make setup`; `python3 -V` must show 3.11 or newer |
| `handoff folder ../inbox-handoff not found: ...` | `intake.mode: handoff` but no folder | Run `python3 tools/handoff.py init`, start `inbox-router-ai`, or set `intake.mode: imap` |
| Prints `intake: imap (no router heartbeat)` and you expected the router | The router heartbeat is older than `handoff.router_stale_minutes` | Run the router; `python3 tools/handoff.py status` shows the folder |
| `config error: ... autonomy.quote_reply is 'send'` | A guest-facing action was set to send | Set it back to `draft`. Every guest-facing action is locked to draft in v1 |
| Every item says `[SAMPLE]` | `systems.pms.adapter` or `systems.email.adapter` is still `mock` | Connect your systems (`docs/integrations.md`) |
| Exit code 3 | An `interactive` prompt is parked in `data/pending/` | Answer it as `CLAUDE.md` says, then run the same command again |
| Every draft is `needs_human` with "draft price mismatch" | The model wrote an amount that is not in the engine's numbers, or left out a total | Read `amount_problems` in `show`. If it repeats, tighten `prompts/reply.md` or switch the model |
| "no rate data for these dates" | `rates.csv` does not cover the dates asked | Re-export `rates.csv` further ahead |
| "no availability within 7 days" | Sold out on the dates and on every nearby stay | A person answers. Nothing to fix |
| A quote shows the wrong room types | `rooms.csv` `max_occupancy`, or the `closed` / `available` columns | Check one night in `rates.csv` by hand; `show` prints the reasoning for each room type |
| The guest wrote in another language and the draft is English | The language is not in `hotel.languages` | Add it to `hotel.languages` and add that language to `knowledge/` if you want drafts in it |
| An email was never quoted | It was skipped. `show <id>` or the run output gives the reason (auto mail, newsletter, other topic, claimed by another agent) | Nothing is lost: the mailbox is only read, never changed |
| `blocked: send_email` when you send | `mode: shadow` | That is the guard working. See `workflows/90-go-live.md` |
| Two agents drafted on one email | The shared folder is not shared (different `handoff.dir` values) | Point every repo at the same folder |

Logs: `data/logs/*.jsonl` has every decision with its run id. Reset the agent's memory with
`make clean`. It keeps `data/imports/`, your config and `.env`.
