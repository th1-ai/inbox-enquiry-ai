"""tools/pipeline.py - one email in, one reviewed draft (and a quote record) out.

    gate (imap mode) -> claim -> extract -> dates -> size gate -> availability + price
    -> options -> reply (model writes prose) -> amount check -> queue

Rules decide, the model writes. Three model calls only: `gate`, `extract`, `reply`.
Each result is cached on the item (`_gate`, `_extract`, `_reply`), so a run that
paused on the `interactive` provider resumes at the stage that is still open.
The claim file and the quote number are taken only after the stage before them
resolved (contract 12.7), so a pause leaves nothing behind.

`process_inbound()` is shared by tools/run.py, tools/demo.py and the tests.
`after_decision()` is what the review tool and the sender call after a human decides.
"""

from __future__ import annotations

import email.utils
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.adapters import get_pms  # noqa: E402
from core.adapters.base import AdapterError  # noqa: E402
from core.config import AdapterConfig, ConfigError, Settings, repo_root  # noqa: E402
from core.llm import LLMSchemaError, complete  # noqa: E402
from core.log import get_logger  # noqa: E402
from core.store import Item, Store, sql_name, utcnow  # noqa: E402
from core.templates import build_prompt  # noqa: E402
from tools import handoff as ho  # noqa: E402
from tools import intake  # noqa: E402
from tools import quote_engine as qe  # noqa: E402

log = get_logger("pipeline")
SCHEMAS = Path(__file__).resolve().parent.parent / "prompts" / "schemas"
SCHEMA = {name: json.loads((SCHEMAS / f"{name}.json").read_text(encoding="utf-8"))
          for name in ("gate", "extract", "reply")}
QUOTE_TOKEN = "[[QUOTE_ID]]"
OWNER = ho.SLUG
GUEST_ACTIONS = ("quote_reply", "clarify_reply", "thread_reply")

SQL = """
CREATE TABLE IF NOT EXISTS quotes (
  quote_id TEXT PRIMARY KEY, item_id TEXT, guest_email TEXT, guest_name TEXT,
  check_in TEXT, check_out TEXT, adults INTEGER, children INTEGER, rooms INTEGER,
  total REAL, currency TEXT, valid_until TEXT, status TEXT, created_at TEXT, sent_at TEXT,
  subject TEXT, thread_id TEXT, sent_message_id TEXT, summary TEXT
);
CREATE TABLE IF NOT EXISTS quote_lines (
  quote_id TEXT, room_type_id TEXT, room_type_name TEXT, plan TEXT,
  nightly_json TEXT, taxes REAL, total REAL
);
CREATE INDEX IF NOT EXISTS idx_quote_lines_quote ON quote_lines(quote_id);
CREATE INDEX IF NOT EXISTS idx_quotes_item ON quotes(item_id);
"""

MONTHS = {
    "en": ["January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"],
    "es": ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
           "septiembre", "octubre", "noviembre", "diciembre"],
}


class PipelineError(RuntimeError):
    """A readable problem with data the agent needs (rates, rules)."""


@dataclass
class Outcome:
    item: Item | None
    outcome: str = "drafted"        # drafted | needs_human | skipped | returned | duplicate
    summary: str = ""
    quote_id: str = ""
    did_work: bool = True
    return_reason: str = ""
    log_lines: list = field(default_factory=list)


# --------------------------------------------------------------------------
# config, store, knowledge, rate source
# --------------------------------------------------------------------------
def validate_config(settings: Settings) -> None:
    """Refuse `send` on any guest-facing action (contract 12.9) with one readable line."""
    for action, value in (settings.agent_get("autonomy", {}) or {}).items():
        if str(value).lower() in ("send", "auto", "auto_send"):
            raise ConfigError(
                f"config/agent.yaml: autonomy.{action} is '{value}'. Every guest-facing action "
                "of the Inbox Engine pack is locked to 'draft' in v1; set it back to draft.")
    if "send_email" not in settings.review.require_approval_for:
        raise ConfigError("config/hotel.yaml: review.require_approval_for must list send_email "
                          "(nothing reaches a guest without a person's OK).")
    mode = str(settings.agent_get("intake.mode", "auto"))
    if mode not in ("auto", "handoff", "imap"):
        raise ConfigError(f"config/agent.yaml: intake.mode must be auto, handoff or imap "
                          f"(got '{mode}')")


