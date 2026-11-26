#!/usr/bin/env python3
"""tools/handoff.py - the shared `inbox-handoff/1` folder contract (spec section 12).

Same module name and same public functions in all 9 Inbox Engine repos:

    dedup_key(msg, mailbox_address)        resolve_intake(settings)
    write_heartbeat(code)                  claim_email(dedup_key, owner, handoff_id)
    claim_next(code)                       finish(handoff, result)
    return_to_router(handoff, reason)      register_thread(message_id, agent, item_id, quote_id)
    write_quote(quote)                     read_quotes(status="open")
    update_quote(quote_id, **fields)

Every public function also accepts `settings=` (default: load the hotel's own).
Rules that hold everywhere in this file:

- Writes are atomic: stage in `tmp/`, flush, fsync, then `os.replace`.
- A claim is `os.rename` (handoff files) or `O_CREAT | O_EXCL` (claims).
- `--dry-run` (settings.dry_run) writes nothing: no claim, no rename, no heartbeat.
- Files in a folder that is not set up (no `CONTRACT`) are never created by accident;
  `python3 tools/handoff.py init` creates it on purpose.
- A file whose `contract` is not `inbox-handoff/1` is left untouched with one warning.

    python3 tools/handoff.py status     # what is in the folder
    python3 tools/handoff.py init       # create CONTRACT (and the folders) once
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, Settings, load_settings, repo_root  # noqa: E402
from core.log import get_logger  # noqa: E402

CONTRACT = "inbox-handoff/1"
AGENT_CODE = "enquiry"
SLUG = "inbox-enquiry-ai"
VERSION = "1.0.0"
ROUTER_OWNER = "inbox-router-ai"
QUOTE_CODES = {"enquiry": "ENQ", "groups": "GRP", "events": "EVT"}
DEFAULTS = {"dir": "../inbox-handoff", "router_stale_minutes": 15, "agent_stale_minutes": 60,
            "claim_timeout_minutes": 30, "ttl_hours": 4, "max_hops": 2, "retention_days": 30}

log = get_logger("handoff")


class HandoffError(RuntimeError):
    """A readable problem with the shared folder. The message is shown as is."""


# --------------------------------------------------------------------------
# the `result` object (spec 12.5). This block is byte-identical in all 9 repos.
# --------------------------------------------------------------------------
RESULT_KEYS = ("outcome", "by", "item_id", "review_status", "summary", "quote_id", "at")
OUTCOMES = ("drafted", "sent", "needs_human", "skipped", "failed")


def normalize_result(result: dict | None, by: str, at: str) -> dict:
    """Every key of spec 12.5 present; `item_id` is the core.store id as a string ("" = none).

    Unknown extra keys are kept. `at` is the time of this result.
    """
    out = {"outcome": "drafted", "by": by, "item_id": "", "review_status": "",
           "summary": "", "quote_id": "", **dict(result or {})}
    out["by"] = str(out.get("by") or by)
    out["item_id"] = "" if out.get("item_id") is None else str(out["item_id"])
    out["review_status"] = str(out.get("review_status") or "")
    out["summary"] = str(out.get("summary") or "")
    out["quote_id"] = str(out.get("quote_id") or "")
    out["at"] = at
    return out


def returned_result(reason: str, by: str, at: str) -> dict:
    """The `result` of a returned file: outcome `skipped`, the reason in `summary`."""
    return normalize_result({"outcome": "skipped", "review_status": "skipped",
                             "summary": reason[:300]}, by, at)


def forced_dir(settings: Any) -> str:
    """`INBOX_HANDOFF_DIR` from the environment wins over `handoff.dir`; ignored in `make demo`."""
    if getattr(settings, "demo", False):
        return ""
    return os.environ.get("INBOX_HANDOFF_DIR", "").strip()


# --------------------------------------------------------------------------
# settings, paths, time
# --------------------------------------------------------------------------
def _settings(settings: Settings | None) -> Settings:
    return settings if settings is not None else load_settings()


def cfg(settings: Settings | None = None) -> dict:
    """The `handoff:` block of agent.yaml merged over the contract defaults."""
    s = _settings(settings)
    block = s.agent_get("handoff", {}) or {}
    return {**DEFAULTS, **(block if isinstance(block, dict) else {})}


def agent_code(settings: Settings | None = None) -> str:
    return str(_settings(settings).agent_get("agent_code", AGENT_CODE) or AGENT_CODE)


def handoff_dir(settings: Settings | None = None) -> Path:
    """The shared folder. In `make demo` it is `data/demo/handoff`, never the real one."""
    s = _settings(settings)
    if s.demo:
        from core.config import sub_data_dir
        return sub_data_dir("demo") / "handoff"
    raw = forced_dir(s) or str(cfg(s)["dir"])
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (repo_root() / p).resolve()


def shown_dir(settings: Settings | None = None) -> str:
    return str(cfg(settings)["dir"])


def folder_ready(settings: Settings | None = None) -> bool:
    """True when `<dir>/CONTRACT` exists and names this contract version."""
    try:
        return (handoff_dir(settings) / "CONTRACT").read_text(encoding="utf-8").strip() == CONTRACT
    except OSError:
        return False


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def local_date(settings: Settings, when: datetime | None = None) -> str:
    """The calendar date in `hotel.timezone` (names the `done/<date>/` folder)."""
    from zoneinfo import ZoneInfo
    try:
        tz = ZoneInfo(settings.hotel.timezone)
    except Exception:  # noqa: BLE001 - unknown tz name: fall back to UTC
        tz = timezone.utc
    return (when or utcnow()).astimezone(tz).strftime("%Y-%m-%d")


def init_folder(settings: Settings | None = None) -> Path:
    """Create the folder, `CONTRACT` and the sub-folders. Never run implicitly."""
    s = _settings(settings)
    root = handoff_dir(s)
    for sub in ("tmp", "claims", "threads", "quotes", "attachments", "returned", "human",
                f"queue/{agent_code(s)}", f"claimed/{agent_code(s)}", f"done/{agent_code(s)}",
                "agents"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    contract = root / "CONTRACT"
    if not contract.exists():
        contract.write_text(CONTRACT + "\n", encoding="utf-8")
    return root


def _atomic_write(root: Path, target: Path, obj: Any) -> None:
    """Stage in `<root>/tmp`, fsync, then `os.replace` into `target`."""
    tmp_dir = root / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"{target.name}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, target)


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# --------------------------------------------------------------------------
# keys (computed identically in all 9 repos)
# --------------------------------------------------------------------------
def _sha16(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def bare_message_id(value: str) -> str:
    return (value or "").strip().strip("<>").strip().lower()


def _get(msg: Any, name: str, default: Any = "") -> Any:
    if isinstance(msg, dict):
        return msg.get(name, default)
    return getattr(msg, name, default)


def message_id_of(msg: Any) -> str:
    """The Message-ID header of an EmailMessage, an item payload or a handoff `email` block."""
    direct = _get(msg, "message_id_header", "") or _get(msg, "message_id", "")
    if direct:
        return str(direct)
    extra = _get(msg, "extra", {}) or {}
    headers = (extra.get("headers") if isinstance(extra, dict) else None) or {}
    return str(headers.get("Message-ID") or "")


def dedup_key(msg: Any, mailbox_address: str) -> str:
    """16 hex chars: sha256(lower(mailbox) + LF + lower(message-id without < >)).

    With no Message-ID: sha256(lower(from) + LF + subject + LF + received_at + LF + body[:500]).
    """
    mid = bare_message_id(message_id_of(msg))
    if mid:
        return _sha16((mailbox_address or "").lower() + "\n" + mid)
    body = str(_get(msg, "body_text", "") or _get(msg, "body", ""))[:500]
    from_email = str(_get(msg, "from_email", "") or _get(msg, "from", "")).lower()
    return _sha16(from_email + "\n" + str(_get(msg, "subject", "")) + "\n"
                  + str(_get(msg, "received_at", "")) + "\n" + body)


def thread_key(message_id: str) -> str:
    return _sha16(bare_message_id(message_id))


def make_handoff_id(key: str, hop: int = 1) -> str:
    return f"ho_{key}_{int(hop)}"


def make_quote_id(sequence: int, when: datetime | None = None, code: str = "ENQ") -> str:
    day = (when or utcnow()).strftime("%Y%m%d")
    return f"Q-{code}-{day}-{int(sequence):04d}"


# --------------------------------------------------------------------------
# the handoff file
# --------------------------------------------------------------------------
@dataclass
class Handoff:
    """One handoff file. `data` is the JSON object, kept whole (unknown keys survive)."""

    data: dict
    path: Path | None = None
    state: str = "queued"          # where it was found: queued | claimed
    notes: list = field(default_factory=list)

    @property
    def handoff_id(self) -> str:
        return str(self.data.get("handoff_id", ""))

    @property
    def dedup_key(self) -> str:
        return str(self.data.get("dedup_key", ""))

    @property
    def email(self) -> dict:
        return self.data.get("email") or {}

    @property
    def route(self) -> dict:
        return self.data.get("route") or {}

    @property
    def mailbox(self) -> dict:
        return self.data.get("mailbox") or {}

    @property
    def hop(self) -> int:
        return int(self.data.get("hop") or 1)


def _stamp(data: dict, status: str, note: str = "") -> None:
    now = iso(utcnow())
    data["status"] = status
    data["updated_at"] = now
    data.setdefault("history", []).append({"at": now, "by": SLUG, "status": status, "note": note})


# --------------------------------------------------------------------------
# intake choice and heartbeats
# --------------------------------------------------------------------------
def resolve_intake_detail(settings: Settings | None = None) -> tuple[str, str]:
    """Return (`handoff` | `imap`, a one-line reason for the log)."""
    s = _settings(settings)
    block = s.agent_get("intake", {}) or {}
    mode = str(block.get("mode", "auto"))
    if mode not in ("auto", "handoff", "imap"):
        raise ConfigError(f"intake.mode must be auto, handoff or imap (got '{mode}')")
    if mode == "imap":
        return "imap", "intake.mode is imap"
    if mode == "handoff":
        if not folder_ready(s):
            raise HandoffError(f"handoff folder {shown_dir(s)} not found: run inbox-router-ai "
                               "setup or set intake.mode: imap")
        return "handoff", "intake.mode is handoff"
    beat = _read_json(handoff_dir(s) / "router.heartbeat.json") if folder_ready(s) else None
    seen = parse_iso(beat.get("at", "")) if beat else None
    limit = int(cfg(s)["router_stale_minutes"])
    if seen is not None:
        age = (utcnow() - seen).total_seconds() / 60
        if age <= limit:
            return "handoff", f"router seen {int(age)} min ago"
        return "imap", f"router heartbeat is {int(age)} min old (limit {limit})"
    return "imap", "no router heartbeat"


def resolve_intake(settings: Settings | None = None) -> str:
    """`handoff` or `imap`, per `intake.mode` (contract 12.1)."""
    return resolve_intake_detail(settings)[0]


def write_heartbeat(code: str | None = None, settings: Settings | None = None) -> bool:
    """Rewrite `agents/<code>.heartbeat.json`. Skipped on --dry-run or without a folder."""
    s = _settings(settings)
    if s.dry_run or not folder_ready(s):
        return False
    code = code or agent_code(s)
    root = handoff_dir(s)
    _atomic_write(root, root / "agents" / f"{code}.heartbeat.json",
                  {"at": iso(utcnow()), "slug": SLUG, "version": VERSION, "mode": s.mode})
    return True


# --------------------------------------------------------------------------
# claims
# --------------------------------------------------------------------------
def claim_owner(key: str, settings: Settings | None = None) -> str | None:
    data = _read_json(handoff_dir(settings) / "claims" / f"{key}.json")
    return str(data.get("owner", "")) if data else None


def claim_email(key: str, owner: str, handoff_id: str = "",
                settings: Settings | None = None) -> bool:
    """Create `claims/<key>.json` exclusively. True = ours (or no folder to claim in).

    False means another owner holds it: skip the email and log `claimed by <owner>`.
    On --dry-run nothing is written; the answer is what a real claim would give.
    """
    s = _settings(settings)
    if not folder_ready(s):
        return True
    path = handoff_dir(s) / "claims" / f"{key}.json"
    if s.dry_run:
        existing = claim_owner(key, s)
        return existing is None or existing == owner
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"dedup_key": key, "owner": owner, "handoff_id": handoff_id,
                       "at": iso(utcnow())}, indent=2) + "\n"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return claim_owner(key, s) == owner
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(body)
        fh.flush()
        os.fsync(fh.fileno())
    return True


def release_claim(key: str, owner: str, settings: Settings | None = None) -> bool:
    """Remove our own claim (the email turned out not to be ours to quote)."""
    s = _settings(settings)
    if s.dry_run or claim_owner(key, s) != owner:
        return False
    try:
        (handoff_dir(s) / "claims" / f"{key}.json").unlink()
    except FileNotFoundError:
        return False
    return True


# --------------------------------------------------------------------------
# queue -> claimed -> done | returned
# --------------------------------------------------------------------------
def _load_handoff(path: Path, state: str) -> Handoff | None:
    data = _read_json(path)
    if data is None:
        return None
    if data.get("contract") != CONTRACT:
        log.warn("handoff file has another contract, left untouched",
                 file=path.name, contract=str(data.get("contract")))
        print(f"warning: {path.name} has contract {data.get('contract')!r}, "
              f"expected {CONTRACT!r}; left untouched", file=sys.stderr)
        return None
    return Handoff(data=data, path=path, state=state)


def claim_next(code: str | None = None, settings: Settings | None = None,
               limit: int = 50) -> list[Handoff]:
    """Claim queued files for this agent, plus resume files it already holds.

    Claim = `os.rename(queue/<code>/<id>.json, claimed/<code>/<id>.json)`; a
    `FileNotFoundError` means another process won, and the file is skipped silently.
    On --dry-run the files are read but never renamed or rewritten.
    """
    s = _settings(settings)
    code = code or agent_code(s)
    root = handoff_dir(s)
    out: list[Handoff] = []
    claimed_dir = root / "claimed" / code
    queue_dir = root / "queue" / code

    def _load_sorted(folder: Path, state: str) -> list[Handoff]:
        found = [h for h in (_load_handoff(p, state) for p in
                             (sorted(folder.glob("*.json")) if folder.is_dir() else [])) if h]
        return sorted(found, key=lambda h: (str(h.data.get("created_at", "")), h.handoff_id))

    out += _load_sorted(claimed_dir, "claimed")[:limit]
    for queued in _load_sorted(queue_dir, "queued"):
        if len(out) >= limit:
            break
        if s.dry_run:
            out.append(queued)
            continue
        dest = claimed_dir / queued.path.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.rename(queued.path, dest)
        except FileNotFoundError:
            continue
        queued.data["attempts"] = int(queued.data.get("attempts") or 0)
        _stamp(queued.data, "claimed", "claimed by " + SLUG)
        _atomic_write(root, dest, queued.data)
        queued.path, queued.state = dest, "claimed"
        out.append(queued)
    return out


def _find(root: Path, pattern: str) -> Path | None:
    hits = sorted(root.glob(pattern))
    return hits[-1] if hits else None


def finish(handoff: Handoff, result: dict, settings: Settings | None = None) -> Path | None:
    """Write the done file (status `done`) and remove the claimed copy.

    Called again after a later review decision, it rewrites the same done file:
    `updated_at` moves and `history` gains a line, so the file is always the latest truth.
    """
    s = _settings(settings)
    if s.dry_run:
        return None
    code = agent_code(s)
    root = handoff_dir(s)
    result = normalize_result(result, SLUG, iso(utcnow()))
    handoff.data["result"] = result
    _stamp(handoff.data, "done", f"{result['outcome']}: {result.get('summary', '')}"[:200])
    target = _find(root, f"done/{code}/*/{handoff.handoff_id}.json") or (
        root / "done" / code / local_date(s) / f"{handoff.handoff_id}.json")
    _atomic_write(root, target, handoff.data)
    for stale in (root / "claimed" / code / f"{handoff.handoff_id}.json",
                  root / "queue" / code / f"{handoff.handoff_id}.json"):
        try:
            stale.unlink()
        except FileNotFoundError:
            pass
    handoff.path, handoff.state = target, "done"
    return target


def update_done(handoff_id: str, patch: dict, note: str = "",
                settings: Settings | None = None) -> Path | None:
    """Merge `patch` into `result` of an existing done file (after approve, send ...)."""
    s = _settings(settings)
    if s.dry_run or not folder_ready(s):
        return None
    root = handoff_dir(s)
    path = _find(root, f"done/{agent_code(s)}/*/{handoff_id}.json")
    data = _read_json(path) if path else None
    if data is None or data.get("contract") != CONTRACT:
        return None
    data["result"] = {**(data.get("result") or {}), **patch, "at": iso(utcnow())}
    _stamp(data, "done", note or str(patch.get("outcome", "")))
    _atomic_write(root, path, data)
    return path


def return_to_router(handoff: Handoff, reason: str, settings: Settings | None = None) -> Path | None:
    """Not mine or cannot do: write `returned/<id>.json` (outcome `skipped`)."""
    s = _settings(settings)
    if s.dry_run:
        return None
    root = handoff_dir(s)
    handoff.data["result"] = returned_result(reason, SLUG, iso(utcnow()))
    _stamp(handoff.data, "returned", reason[:200])
    target = root / "returned" / f"{handoff.handoff_id}.json"
    _atomic_write(root, target, handoff.data)
    for stale in (root / "claimed" / agent_code(s) / f"{handoff.handoff_id}.json",
                  root / "queue" / agent_code(s) / f"{handoff.handoff_id}.json"):
        try:
            stale.unlink()
        except FileNotFoundError:
            pass
    handoff.path, handoff.state = target, "returned"
    return target


# --------------------------------------------------------------------------
# threads and quotes
# --------------------------------------------------------------------------
def register_thread(message_id: str, agent: str, item_id: Any, quote_id: str = "",
                    settings: Settings | None = None) -> Path | None:
    """Record a Message-ID we SENT, so the router sends the guest's reply back here."""
    s = _settings(settings)
    if s.dry_run or not folder_ready(s) or not message_id:
        return None
    root = handoff_dir(s)
    target = root / "threads" / f"{thread_key(message_id)}.json"
    _atomic_write(root, target, {"message_id": message_id, "agent": agent,
                                 "item_id": str(item_id), "quote_id": quote_id,
                                 "at": iso(utcnow())})
    return target


