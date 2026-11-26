# Workflow: shadow to live

Objective: decide with the hotel whether approved quotes should really leave the mailbox, and
make the change safely. This is the hotel's decision, never the agent's. Do not raise it
until the checklist is true, and say plainly what changes.

## Checklist

- [ ] `make doctor` shows no `FAIL` line. The `mode` warning is expected until you flip it.
- [ ] `systems.pms.adapter: csv` (or a live PMS) is set, `rates.csv` and `rooms.csv` are your
      own and fresh. No `[SAMPLE]` marker appears in `make review`.
- [ ] At least 20 real quotes have been through the review queue, and the edit rate is under
      30 percent (`make report`).
- [ ] The price on every approved quote matched your own rate sheet, checked by hand.
- [ ] `knowledge/policies.md`, `knowledge/rate-rules.yaml` and `knowledge/property.md` are
      yours, not the samples.
- [ ] `knowledge/signature.md` exists, is edited, and keeps the AI disclosure line (EU AI
      Act Article 50; wording in `docs/safety.md`).
- [ ] Every mailbox in `config/agent.yaml` shows `ok` in `make doctor`, including the SMTP login.
- [ ] You know who looks at the review queue, and how often (the Quoter runs every 2 minutes;
      a quote that waits half a day loses its point).
- [ ] You ran `python3 tools/review.py stale` to clear the shadow-era queue (see below).

## Making the change

1. Clear the old queue. In shadow mode drafts and approvals piled up and were never sent:
   ```bash
   python3 tools/review.py stale
   ```
   Everything waiting, approved or edited becomes `stale`. Nothing old goes out by surprise.
2. Edit `config/hotel.yaml`:
   ```yaml
   mode: live
   ```
   `review.require_approval_for` must keep `send_email`. The tools refuse to start without it.
3. `make doctor`, then run one real pass and watch one send:
   ```bash
   make run ARGS="--limit 1"
   python3 tools/review.py list
   python3 tools/review.py approve <id>
   python3 tools/review.py send
   ```
4. Tell the hotel exactly what changed: an approved draft now leaves the mailbox it arrived on,
   threaded and signed. Drafts still never send themselves.

## Going back

Set `mode: shadow` in `config/hotel.yaml`, or `AGENT_MODE=shadow` in `.env` for one run. Every
outbound action stops on the next pass.