def open_store(settings: Settings, path: Path | str | None = None) -> Store:
    store = Store(settings, path=path)
    store.migrate(SQL)
    return store


def _read_knowledge(settings: Settings, name: str) -> str:
    """knowledge/<name>, or its `.example` twin. `make demo` always prefers the example."""
    base = repo_root() / "knowledge"
    stem, dot, ext = name.rpartition(".")
    names = [f"{stem}.example.{ext}", name] if settings.demo else [name, f"{stem}.example.{ext}"]
    for candidate in names:
        path = base / candidate
        if path.is_file():
            return path.read_text(encoding="utf-8")
    return ""


def load_rules(settings: Settings) -> qe.Rules:
    import yaml
    text = _read_knowledge(settings, "rate-rules.yaml")
    try:
        raw = yaml.safe_load(text) or {} if text else {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"knowledge/rate-rules.yaml is not valid YAML: {exc}") from None
    return qe.Rules.from_dict(raw if isinstance(raw, dict) else {})


def knowledge_amounts_text(settings: Settings) -> str:
    return "\n".join(_read_knowledge(settings, n) for n in ("policies.md", "faq.md", "property.md"))


def rate_source(settings: Settings):
    """The PMS adapter that supplies rates and rooms.

    With the `mock` adapter (demo, tests, a fresh clone) the same CSV reader runs on
    `fixtures/hotel/`, so the sample data is the real file format.
    """
    if settings.systems.pms.adapter == "mock":
        from core.adapters.pms_csv import CsvPMS
        cfg = AdapterConfig(adapter="csv", options={"imports_dir": str(repo_root() / "fixtures" / "hotel")})
        return CsvPMS(settings, cfg)
    return get_pms(settings)


def rooms_and_rates(settings: Settings, src, date_from: str, date_to: str):
    """(room types, rates dict keyed (date, room_type_id)) for a date window."""
    try:
        types = src.list_room_types()
        rows = src.get_rates(date_from, date_to)
    except AdapterError:
        raise
    except NotImplementedError as exc:
        raise PipelineError(str(exc)) from None
    rooms = [qe.RoomTypeInfo(id=t.id, name=t.name or t.id, max_occupancy=t.max_occupancy or 2,
                             rank=t.rank or 99) for t in types]
    rates = {(r.date, r.room_type_id): {"price": r.price, "available": r.available,
                                        "closed": r.closed, "min_los": r.min_los or 1}
             for r in rows}
    return rooms, rates


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def fixture_id(inbound: dict) -> str:
    """Stable, readable id for the mock provider and interactive prompt files."""
    local = ho.bare_message_id(inbound.get("message_id_header", "")).split("@")[0]
    fid = re.sub(r"[^A-Za-z0-9_-]+", "-", local).strip("-") or inbound["dedup_key"]
    return fid if len(fid) <= 40 else fid[:30] + "-" + inbound["dedup_key"][:8]


def received_local(settings: Settings, received_at: str) -> datetime:
    """The email's timestamp in the hotel's timezone (never the run time, when it parses)."""
    when = None
    try:
        when = datetime.fromisoformat(str(received_at).replace("Z", "+00:00"))
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(str(received_at))
        except (TypeError, ValueError):
            when = None
    if when is None:
        when = datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    try:
        return when.astimezone(ZoneInfo(settings.hotel.timezone))
    except Exception:  # noqa: BLE001 - unknown tz name
        return when.astimezone(timezone.utc)


def date_range_text(check_in: str, check_out: str, lang: str = "en") -> str:
    a, b = date.fromisoformat(check_in), date.fromisoformat(check_out)
    names = MONTHS.get(lang, MONTHS["en"])
    if lang == "es":
        if a.month == b.month:
            return f"{a.day}-{b.day} de {names[a.month - 1]}"
        return f"{a.day} de {names[a.month - 1]} - {b.day} de {names[b.month - 1]}"
    if a.month == b.month:
        return f"{a.day}-{b.day} {names[a.month - 1]}"
    return f"{a.day} {names[a.month - 1]} - {b.day} {names[b.month - 1]}"


def _skip(store: Store, item: Item, reason: str, outcome: str = "skipped") -> Outcome:
    fresh = store.get_item(item.id) or item
    store.set_fields(item.id, payload={**(fresh.payload or {}), "skip_reason": reason})
    item = store.transition(item.id, "skipped", actor="agent", detail={"reason": reason})
    return Outcome(item, outcome, reason)