def find_thread(message_ids: list[str], settings: Settings | None = None) -> dict | None:
    """The `threads/` record for any of these Message-IDs (In-Reply-To, References)."""
    s = _settings(settings)
    if not folder_ready(s):
        return None
    for mid in message_ids:
        if not bare_message_id(mid):
            continue
        data = _read_json(handoff_dir(s) / "threads" / f"{thread_key(mid)}.json")
        if data:
            return data
    return None


def _quote_path(quote_id: str, settings: Settings) -> Path:
    if not re.fullmatch(r"Q-[A-Z]{3}-\d{8}-\d{4}", quote_id or ""):
        raise HandoffError(f"not a quote id: {quote_id!r}")
    return handoff_dir(settings) / "quotes" / f"{quote_id}.json"


def write_quote(quote: dict, settings: Settings | None = None) -> Path | None:
    """Write `quotes/<quote_id>.json` (status `open`). None when nothing was written."""
    s = _settings(settings)
    if s.dry_run:
        return None
    if not folder_ready(s):
        log.info("handoff folder not set up: quote kept in the local store only",
                 quote_id=quote.get("quote_id"))
        return None
    now = iso(utcnow())
    full = {"contract": CONTRACT, "agent": agent_code(s), "status": "open", "shadow": False,
            "language": "", "mailbox_address": "", "thread_id": "", "sent_message_id": "",
            "chases": [], "closed_reason": "", "updated_at": now, **quote}
    path = _quote_path(str(full.get("quote_id")), s)
    _atomic_write(handoff_dir(s), path, full)
    return path


