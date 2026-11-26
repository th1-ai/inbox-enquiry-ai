#!/usr/bin/env python3
"""tools/run.py - the Quoter's main loop: intake -> gate -> extract -> price -> draft -> queue.

    python3 tools/run.py --once
    python3 tools/run.py --watch
    python3 tools/run.py --once --dry-run
    python3 tools/run.py --once --limit 5 --provider mock

One pass: take work from the router's handoff queue or from your own mailboxes
(`intake.mode`), skip what was seen before, and queue a priced draft for a person.
It never sends on its own: drafts wait in the review queue (workflows/80-review.md),
and `mode: shadow` blocks every send anyway. In live mode, approved drafts are sent
at the end of the pass.

`--dry-run` computes and prints, writes no handoff file, no claim and no heartbeat,
and keeps its work in memory. The only trace is one `runs` row.

Exit codes: 0 ok, 3 waiting on an `interactive` answer, 1 a real error.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.adapters.base import AdapterError  # noqa: E402
from core.config import ConfigError, Settings, load_settings  # noqa: E402
from core.llm import LLMError, LLMPendingInteractive  # noqa: E402
from core.log import Run, get_logger, summary_line  # noqa: E402
from core.review import WriteBlocked  # noqa: E402
from core.store import Store, StoreError  # noqa: E402
from tools import decisions, intake  # noqa: E402
from tools import handoff as ho  # noqa: E402
from tools.pipeline import (Outcome, PipelineError, open_store, process_inbound,  # noqa: E402
                            rate_source, validate_config)

log = get_logger("run")
STATS = ("processed", "drafted", "needs_human", "sent", "skipped", "returned")


def _result_for(outcome: Outcome) -> dict:
    item = outcome.item
    status = item.review_status if item else ""
    kind = {"pending_review": "drafted", "needs_human": "needs_human", "skipped": "skipped",
            "sent": "sent", "approved": "drafted", "edited": "drafted"}.get(status, "drafted")
    quote_id = outcome.quote_id or ((item.draft or {}).get("quote_id", "") if item else "")
    return {"outcome": kind, "item_id": item.id if item else "", "review_status": status,
            "summary": outcome.summary or outcome.outcome, "quote_id": quote_id}


def _count(stats: dict, outcome: Outcome) -> None:
    if not outcome.did_work:
        return
    stats["processed"] += 1
    if outcome.outcome == "returned":
        stats["returned"] += 1
    elif outcome.outcome == "skipped":
        stats["skipped"] += 1
    else:
        stats["drafted"] += 1
        if outcome.outcome == "needs_human":
            stats["needs_human"] += 1


def _show(label: str, outcome: Outcome) -> None:
    if not outcome.did_work:
        return
    tail = f" ({outcome.quote_id})" if outcome.quote_id else ""
    why = f": {outcome.summary}" if outcome.outcome in ("skipped", "returned") else ""
    print(f"  {label} -> {outcome.outcome}{tail}{why}")


def run_pass(settings: Settings, store: Store, work: Store, *, limit: int,
             provider: str | None, say=print) -> tuple[int, dict]:
    """One pass over the chosen intake. `work` is the store items are written to
    (an in-memory twin on --dry-run); `store` is the real one used for dedup."""
    stats = {k: 0 for k in STATS}
    mode, why = ho.resolve_intake_detail(settings)
    say(f"intake: {mode} ({why})")
    src = rate_source(settings)
    if mode == "handoff":
        for handoff in ho.claim_next(ho.agent_code(settings), settings, limit):
            inbound = intake.from_handoff(handoff)
            if settings.dry_run and store.already_processed("email", [inbound["dedup_key"]]):
                continue
            outcome = _one(settings, store, work, inbound, src, provider)
            if outcome is None:
                return 3, stats
            _count(stats, outcome)
            _show(inbound["subject"][:48], outcome)
            if outcome.item is not None and not settings.dry_run:
                if outcome.outcome == "returned":
                    ho.return_to_router(handoff, outcome.return_reason or outcome.summary, settings)
                else:
                    ho.finish(handoff, _result_for(outcome), settings)
    else:
        for box, msg in intake.fetch_imap(settings, limit=limit):
            key = ho.dedup_key(msg, box["address"])
            if store.already_processed("email", [key]):
                continue
            inbound = intake.from_message(settings, msg, box, save=not settings.dry_run)
            outcome = _one(settings, store, work, inbound, src, provider)
            if outcome is None:
                return 3, stats
            _count(stats, outcome)
            _show(f"{msg.id}: {inbound['subject'][:44]!r}", outcome)
    return 0, stats


def _one(settings, store, work, inbound, src, provider) -> Outcome | None:
    try:
        return process_inbound(settings, work, inbound, src, provider=provider, seq_store=store)
    except LLMPendingInteractive as exc:
        print(str(exc))
        return None


def one_pass(settings: Settings, store: Store, *, limit: int, provider: str | None) -> tuple[int, dict]:
    validate_config(settings)
    work = store
    if settings.dry_run:
        work = open_store(settings, path=":memory:")
    with Run("main", settings, store) as run:
        if settings.dry_run:
            run.stats["dry_run"] = True
        try:
            code, stats = run_pass(settings, store, work, limit=limit, provider=provider)
            ho.write_heartbeat(ho.agent_code(settings), settings)
            if code == 0 and settings.is_live:
                sent = decisions.send_approved(settings, store)
                stats["sent"] = sent["sent"]
            reaped = store.reap_stuck_sending()
            if reaped:
                log.warn("reaped stuck sends", count=len(reaped))
        finally:
            if work is not store:
                work.close()
        run.stats.update(stats)
    return code, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="run a single pass (default)")
    group.add_argument("--watch", action="store_true", help="keep running on the interval")
    parser.add_argument("--dry-run", action="store_true",
                        help="compute everything, write nothing, even in live mode")
    parser.add_argument("--limit", type=int, default=20, help="max emails per pass")
    parser.add_argument("--provider", default=None, help="override llm.provider for this run")
    parser.add_argument("--poll-seconds", type=int, default=None,
                        help="--watch interval (default 120)")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(provider=args.provider, dry_run=args.dry_run)
        validate_config(settings)
        store = open_store(settings)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    try:
        if args.watch:
            wait = args.poll_seconds or 120
            while True:
                code, stats = one_pass(settings, store, limit=args.limit, provider=args.provider)
                print(summary_line(stats, settings.mode))
                if code != 0:
                    return code
                time.sleep(wait)
        code, stats = one_pass(settings, store, limit=args.limit, provider=args.provider)
        print(summary_line(stats, settings.mode))
        return code
    except (AdapterError, ho.HandoffError) as exc:
        print(f"integration error: {exc}", file=sys.stderr)
        print("Run `make doctor` to see what is missing and how to fix it.", file=sys.stderr)
        return 1
    except (PipelineError, LLMError, StoreError, WriteBlocked, ConfigError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