def local_quote(store: Store, quote_id: str) -> dict | None:
    row = store.db.execute("SELECT * FROM quotes WHERE quote_id=?", (quote_id,)).fetchone()
    return dict(row) if row else None


def quote_for_item(store: Store, item_id: str) -> dict | None:
    row = store.db.execute("SELECT * FROM quotes WHERE item_id=? ORDER BY created_at DESC",
                           (item_id,)).fetchone()
    return dict(row) if row else None


def set_quote_status(store: Store, quote_id: str, status: str, **extra: Any) -> None:
    sets, params = ["status=?"], [status]
    for key, value in extra.items():
        sets.append(f"{sql_name(key)}=?")
        params.append(value)
    params.append(quote_id)
    store.db.execute(f"UPDATE quotes SET {', '.join(sets)} WHERE quote_id=?", params)


# --------------------------------------------------------------------------
# thread context: is this a reply to one of our quotes?
# --------------------------------------------------------------------------
def thread_context(settings: Settings, store: Store, inbound: dict) -> dict:
    """`{"quote_id", "agent"}` when the email answers a mail this agent sent, else {}."""
    quote_id = intake.quote_id_in(inbound)
    ids = intake.reply_ids(inbound)
    found = ho.find_thread(ids, settings)
    if found and found.get("agent") == ho.agent_code(settings):
        return {"quote_id": found.get("quote_id") or quote_id, "agent": found["agent"]}
    for mid in ids:
        row = store.db.execute("SELECT quote_id FROM quotes WHERE sent_message_id=?",
                               (mid,)).fetchone()
        if row:
            return {"quote_id": row["quote_id"], "agent": ho.agent_code(settings)}
    if quote_id and local_quote(store, quote_id):
        return {"quote_id": quote_id, "agent": ho.agent_code(settings)}
    route = inbound.get("route") or {}
    if route.get("quote_id"):
        return {"quote_id": route["quote_id"], "agent": ho.agent_code(settings)}
    return {}


# --------------------------------------------------------------------------
# the three model stages (each cached on the item)
# --------------------------------------------------------------------------
def _cache(store: Store, item: Item, key: str, value: Any) -> Item:
    """Cache a stage result on the item. Always starts from the stored payload, never
    from a stale copy, so an earlier stage's cache can not be wiped by a later write."""
    fresh = store.get_item(item.id) or item
    return store.set_fields(item.id, payload={**(fresh.payload or {}), key: value}) or fresh


def _cached(store: Store, item: Item, key: str) -> Any:
    fresh = store.get_item(item.id) or item
    return (fresh.payload or {}).get(key)


def _llm(settings: Settings, store: Store, item: Item, task: str, prompt, schema: dict,
         fid: str, provider: str | None) -> dict:
    result = complete(task, prompt, schema, settings=settings, provider=provider, store=store,
                      item_id=item.id, fixture_id=fid)
    return result.data or {}


def stage_gate(settings, store, item, inbound, thread, provider) -> dict:
    cached = _cached(store, item, "_gate")
    if cached:
        return cached
    if thread:
        gate = {"is_mine": True, "confidence": 1.0, "needs_person": False,
                "intent": "quote_reply" if thread.get("quote_id") else "thread_reply",
                "reasons": ["a reply in a thread this agent started"], "decided_by": "rule"}
    else:
        view = {"from": inbound["from_email"], "subject": inbound["subject"],
                "received_at": inbound["received_at"], "body": inbound["body_text"][:3000]}
        prompt = build_prompt("gate", settings=settings, item=view, fixture_id=fixture_id(inbound))
        gate = {**_llm(settings, store, item, "gate", prompt, SCHEMA["gate"],
                       fixture_id(inbound), provider), "decided_by": "llm"}
    _cache(store, item, "_gate", gate)
    return gate