def read_quotes(status: str | None = "open", settings: Settings | None = None) -> list[dict]:
    """Quotes in the shared folder, newest first. `status=None` returns all."""
    s = _settings(settings)
    qdir = handoff_dir(s) / "quotes"
    out = []
    for path in sorted(qdir.glob("Q-*.json")) if qdir.is_dir() else []:
        data = _read_json(path)
        if data is None or data.get("contract") != CONTRACT:
            continue
        if status in (None, "all") or data.get("status") == status:
            out.append(data)
    return sorted(out, key=lambda q: str(q.get("sent_at", "")), reverse=True)


def update_quote(quote_id: str, settings: Settings | None = None, **fields: Any) -> dict | None:
    """Merge `fields` into an existing quote file. None when it does not exist."""
    s = _settings(settings)
    if s.dry_run or not folder_ready(s):
        return None
    path = _quote_path(quote_id, s)
    data = _read_json(path)
    if data is None:
        return None
    data.update(fields)
    data["updated_at"] = iso(utcnow())
    _atomic_write(handoff_dir(s), path, data)
    return data


# --------------------------------------------------------------------------
# small CLI: status | init
# --------------------------------------------------------------------------
def _count(root: Path, pattern: str) -> int:
    return len(list(root.glob(pattern)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["status", "init"])
    args = parser.parse_args(argv)
    try:
        s = load_settings()
        root = handoff_dir(s)
        if args.command == "init":
            init_folder(s)
            print(f"handoff folder ready: {root}  ({CONTRACT})")
            return 0
        if not folder_ready(s):
            print(f"handoff folder {shown_dir(s)} is not set up (no CONTRACT file).")
            print("Run `python3 tools/handoff.py init` to create it, or let inbox-router-ai do it.")
            return 1
        code = agent_code(s)
        mode, why = resolve_intake_detail(s)
        print(f"folder   {root}\nintake   {mode} ({why})")
        print(f"queued   {_count(root, f'queue/{code}/*.json')}")
        print(f"claimed  {_count(root, f'claimed/{code}/*.json')}")
        print(f"done     {_count(root, f'done/{code}/*/*.json')}")
        print(f"returned {_count(root, 'returned/*.json')}")
        print(f"quotes   {len(read_quotes('open', s))} open")
        return 0
    except (ConfigError, HandoffError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
