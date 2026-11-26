#!/usr/bin/env python3
"""tools/demo.py - the whole loop on the bundled fixtures, zero credentials.

    make demo
    python3 tools/demo.py

Forces `llm.provider=mock`, `mode=shadow` and the mock adapters, whatever config/hotel.yaml
says. It runs against its own database (data/demo/demo.db) and its own handoff folder
(data/demo/handoff), so every `make demo` shows the same result and never touches your
data. It approves one draft to show the quote record the follow-up agent would read; in
shadow that records a decision and sends nothing.

Prints the line every check reads:

    DEMO OK — 10 items processed, 6 drafted, 0 sent (shadow)
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, load_settings, sub_data_dir  # noqa: E402
from core.log import summary_line  # noqa: E402
from core.review import approve  # noqa: E402
from tools import decisions  # noqa: E402
from tools import handoff as ho  # noqa: E402
from tools.pipeline import open_store, validate_config  # noqa: E402
from tools.run import run_pass  # noqa: E402


def main() -> int:
    try:
        settings = load_settings(demo=True)
        validate_config(settings)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    demo_dir = sub_data_dir("demo")
    for stale in (demo_dir / "demo.db", ):
        if stale.exists():
            stale.unlink()
    shutil.rmtree(demo_dir / "handoff", ignore_errors=True)
    ho.init_folder(settings)
    store = open_store(settings, path=demo_dir / "demo.db")

    print("Inbox Enquiry AI demo - sample emails from fixtures/inbound/ for a made-up hotel,")
    print("rates from fixtures/hotel/rates.csv. Sample data only.\n")
    code, stats = run_pass(settings, store, store, limit=50, provider="mock")
    if code != 0 or not stats["processed"]:
        print("no fixtures found in fixtures/inbound/ - nothing to demo", file=sys.stderr)
        return 1

    priced = [i for i in store.list_items(status="pending_review", kind="email")
              if (i.draft or {}).get("quote_id")]
    first = min(priced, key=lambda i: i.draft["quote_id"], default=None)
    if first is not None:
        print(f"\nThe first priced draft ({first.draft['quote_id']}):\n")
        print("   " + first.draft["body"].replace("\n", "\n   "))
        item = approve(store, first.id, note="demo approval")
        decisions.after_decision(settings, store, item, "approved")
        files = sorted((ho.handoff_dir(settings) / "quotes").glob("Q-*.json"))
        if files:
            body = json.loads(files[0].read_text(encoding="utf-8"))
            print(f"\nApproved in shadow mode: nothing was sent. The quote record for the "
                  f"follow-up agent:\n   {files[0].relative_to(REPO_ROOT)}  status={body['status']} "
                  f"shadow={body['shadow']} total={body['total']:g} {body['currency']}")
    print(f"\n{stats['needs_human']} of {stats['drafted']} drafts need a person to look first "
          "(see docs/safety.md).")
    print("Nothing was sent: mode is shadow, and the demo never calls send().")
    print("Next: `make review` to see the drafts, or read workflows/10-quote.md.\n")
    print(f"DEMO OK — {summary_line(stats, settings.mode)}")
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