def stage_extract(settings, store, item, inbound, thread, quote, provider) -> dict:
    cached = _cached(store, item, "_extract")
    if cached:
        return cached
    local = received_local(settings, inbound["received_at"])
    view = {"from": inbound["from_name"] or inbound["from_email"], "subject": inbound["subject"],
            "received_at": inbound["received_at"], "local_date": local.date().isoformat(),
            "local_weekday": local.strftime("%A"), "body": inbound["body_text"][:6000]}
    if quote:
        view["quote"] = {"quote_id": quote["quote_id"], "check_in": quote["check_in"],
                         "check_out": quote["check_out"], "summary": quote.get("summary", "")}
    prompt = build_prompt("extract", settings=settings, item=view, fixture_id=fixture_id(inbound))
    data = _llm(settings, store, item, "extract", prompt, SCHEMA["extract"],
                fixture_id(inbound), provider)
    _cache(store, item, "_extract", data)
    return data


def stage_reply(settings, store, item, inbound, view: dict, provider) -> dict:
    cached = _cached(store, item, "_reply")
    if cached:
        return cached
    prompt = build_prompt("reply", settings=settings, item=view, fixture_id=fixture_id(inbound),
                          quote_id=QUOTE_TOKEN)
    data = _llm(settings, store, item, "reply", prompt, SCHEMA["reply"],
                fixture_id(inbound), provider)
    _cache(store, item, "_reply", data)
    return data


def _option_view(opt: dict) -> dict:
    nightly = ", ".join(f"{d}: {qe.fmt_money(p, opt['currency'])}" for d, p in opt["nightly"])
    plans = [f"{p['label']}: {p['text']}" for p in opt["plans"]]
    return {"name": opt["name"], "nights": opt["nights"], "rooms": opt["rooms"],
            "nightly": nightly, "room_total": opt["room_total_text"],
            "taxes": opt["taxes_text"] if opt["taxes"] else "",
            "total": opt["total_text"], "plans": plans, "text": (
                f"{opt['name']}: {opt['room_total_text']} for {opt['nights']} night(s)"
                + (f" plus {opt['taxes_text']} city tax" if opt["taxes"] else "")
                + f", {opt['total_text']} in total")}


# --------------------------------------------------------------------------
# queueing helpers
# --------------------------------------------------------------------------
def _queue(store: Store, item: Item, draft: dict, reasons: list[str], quote_id: str = "",
           summary: str = "") -> Outcome:
    draft["reasons"] = reasons
    store.set_fields(item.id, draft=draft)
    status = "needs_human" if reasons else "pending_review"
    item = store.transition(item.id, status, actor="agent",
                            detail={"intent": item.intent, "reasons": reasons})
    return Outcome(item, "needs_human" if reasons else "drafted", summary, quote_id)


def _guest_line(adults: int, children: int, rooms: int) -> str:
    text = f"{adults} adult{'s' if adults != 1 else ''}"
    if children:
        text += f", {children} child{'ren' if children != 1 else ''}"
    return text + (f", {rooms} rooms" if rooms > 1 else "")


def _save_quote(store: Store, item: Item, quote_id: str, inbound: dict, asks: dict,
                options: list[dict], alternatives: list[dict], subject: str, summary: str) -> None:
    first = options[0] if options else alternatives[0]["option"]
    created = utcnow()
    store.db.execute(
        "INSERT OR IGNORE INTO quotes (quote_id, item_id, guest_email, guest_name, check_in, "
        "check_out, adults, children, rooms, total, currency, valid_until, status, created_at, "
        "sent_at, subject, thread_id, sent_message_id, summary) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (quote_id, item.id, inbound["from_email"], inbound["from_name"], asks["check_in"],
         asks["check_out"], asks["adults"], asks["children"], asks["rooms"], first["total"],
         first["currency"], "", "draft", created, "", subject,
         inbound.get("thread_id", ""), "", summary))
    pool = options + [a["option"] for a in alternatives]
    for opt in pool:
        store.db.execute(
            "INSERT INTO quote_lines (quote_id, room_type_id, room_type_name, plan, nightly_json, "
            "taxes, total) VALUES (?,?,?,?,?,?,?)",
            (quote_id, opt["room_type_id"], opt["name"], "flexible",
             json.dumps(opt["nightly"]), opt["taxes"], opt["total"]))
        for plan in opt["plans"]:
            store.db.execute(
                "INSERT INTO quote_lines (quote_id, room_type_id, room_type_name, plan, "
                "nightly_json, taxes, total) VALUES (?,?,?,?,?,?,?)",
                (quote_id, opt["room_type_id"], opt["name"], plan["plan"],
                 json.dumps(opt["nightly"]), plan["taxes"], plan["total"]))


