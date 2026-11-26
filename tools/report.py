#!/usr/bin/env python3
"""tools/report.py - what the Quoter did, how your team treated it, and what it cost.

    make report
    python3 tools/report.py [--days 30]

Counts come from data/agent.db. Nothing here knows whether a guest booked: that is the
follow-up agent's job (it reads the quote records). This report answers "how much work
did the Quoter take off the inbox, and did the team trust it?".
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, load_settings  # noqa: E402
from tools.pipeline import open_store  # noqa: E402


def _minutes(a: str, b: str) -> float | None:
    try:
        return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 60
    except (TypeError, ValueError):
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=30)
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    store = open_store(settings)
    since = (datetime.now(timezone.utc) - timedelta(days=args.days)).isoformat()
    rows = store.db.execute("SELECT * FROM items WHERE kind='email' AND created_at >= ?",
                            (since,)).fetchall()
    by = {}
    for r in rows:
        by[r["review_status"]] = by.get(r["review_status"], 0) + 1
    drafted = sum(by.get(s, 0) for s in ("pending_review", "needs_human", "approved", "edited",
                                         "sending", "sent", "rejected", "stale", "failed"))
    decided = by.get("approved", 0) + by.get("edited", 0) + by.get("sent", 0)
    edited = store.db.execute(
        "SELECT COUNT(DISTINCT source_item) AS n FROM learnings WHERE after != '' AND ts >= ?",
        (since,)).fetchone()["n"]
    quotes = store.db.execute("SELECT status, COUNT(*) AS n FROM quotes WHERE created_at >= ? "
                              "GROUP BY status", (since,)).fetchall()
    waits = [m for r in rows if r["review_status"] in ("approved", "edited", "sent")
             for m in [_minutes(r["created_at"], r["updated_at"])] if m is not None]
    usage = store.usage_totals(since)
    print(f"Inbox Enquiry AI - last {args.days} days (mode: {settings.mode})\n")
    print(f"  emails seen                {len(rows)}")
    print(f"  not ours / filtered        {by.get('skipped', 0)}   (auto mail, newsletters, groups, other topics)")
    print(f"  drafts prepared            {drafted}")
    print(f"  needs a person first       {by.get('needs_human', 0)}")
    print(f"  approved or edited         {decided}")
    print(f"  rejected                   {by.get('rejected', 0)}")
    if decided:
        print(f"  edit rate                  {100 * edited / max(decided, 1):.0f}% of decided drafts "
              "were rewritten")
    if waits:
        print(f"  draft to decision          {sum(waits) / len(waits):.0f} min on average")
    print(f"  sent                       {by.get('sent', 0)}   (shadow mode never sends)")
    print("\n  quotes by status           " + (", ".join(f"{r['status']} {r['n']}" for r in quotes) or "none"))
    print(f"\n  model calls                {usage['calls']}  "
          f"({usage['input_tokens']} in / {usage['output_tokens']} out tokens)")
    if usage["cost_usd"]:
        print(f"  API spend                  ${usage['cost_usd']:.2f}")
    print("\n  To see whether quotes turned into bookings, use the follow-up agent's report.")
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
