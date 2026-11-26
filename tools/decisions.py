"""tools/decisions.py - what happens after a person decides, and the send step.

- `after_decision()`: called by tools/review.py after approve, edit or reject. It keeps
  the local `quotes` table, the shared `quotes/` file and the handoff `done/` file in step.
- `send_approved()`: sends approved drafts from the mailbox each email arrived on, then
  records the sent message (`threads/`, `quotes/`, `done/`). In `mode: shadow` the guard
  blocks every send, so this is a no-op that keeps the approvals.

Shared-folder rules (contract 12.7): in shadow mode the quote file is written at
approval with `"shadow": true`; in live mode it is written after the send.
"""

from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import Settings  # noqa: E402
from core.log import get_logger  # noqa: E402
from core.review import WriteBlocked  # noqa: E402
from core.store import Item, Store  # noqa: E402
from tools import handoff as ho  # noqa: E402
from tools import intake  # noqa: E402
from tools.pipeline import local_quote, quote_for_item, set_quote_status  # noqa: E402

log = get_logger("decisions")


def build_quote_file(settings: Settings, store: Store, item: Item, *, sent_at: str,
                     shadow: bool, sent_message_id: str = "") -> dict | None:
    """The `quotes/<quote_id>.json` body (contract 12.7) for an item with a quote."""
    draft = item.draft or {}
    quote_id = draft.get("quote_id") or ""
    row = local_quote(store, quote_id) if quote_id else quote_for_item(store, item.id)
    if not row:
        return None
    payload = item.payload or {}
    sent = ho.parse_iso(sent_at) or ho.utcnow()
    hours = int(settings.agent_get("enquiry.quote_valid_hours", 48))
    return {
        "quote_id": row["quote_id"], "agent": ho.agent_code(settings), "status": "open",
        "shadow": shadow, "guest_email": row["guest_email"], "guest_name": row["guest_name"],
        "language": draft.get("language", ""),
        "mailbox_address": (payload.get("mailbox") or {}).get("address", ""),
        "thread_id": payload.get("thread_id", ""), "sent_message_id": sent_message_id,
        "subject": draft.get("subject") or row["subject"], "sent_at": ho.iso(sent),
        "valid_until": ho.iso(sent + timedelta(hours=hours)), "check_in": row["check_in"],
        "check_out": row["check_out"], "total": float(row["total"]), "currency": row["currency"],
        "summary": row.get("summary") or draft.get("summary", ""),
    }


def _handoff_id(item: Item) -> str:
    return str((item.payload or {}).get("handoff_id") or "")


def _update_done(settings: Settings, item: Item, outcome: str, summary: str) -> None:
    hid = _handoff_id(item)
    if hid:
        ho.update_done(hid, {"outcome": outcome, "review_status": item.review_status,
                             "summary": summary, "item_id": item.id,
                             "quote_id": (item.draft or {}).get("quote_id", "")},
                       note=f"{outcome}: {summary}"[:200], settings=settings)


def after_decision(settings: Settings, store: Store, item: Item, decision: str,
                   note: str = "") -> None:
    """`decision` is approved, edited or rejected. Never sends anything itself."""
    quote_id = (item.draft or {}).get("quote_id") or ""
    if decision == "rejected":
        if quote_id:
            set_quote_status(store, quote_id, "rejected")
        _update_done(settings, item, "skipped", f"rejected by the team: {note}".strip(": "))
        return
    if quote_id:
        set_quote_status(store, quote_id, "approved")
        if settings.mode == "shadow":
            body = build_quote_file(settings, store, item,
                                    sent_at=ho.iso(ho.utcnow()), shadow=True)
            if body:
                ho.write_quote(body, settings)
    _update_done(settings, item, "drafted", f"{decision} by the team (nothing sent in {settings.mode})")


def _record_sent(settings: Settings, store: Store, item: Item, message_id: str) -> None:
    draft = item.draft or {}
    quote_id = draft.get("quote_id") or ""
    sent_at = ho.iso(ho.utcnow())
    if quote_id:
        body = build_quote_file(settings, store, item, sent_at=sent_at, shadow=False,
                                sent_message_id=message_id)
        if body:
            ho.write_quote(body, settings)
            set_quote_status(store, quote_id, "sent", sent_at=sent_at,
                             sent_message_id=message_id, valid_until=body["valid_until"])
    ho.register_thread(message_id, ho.agent_code(settings), item.id, quote_id, settings)
    _update_done(settings, item, "sent", f"sent from {(item.payload or {}).get('mailbox', {}).get('address', '')}")


def send_approved(settings: Settings, store: Store, limit: int = 20) -> dict:
    """Send approved or edited drafts, threaded, from the mailbox they arrived on."""
    stats = {"sent": 0, "blocked": 0, "failed": 0}
    for item in store.claim_for_send(limit=limit):
        payload = item.payload or {}
        draft = item.draft or {}
        mailbox = intake.mailbox_by_name(settings, (payload.get("mailbox") or {}).get("name", ""))
        adapter = intake.email_adapter_for(settings, mailbox)
        to = (draft.get("to") or [payload.get("from_email", "")])[0]
        try:
            result = adapter.send(to, draft.get("subject", ""), draft.get("body", ""),
                                  reply_to_message_id=payload.get("message_id_header") or None,
                                  item=item)
        except WriteBlocked as exc:
            store.transition(item.id, "approved", "agent", {"blocked": str(exc)[:200]})
            print(f"blocked {item.id} (approval kept): {str(exc).splitlines()[0]}")
            stats["blocked"] += 1
            continue
        except Exception as exc:  # noqa: BLE001 - record, never crash the batch
            store.mark_send_failed(item.id, str(exc))
            print(f"failed {item.id}: {exc}")
            stats["failed"] += 1
            continue
        message_id = str(result.get("message_id") or "")
        sent_item = store.mark_sent(item.id, message_id)
        _record_sent(settings, store, sent_item, message_id)
        print(f"sent {item.id}")
        stats["sent"] += 1
    return stats