def _subject(settings: Settings, inbound: dict, lang: str, quote_id: str, asks: dict | None,
             reply: dict) -> str:
    if quote_id and asks:
        dates = date_range_text(asks["check_in"], asks["check_out"], lang)
        lead = "Su presupuesto para" if lang == "es" else "Your quote for"
        return f"{lead} {dates} [{quote_id}]"
    base = re.sub(r"^(re|fwd?):\s*", "", inbound["subject"], flags=re.IGNORECASE).strip()
    return f"Re: {base}" if base else (reply.get("subject_suffix") or "Re:")


# --------------------------------------------------------------------------
# the main entry point
# --------------------------------------------------------------------------
def process_inbound(settings: Settings, store: Store, inbound: dict, rate_src, *,
                    provider: str | None = None, seq_store: Store | None = None) -> Outcome:
    """Run one email through the whole loop. Idempotent per `dedup_key`.

    Raises `LLMPendingInteractive` (not caught here) when an interactive answer is
    needed; the item keeps its stage caches, so the next run resumes there.
    """
    key = inbound["dedup_key"]
    existing = store.get_by_external("email", key)
    if existing is not None and existing.review_status != "new":
        return Outcome(existing, "duplicate", "already processed", did_work=False)
    item = store.upsert_item("email", key, kind="email", payload=dict(inbound))
    try:
        return _run_stages(settings, store, item, inbound, rate_src, provider,
                           seq_store or store)
    except LLMSchemaError as exc:
        store.set_fields(item.id, error=str(exc))
        item = store.transition(item.id, "needs_human", actor="agent",
                                detail={"error": "schema_error"})
        return Outcome(item, "needs_human", "the model answer did not fit the schema")


def _run_stages(settings, store, item, inbound, rate_src, provider, seq_store) -> Outcome:
    cfgq = lambda path, default=None: settings.agent_get(path, default)  # noqa: E731
    thread = thread_context(settings, store, inbound)
    reasons: list[str] = []
    if inbound["mode"] == "imap":
        skip = intake.prefilter(settings, inbound, thread_hit=bool(thread))
        if skip:
            return _skip(store, item, skip)
        gate = stage_gate(settings, store, item, inbound, thread, provider)
        accepted = cfgq("enquiry.accepted_intents", ["rate_availability"])
        floor = float(cfgq("intake.gate_confidence", 0.80))
        if not (gate["is_mine"] and gate["confidence"] >= floor and gate["intent"] in accepted):
            why = "; ".join(gate.get("reasons") or [])
            return _skip(store, item, f"not for the Quoter: {gate['intent']} "
                                      f"({gate['confidence']:.2f}) {why}".strip())
        if not ho.claim_email(inbound["dedup_key"], OWNER, "", settings):
            return _skip(store, item, f"claimed by {ho.claim_owner(inbound['dedup_key'], settings)}")
        intent, needs_person, route_reasons = gate["intent"], gate["needs_person"], gate.get("reasons") or []
    else:
        route = inbound.get("route") or {}
        intent = str(route.get("intent") or "rate_availability")
        needs_person, route_reasons = bool(route.get("needs_person")), route.get("reasons") or []
    store.set_fields(item.id, intent=intent)
    if needs_person:
        reasons.append("the router asked for a person: " + ("; ".join(route_reasons) or "needs person"))

    quote = local_quote(store, thread["quote_id"]) if thread.get("quote_id") else None
    is_reply = bool(thread) or intent in ("quote_reply", "thread_reply")
    ex = stage_extract(settings, store, item, inbound, thread, quote, provider)
    store.set_fields(item.id, confidence=float(ex.get("confidence") or 0.0))

    lang = str(ex.get("language") or settings.hotel.default_language).lower()
    reply_lang = lang if lang in settings.hotel.languages else settings.hotel.default_language
    if lang not in settings.hotel.languages:
        reasons.append(f"guest wrote in {lang}, not in hotel.languages")
    if float(ex.get("confidence") or 0) < float(cfgq("enquiry.confidence_floor", 0.80)):
        reasons.append(f"extract confidence {float(ex.get('confidence') or 0):.2f} is under "
                       f"{cfgq('enquiry.confidence_floor', 0.80)}")
    base = {"mode": "", "reply_language": reply_lang, "guest_name": inbound["from_name"],
            "guest_subject": inbound["subject"], "guest_words": inbound["body_text"][:3000],
            "questions": ex.get("questions") or [], "validity": f"{cfgq('enquiry.quote_valid_hours', 48)} hours"}

    if is_reply:
        return _reply_to_quote(settings, store, item, inbound, ex, quote, thread, base, reasons,
                               provider)
    return _new_enquiry(settings, store, item, inbound, ex, base, reasons, rate_src, provider,
                        seq_store)


