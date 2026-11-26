"""tools/intake.py - turn mail into one normal "inbound" dict, from either source.

Two sources, one shape (contract section 12.1):

- `imap` mode: `fetch_imap()` reads the mailboxes listed under `mailboxes:` in
  config/agent.yaml (or the fixtures, with the mock adapter), read-only.
- `handoff` mode: `from_handoff()` reads a file the router wrote.

`inbound` is a plain dict. `dedup_key` is its identity in both modes, so the same
email can never become two items. `prefilter()` is the shared pre-LLM filter of
section 12.8 (auto mail, our own mail, newsletters).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.adapters import get_email  # noqa: E402
from core.adapters.base import KEPT_HEADERS, AdapterError, save_attachments  # noqa: E402
from core.config import Settings, repo_root, sub_data_dir  # noqa: E402
from core.redact import redact  # noqa: E402
from tools.handoff import Handoff, dedup_key  # noqa: E402

QUOTE_ID_RE = re.compile(r"\bQ-[A-Z]{3}-\d{8}-\d{4}\b")
AUTO_SUBJECT_RE = re.compile(
    r"^\s*(auto(matic)?[ -]?reply|out of office|undeliverable|delivery status notification"
    r"|mail delivery failed)", re.IGNORECASE)


# --------------------------------------------------------------------------
# mailboxes
# --------------------------------------------------------------------------
def mailboxes(settings: Settings) -> list[dict]:
    """`mailboxes:` from agent.yaml, or one mailbox from hotel.yaml as a fallback."""
    raw = settings.agent_get("mailboxes", None)
    out = []
    for entry in raw if isinstance(raw, list) else []:
        if isinstance(entry, dict) and entry.get("address"):
            out.append({"name": str(entry.get("name") or entry["address"].split("@")[0]),
                        "address": str(entry["address"]).lower(),
                        "env_prefix": str(entry.get("env_prefix") or "")})
    if not out:
        address = str(settings.systems.email.get("mailbox", "") or settings.hotel.email)
        out.append({"name": "reservations", "address": address.lower(), "env_prefix": ""})
    return out


def own_addresses(settings: Settings) -> set[str]:
    addresses = {m["address"] for m in mailboxes(settings)}
    if settings.hotel.email:
        addresses.add(settings.hotel.email.lower())
    return addresses


def email_adapter_for(settings: Settings, mailbox: dict):
    """The adapter that reads and replies on one mailbox.

    `imap` builds one adapter per mailbox (credentials from `<env_prefix>EMAIL_PASSWORD`
    and friends). Other adapters (mock, gmail) serve the first mailbox only.
    """
    if settings.systems.email.adapter == "imap":
        from core.adapters.email_imap import ImapEmail
        return ImapEmail.for_mailbox(settings, env_prefix=mailbox["env_prefix"],
                                     name=mailbox["name"], address=mailbox["address"])
    return get_email(settings)


def mailbox_by_name(settings: Settings, name: str) -> dict:
    for box in mailboxes(settings):
        if box["name"] == name:
            return box
    return mailboxes(settings)[0]


# --------------------------------------------------------------------------
# reading one message
# --------------------------------------------------------------------------
def headers_of(msg: Any) -> dict:
    """The kept headers of an EmailMessage; a header the mail lacks is ''."""
    extra = getattr(msg, "extra", None) or {}
    given = extra.get("headers") if isinstance(extra, dict) else None
    headers = {h: "" for h in KEPT_HEADERS}
    if isinstance(given, dict):
        headers.update({k: str(v or "") for k, v in given.items()})
    elif isinstance(extra, dict):                       # fixture JSON: flat snake_case keys
        for header in KEPT_HEADERS:
            flat = header.lower().replace("-", "_")
            if extra.get(flat) not in (None, ""):
                headers[header] = str(extra[flat])
    if not headers["Message-ID"]:
        headers["Message-ID"] = str(getattr(msg, "message_id_header", "") or "")
    if not headers["In-Reply-To"]:
        headers["In-Reply-To"] = str(getattr(msg, "in_reply_to", "") or "")
    if not headers["References"]:
        headers["References"] = str(getattr(msg, "references", "") or "")
    return headers


def _is_auto(headers: dict) -> bool:
    auto = headers.get("Auto-Submitted", "").strip().lower()
    return bool(auto and auto != "no")


def from_message(settings: Settings, msg: Any, mailbox: dict, *, save: bool) -> dict:
    """Normalise one EmailMessage. `save=False` (dry-run) keeps attachments in memory only."""
    headers = headers_of(msg)
    key = dedup_key(msg, mailbox["address"])
    rows = []
    attachments = list(getattr(msg, "attachments", None) or [])
    if attachments and save:
        dest = sub_data_dir("attachments") / key
        save_attachments(attachments, dest, relative_to=repo_root())
    for att in attachments:
        rows.append(att.to_dict())
    extra = getattr(msg, "extra", None) or {}
    if not rows and isinstance(extra, dict) and isinstance(extra.get("attachments"), list):
        rows = [dict(r) for r in extra["attachments"] if isinstance(r, dict)]
    return {
        "mode": "imap", "dedup_key": key, "handoff_id": "",
        "mailbox": {"name": mailbox["name"], "address": mailbox["address"]},
        "message_id_header": headers["Message-ID"],
        "thread_id": str(getattr(msg, "thread_id", "") or headers["Message-ID"]),
        "in_reply_to": headers["In-Reply-To"], "references": headers["References"],
        "from_email": str(msg.from_email or "").lower(), "from_name": str(msg.from_name or ""),
        "to": list(msg.to or []), "cc": list(msg.cc or []), "subject": str(msg.subject or ""),
        "received_at": str(msg.received_at or ""),
        "body_text": redact(str(msg.body_text or "")) or "",
        "auto_submitted": _is_auto(headers), "language": "", "attachments": rows,
        "headers": headers, "route": None,
    }


def from_handoff(ho: Handoff) -> dict:
    """Normalise a handoff file (the router already redacted the body)."""
    email = ho.email
    route = ho.route
    return {
        "mode": "handoff", "dedup_key": ho.dedup_key, "handoff_id": ho.handoff_id,
        "mailbox": {"name": str(ho.mailbox.get("name", "")),
                    "address": str(ho.mailbox.get("address", "")).lower()},
        "message_id_header": str(email.get("message_id_header", "")),
        "thread_id": str(email.get("thread_id", "")),
        "in_reply_to": str(email.get("in_reply_to", "")),
        "references": str(email.get("references", "")),
        "from_email": str(email.get("from_email", "")).lower(),
        "from_name": str(email.get("from_name", "")),
        "to": list(email.get("to") or []), "cc": list(email.get("cc") or []),
        "subject": str(email.get("subject", "")),
        "received_at": str(email.get("received_at", "")),
        "body_text": redact(str(email.get("body_text", ""))) or "",
        "auto_submitted": bool(email.get("auto_submitted")),
        "language": str(email.get("language", "")),
        "attachments": list(email.get("attachments") or []),
        "headers": {}, "route": dict(route) if route else None,
    }


def fetch_imap(settings: Settings, *, limit: int = 20) -> list[tuple[dict, Any]]:
    """Unread mail from every mailbox as `(mailbox, EmailMessage)`. Read-only."""
    out: list[tuple[dict, Any]] = []
    for box in mailboxes(settings):
        adapter = email_adapter_for(settings, box)
        try:
            messages = adapter.fetch_unread(limit=limit)
        except AdapterError:
            raise
        out += [(box, m) for m in messages]
        if settings.systems.email.adapter != "imap":
            break                                        # one adapter serves one mailbox
    return out


# --------------------------------------------------------------------------
# the shared prefilter (section 12.8)
# --------------------------------------------------------------------------
def prefilter(settings: Settings, inbound: dict, *, thread_hit: bool = False) -> str:
    """Return why the email is ignored, or '' to keep it. Runs before any model call."""
    headers = inbound.get("headers") or {}
    sender = str(inbound.get("from_email", "")).lower()
    domain = sender.rsplit("@", 1)[-1]
    ota = {str(d).lower() for d in (settings.agent_get("ota.sender_domains", []) or [])}
    if domain not in ota:
        if (_is_auto(headers) or inbound.get("auto_submitted") or headers.get("X-Autoreply")
                or headers.get("X-Autorespond")
                or headers.get("Precedence", "").strip().lower() in ("bulk", "junk", "list")
                or AUTO_SUBJECT_RE.search(str(inbound.get("subject", "")))):
            return "automatic mail (auto-reply, bounce or bulk)"
    if sender in own_addresses(settings):
        return "our own mail (sent from a hotel mailbox)"
    if headers.get("List-Unsubscribe") and not thread_hit:
        return "newsletter (List-Unsubscribe header, not in one of our threads)"
    return ""


def reply_ids(inbound: dict) -> list[str]:
    """Message-IDs this email answers: In-Reply-To first, then References."""
    ids = [inbound.get("in_reply_to", "")] + str(inbound.get("references", "")).split()
    return [i for i in ids if i and i.strip()]


def quote_id_in(inbound: dict) -> str:
    match = QUOTE_ID_RE.search(f"{inbound.get('subject', '')}\n{inbound.get('body_text', '')}")
    return match.group(0) if match else ""
