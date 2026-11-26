#!/usr/bin/env python3
"""tools/review.py - work the review queue and the quote list.

    python3 tools/review.py list [--status pending_review] [--limit 50]
    python3 tools/review.py show <id> [--json]
    python3 tools/review.py approve <id> [--note "..."]
    python3 tools/review.py edit <id> --body-file draft.txt [--subject "..."] [--note "..."]
    python3 tools/review.py reject <id> --reason "wrong tone"
    python3 tools/review.py retry <id>            # re-queue a failed send
    python3 tools/review.py send                  # send what is approved (live mode only)
    python3 tools/review.py stale                 # go-live step: clear the shadow-era queue
    python3 tools/review.py quotes [--status open]
    python3 tools/review.py close-quote <quote_id> --reason "guest booked by phone"

Only this tool writes `approved`, `edited` and `rejected`. Approving in `mode: shadow`
records the decision (and the quote record for the follow-up agent, marked shadow);
it sends nothing. See docs/safety.md.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.adapters.base import AdapterError  # noqa: E402
from core.config import ConfigError, load_settings  # noqa: E402
from core.review import (WriteBlocked, approve, edit, list_queue, reject, retry,  # noqa: E402
                         show, stale_backlog)
from core.store import StoreError  # noqa: E402
from tools import decisions  # noqa: E402
from tools import handoff as ho  # noqa: E402
from tools.pipeline import local_quote, open_store, set_quote_status, validate_config  # noqa: E402


def _line(item) -> str:
    draft = item.draft or {}
    payload = item.payload or {}
    sample = "[SAMPLE] " if item.is_sample else ""
    qid = draft.get("quote_id") or "-"
    return (f"  {item.id[:8]}  {item.review_status:<14} {draft.get('mode', '-'):<12} {qid:<21} "
            f"{sample}{str(payload.get('subject', ''))[:44]}")


def _resolve(store, ident: str):
    """Accept a full id or the 8-character prefix `list` prints."""
    item = store.get_item(ident)
    if item is not None:
        return item
    rows = store.db.execute("SELECT id FROM items WHERE id LIKE ?", (ident + "%",)).fetchall()
    if len(rows) == 1:
        return store.get_item(rows[0]["id"])
    raise KeyError(f"no item {ident}" if not rows else f"{ident} matches {len(rows)} items")


def cmd_list(store, settings, args) -> int:
    items = list_queue(store, status=args.status, kind="email", limit=args.limit)
    if not items:
        print("Nothing is waiting for you.")
        return 0
    print(f"{len(items)} item(s) waiting:\n")
    print(f"  {'id':<8}  {'status':<14} {'kind':<12} {'quote':<21} subject")
    for item in items:
        print(_line(item))
    print("\nRun `python3 tools/review.py show <id>` for the full draft.")
    return 0


def cmd_show(store, settings, args) -> int:
    item = _resolve(store, args.id)
    if args.json:
        print(json.dumps(show(store, item.id), indent=2, ensure_ascii=False, default=str))
        return 0
    draft, payload = item.draft or {}, item.payload or {}
    print(f"item     {item.id}   status {item.review_status}   intent {item.intent}"
          f"{'   [SAMPLE DATA]' if item.is_sample else ''}")
    print(f"from     {payload.get('from_name', '')} <{payload.get('from_email', '')}>")
    print(f"mailbox  {(payload.get('mailbox') or {}).get('address', '')}")
    print(f"guest    {str(payload.get('subject', ''))!r}\n         "
          + str(payload.get('body_text', '')).replace("\n", "\n         "))
    if draft:
        print(f"\nDRAFT ({draft.get('mode')}, {draft.get('language')})  subject: {draft.get('subject')}")
        print("-" * 60 + f"\n{draft.get('body', '')}\n" + "-" * 60)
        for line in draft.get("log", []):
            print(f"  engine: {line}")
        for reason in draft.get("reasons", []):
            print(f"  NEEDS A PERSON: {reason}")
        for problem in draft.get("amount_problems", []):
            print(f"  amount check: {problem}")
    return 0


def _after(settings, store, item, decision, note=""):
    decisions.after_decision(settings, store, store.get_item(item.id) or item, decision, note)


def cmd_approve(store, settings, args) -> int:
    item = approve(store, _resolve(store, args.id).id, note=args.note or "")
    _after(settings, store, item, "approved", args.note or "")
    print(f"approved {item.id[:8]} - now in the send queue"
          + (" (mode is shadow: recorded, nothing will be sent)" if settings.mode == "shadow" else ""))
    return 0


def cmd_edit(store, settings, args) -> int:
    item = _resolve(store, args.id)
    body = Path(args.body_file).read_text(encoding="utf-8")
    new_draft = dict(item.draft or {})
    new_draft["body"] = body
    if args.subject:
        new_draft["subject"] = args.subject
    item = edit(store, item.id, new_draft, note=args.note or "")
    _after(settings, store, item, "edited", args.note or "")
    print(f"edited {item.id[:8]} - now in the send queue")
    return 0


def cmd_reject(store, settings, args) -> int:
    item = reject(store, _resolve(store, args.id).id, reason=args.reason or "")
    _after(settings, store, item, "rejected", args.reason or "")
    print(f"rejected {item.id[:8]}")
    return 0


def cmd_retry(store, settings, args) -> int:
    item = retry(store, _resolve(store, args.id).id)
    print(f"queued {item.id[:8]} for another send attempt")
    return 0


def cmd_send(store, settings, args) -> int:
    stats = decisions.send_approved(settings, store, limit=args.limit)
    if not any(stats.values()):
        print("Nothing approved or edited is waiting to send.")
        return 0
    print(f"\n{stats['sent']} sent, {stats['blocked']} blocked, {stats['failed']} failed.")
    return 0 if stats["failed"] == 0 else 1


def cmd_quotes(store, settings, args) -> int:
    rows = store.db.execute("SELECT * FROM quotes ORDER BY created_at DESC LIMIT 100").fetchall()
    print("Quotes in the local store:")
    for r in rows:
        print(f"  {r['quote_id']}  {r['status']:<9} {r['check_in']} to {r['check_out']}  "
              f"{r['total']:g} {r['currency']}  {r['guest_email']}")
    if not rows:
        print("  none yet")
    shared = ho.read_quotes(args.status, settings)
    print(f"\nShared folder ({ho.shown_dir(settings)}): {len(shared)} {args.status or 'all'} quote(s)")
    for q in shared:
        print(f"  {q['quote_id']}  {q['status']:<9}{' [shadow]' if q.get('shadow') else ''}  "
              f"sent {q.get('sent_at', '')}")
    return 0


def cmd_close_quote(store, settings, args) -> int:
    if local_quote(store, args.quote_id) is None and not ho.folder_ready(settings):
        print(f"error: no quote {args.quote_id}", file=sys.stderr)
        return 1
    if local_quote(store, args.quote_id):
        set_quote_status(store, args.quote_id, "closed")
    done = ho.update_quote(args.quote_id, settings, status="closed",
                           closed_reason=args.reason or "closed by a person")
    print(f"closed {args.quote_id}" + ("" if done else " (local store only; no shared file)"))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("list", help="what is waiting for a person")
    p.add_argument("--status", default=None)
    p.add_argument("--limit", type=int, default=50)
    p = sub.add_parser("show", help="full detail for one item")
    p.add_argument("id")
    p.add_argument("--json", action="store_true")
    for name, text in (("approve", "approve the draft unchanged"), ("retry", "re-queue a failed send")):
        p = sub.add_parser(name, help=text)
        p.add_argument("id")
        if name == "approve":
            p.add_argument("--note", default="")
    p = sub.add_parser("edit", help="rewrite the draft, then queue it")
    p.add_argument("id")
    p.add_argument("--body-file", required=True)
    p.add_argument("--subject", default=None)
    p.add_argument("--note", default="")
    p = sub.add_parser("reject", help="discard the draft")
    p.add_argument("id")
    p.add_argument("--reason", "--note", dest="reason", default="")
    p = sub.add_parser("send", help="send everything approved or edited (live mode)")
    p.add_argument("--limit", type=int, default=20)
    sub.add_parser("stale", help="go-live step: mark everything un-sent as stale")
    p = sub.add_parser("quotes", help="list quotes (local store and shared folder)")
    p.add_argument("--status", default="open")
    p = sub.add_parser("close-quote", help="close an open quote")
    p.add_argument("quote_id")
    p.add_argument("--reason", default="")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
        validate_config(settings)
        store = open_store(settings)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    try:
        if args.command == "stale":
            moved = stale_backlog(store)
            print(f"marked {len(moved)} item(s) stale. Nothing from before go-live will be sent.")
            return 0
        handler = {"list": cmd_list, "show": cmd_show, "approve": cmd_approve, "edit": cmd_edit,
                   "reject": cmd_reject, "retry": cmd_retry, "send": cmd_send,
                   "quotes": cmd_quotes, "close-quote": cmd_close_quote}[args.command]
        return handler(store, settings, args)
    except KeyError as exc:
        print(f"error: {exc.args[0]}", file=sys.stderr)
        return 1
    except (StoreError, WriteBlocked, AdapterError, ho.HandoffError) as exc:
        print(f"cannot do that: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