def _reply_to_quote(settings, store, item, inbound, ex, quote, thread, base, reasons, provider):
    quote_id = (quote or {}).get("quote_id") or thread.get("quote_id", "")
    stance = ex.get("stance") or "none"
    if stance == "decline":
        if quote_id:
            set_quote_status(store, quote_id, "declined")
            ho.update_quote(quote_id, settings, status="declined")
        return _skip(store, item, f"guest declined quote {quote_id or '(unknown)'}")
    mode = "handover" if stance == "accept" else "answer"
    if stance == "accept":
        reasons.append(f"guest accepted quote {quote_id or '(unknown)'}: book it in the PMS")
        if quote_id:
            set_quote_status(store, quote_id, "accepted")
    elif quote_id:
        set_quote_status(store, quote_id, "replied")
    if not quote_id:
        reasons.append("a reply in a thread, but no quote of ours was found")
    view = {**base, "mode": mode, "quote_id": quote_id,
            "quote_summary": (quote or {}).get("summary", "")}
    reply = stage_reply(settings, store, item, inbound, view, provider)
    allowed = set(qe.parse_amounts(knowledge_amounts_text(settings)))
    if quote:
        allowed.add(round(float(quote["total"]), 2))
    problems = qe.check_draft_amounts(reply["body_md"], [], allowed)
    if problems:
        reasons.append("draft price mismatch")
    if reply.get("unanswered_questions"):
        reasons.append("unanswered: " + "; ".join(reply["unanswered_questions"]))
    draft = {"subject": _subject(settings, inbound, base["reply_language"], "", None, reply),
             "body": reply["body_md"], "to": [inbound["from_email"]], "mode": mode,
             "language": base["reply_language"], "quote_id": "", "amount_problems": problems,
             "unanswered": reply.get("unanswered_questions") or []}
    return _queue(store, item, draft, reasons, "", f"reply to quote {quote_id}: {mode}")


def _hand_to_groups(settings, store, item, inbound, reason) -> Outcome:
    ho.release_claim(inbound["dedup_key"], OWNER, settings)
    outcome = _skip(store, item, reason, outcome="returned")
    outcome.return_reason = reason
    return outcome


def _new_enquiry(settings, store, item, inbound, ex, base, reasons, rate_src, provider, seq_store):
    cfgq = settings.agent_get
    groups = cfgq("groups", {}) or {}
    big = qe.size_gate(ex.get("rooms"), ex.get("adults"), ex.get("children"),
                       int(groups.get("min_rooms", 5)), int(groups.get("min_guests", 10)))
    if big:
        return _hand_to_groups(settings, store, item, inbound, big)

    received = received_local(settings, inbound["received_at"])
    dates = qe.resolve_dates(ex, received.date(), int(cfgq("enquiry.max_nights", 21)))
    rooms = int(ex.get("rooms") or 1)
    adults, children = ex.get("adults"), int(ex.get("children") or 0)
    assumed = False
    if not adults and not children:
        adults, assumed = int(cfgq("enquiry.assumed_adults", 2)), True
    adults = int(adults or 0)
    guests = adults + children
    log_lines: list[str] = []

    options: list[dict] = []
    alternatives: list[dict] = []
    asks = None
    if not dates.ok:
        mode = "clarify"
        missing = dates.missing or f"the dates ({dates.problem})"
        if dates.problem:
            reasons.append(f"dates not usable: {dates.problem}")
        view = {**base, "mode": mode, "missing": missing}
    else:
        asks = {"check_in": dates.check_in, "check_out": dates.check_out, "nights": dates.nights,
                "adults": adults, "children": children, "rooms": rooms}
        rules = load_rules(settings)
        start = date.fromisoformat(dates.check_in) - timedelta(days=7)
        end = date.fromisoformat(dates.check_out) + timedelta(days=7)
        room_types, rates = rooms_and_rates(settings, rate_src, start.isoformat(), end.isoformat())
        if not room_types:
            raise PipelineError("no room types found. Check rooms.csv (see docs/integrations.md).")
        currency = settings.hotel.currency
        pref = ex.get("room_preference")
        found, notes = qe.build_options(rates, room_types, dates.check_in, dates.nights, rooms,
                                        guests, pref, rules, currency,
                                        int(cfgq("enquiry.max_options", 3)))
        log_lines += [o.reason for o in found] + notes
        options = [o.as_dict() for o in found]
        if not options:
            steps = tuple(cfgq("enquiry.alt_date_steps", qe.DEFAULT_ALT_STEPS) or qe.DEFAULT_ALT_STEPS)
            alts = qe.probe_alternates(rates, room_types, dates.check_in, dates.nights, rooms,
                                       guests, pref, rules, currency, received.date(), steps,
                                       int(cfgq("enquiry.alt_date_keep", 2)))
            alternatives = [qe.asdict(a) for a in alts]
            log_lines += [f"alternative {a.shift:+d} days: {a.check_in} to {a.check_out}: "
                          f"{a.option['reason']}" for a in alts]
            if not alternatives:
                reasons.append("no availability within 7 days" if rates
                               else "no rate data for these dates")
        mode = "quote" if options else "alternatives"
        view = {**base, "mode": mode, "dates": date_range_text(dates.check_in, dates.check_out,
                                                             base["reply_language"]),
                "nights": dates.nights, "guests": _guest_line(adults, children, rooms),
                "assumed_guests": assumed, "options": [_option_view(o) for o in options],
                "alternatives": [{"shift_days": a["shift"],
                                  "dates": date_range_text(a["check_in"], a["check_out"],
                                                           base["reply_language"]),
                                  "option": _option_view(a["option"])} for a in alternatives],
                "vat_note": "taxes included" if rules.vat_included else "plus VAT"}
        item = _cache(store, item, "_computed", {
            "asks": asks, "options": options, "alternatives": alternatives, "assumed": assumed,
            "log": log_lines})

    reply = stage_reply(settings, store, item, inbound, view, provider)
    body = reply["body_md"]
    if mode == "clarify":
        required, allowed = [], set()
    else:
        required, allowed = qe.collect_amounts(options, alternatives, settings.hotel.currency,
                                               knowledge_amounts_text(settings))
    problems = qe.check_draft_amounts(body, required, allowed)
    if problems:
        reasons.append("draft price mismatch")
    if reply.get("unanswered_questions"):
        reasons.append("unanswered: " + "; ".join(reply["unanswered_questions"]))

    quote_id = ""
    if asks and (options or alternatives):
        prior = quote_for_item(store, item.id)
        if prior:
            quote_id = prior["quote_id"]
        else:
            number = seq_store.next_sequence("quote", dry_run=settings.dry_run)
            quote_id = ho.make_quote_id(number, received, "ENQ")
        body = body.replace(QUOTE_TOKEN, quote_id)
        if quote_id not in body:
            body = body.rstrip() + f"\n\nQuote reference: {quote_id}"
    else:
        body = body.replace(QUOTE_TOKEN, "").rstrip()
    subject = _subject(settings, inbound, base["reply_language"], quote_id, asks, reply)
    summary = (f"Quoted {len(options)} room type{'s' if len(options) != 1 else ''} for "
               f"{asks['nights']} night{'s' if asks['nights'] != 1 else ''}, {asks['check_in']} to "
               f"{asks['check_out']}" if options else
               f"Dates full; {len(alternatives)} nearby stay(s) offered" if alternatives else
               "No quote: " + (view.get("missing") or "nothing available"))
    if quote_id and not prior_exists(store, quote_id):
        _save_quote(store, item, quote_id, inbound, asks, options, alternatives, subject, summary)
    draft = {"subject": subject, "body": body, "to": [inbound["from_email"]], "mode": mode,
             "language": base["reply_language"], "quote_id": quote_id,
             "amount_problems": problems, "unanswered": reply.get("unanswered_questions") or [],
             "summary": summary, "log": log_lines}
    return _queue(store, item, draft, reasons, quote_id, summary)


def prior_exists(store: Store, quote_id: str) -> bool:
    return local_quote(store, quote_id) is not None
