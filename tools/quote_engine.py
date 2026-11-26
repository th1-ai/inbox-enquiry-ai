"""tools/quote_engine.py - the Quoter's decisions: dates, size, availability, price.

Pure functions over plain data. No I/O, no model, no clock. Everything here can be
explained in one log line, for example:

    Deluxe King: 3 x 289 = 867 USD, 4 rooms free (min over the stay)

`tools/pipeline.py` feeds it rows from the PMS adapter; the tests feed it lists.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any

SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£"}
KNOWN_CODES = ("USD", "EUR", "GBP", "NOK", "SEK", "DKK", "CHF", "CAD", "AUD", "MXN", "JPY")
DEFAULT_ALT_STEPS = (-1, 1, -2, 2, -3, 3, -7, 7)


# --------------------------------------------------------------------------
# money
# --------------------------------------------------------------------------
def fmt_money(amount: float, currency: str) -> str:
    """`$1,245` / `£1,245.50` / `NOK 1,245`. Whole amounts have no decimals."""
    value = round(float(amount), 2)
    text = f"{value:,.0f}" if value == int(value) else f"{value:,.2f}"
    code = (currency or "").upper()
    symbol = SYMBOLS.get(code)
    return f"{symbol}{text}" if symbol else f"{code} {text}".strip()


_NUM = r"\d[\d,]*(?:\.\d{1,2})?"
_SYM = "|".join(re.escape(s) for s in SYMBOLS.values())
_CODES = "|".join(KNOWN_CODES)
_AMOUNT_RES = (
    re.compile(rf"(?:{_SYM})\s?({_NUM})"),
    re.compile(rf"\b(?:{_CODES})\s?({_NUM})"),
    re.compile(rf"({_NUM})\s?(?:{_CODES})\b"),
)


def parse_amounts(text: str) -> list[float]:
    """Every money amount written with a currency symbol or code, as floats."""
    out: list[float] = []
    for pattern in _AMOUNT_RES:
        for match in pattern.finditer(text or ""):
            try:
                out.append(round(float(match.group(1).replace(",", "")), 2))
            except ValueError:
                continue
    return out


def _contains_amount(body: str, formatted: str) -> bool:
    """True when `formatted` stands alone in `body` ($245 is not inside $1,245)."""
    pattern = r"(?<![\d,.])" + re.escape(formatted) + r"(?!\d|[.,]\d)"
    return re.search(pattern, body or "") is not None


# --------------------------------------------------------------------------
# dates
# --------------------------------------------------------------------------
def _iso(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def resolve_relative(text: str, today: date) -> dict | None:
    """Words to dates, against the day the email was written (never the run time).

    Handles: tonight, today, tomorrow, this weekend, next weekend, "the 12th".
    A weekend is Friday to Sunday (2 nights). Returns None when nothing matches.
    """
    t = (text or "").lower()
    if not t.strip():
        return None
    upcoming_friday = today + timedelta(days=(4 - today.weekday()) % 7)
    if today.weekday() in (5, 6):                       # already in the weekend
        upcoming_friday = today
    if "next weekend" in t:
        start = upcoming_friday + timedelta(days=7)
        return {"check_in": start, "check_out": start + timedelta(days=2), "nights": 2}
    if "this weekend" in t or "the weekend" in t:
        return {"check_in": upcoming_friday, "check_out": upcoming_friday + timedelta(days=2),
                "nights": 2}
    if "tonight" in t or re.search(r"\btoday\b", t):
        return {"check_in": today, "check_out": today + timedelta(days=1), "nights": 1}
    if "tomorrow" in t:
        return {"check_in": today + timedelta(days=1), "check_out": None, "nights": None}
    match = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)\b", t)
    if match:
        day = int(match.group(1))
        for add_months in (0, 1, 2):
            month = today.month - 1 + add_months
            year, month = today.year + month // 12, month % 12 + 1
            try:
                candidate = date(year, month, day)
            except ValueError:
                continue
            if candidate >= today:
                return {"check_in": candidate, "check_out": None, "nights": None}
    return None


@dataclass
class DateResult:
    check_in: str = ""
    check_out: str = ""
    nights: int = 0
    missing: str = ""     # what to ask the guest ("dates", "length of stay")
    problem: str = ""     # why the dates cannot be used (past, order, too long)

    @property
    def ok(self) -> bool:
        return not self.missing and not self.problem


def resolve_dates(ask: dict, received: date, max_nights: int = 21) -> DateResult:
    """Validate and complete the dates from the extract. `received` is the email's local date."""
    check_in, check_out = _iso(ask.get("check_in")), _iso(ask.get("check_out"))
    nights = ask.get("nights")
    nights = int(nights) if isinstance(nights, int) and nights > 0 else None
    if check_in is None and ask.get("date_text"):
        rel = resolve_relative(str(ask["date_text"]), received)
        if rel:
            check_in = rel["check_in"]
            check_out = check_out or rel["check_out"]
            nights = nights or rel["nights"]
    if check_in is None:
        return DateResult(missing="dates")
    if check_out is None and nights:
        check_out = check_in + timedelta(days=nights)
    if check_out is None:
        return DateResult(check_in=check_in.isoformat(), missing="length of stay")
    stay = (check_out - check_in).days
    result = DateResult(check_in=check_in.isoformat(), check_out=check_out.isoformat(),
                        nights=max(stay, 0))
    if check_in < received:
        result.problem = f"check-in {check_in.isoformat()} is before the date of the email"
    elif stay <= 0:
        result.problem = "check-out is not after check-in"
    elif stay > max_nights:
        result.problem = f"a stay of {stay} nights is longer than {max_nights}"
    return result


def size_gate(rooms: int | None, adults: int | None, children: int | None,
              min_rooms: int = 5, min_guests: int = 10) -> str:
    """Return the reason to hand a request to the groups desk, or ''."""
    if (rooms or 0) >= min_rooms:
        return f"{min_rooms}+ rooms: group desk"
    guests = (adults or 0) + (children or 0)
    if guests >= min_guests:
        return f"{min_guests}+ guests: group desk"
    return ""


# --------------------------------------------------------------------------
# availability and price
# --------------------------------------------------------------------------
@dataclass
class RoomTypeInfo:
    id: str
    name: str
    max_occupancy: int = 2
    rank: int = 99


@dataclass
class PlanLine:
    plan: str
    label: str
    room_total: float
    taxes: float
    total: float
    text: str = ""           # formatted grand total


@dataclass
class Option:
    room_type_id: str
    name: str
    nights: int
    rooms: int
    nightly: list = field(default_factory=list)   # [[date, price], ...]
    room_total: float = 0.0
    taxes: float = 0.0
    total: float = 0.0                              # room_total + taxes
    rooms_free: int = 0
    plans: list = field(default_factory=list)       # list of PlanLine as dicts
    currency: str = "USD"
    total_text: str = ""
    room_total_text: str = ""
    taxes_text: str = ""
    reason: str = ""                                # the one-line log

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Rules:
    city_tax_per_person_night: float = 0.0
    vat_included: bool = True
    plans: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict | None) -> "Rules":
        raw = raw or {}
        plans = raw.get("plans") or {}
        return cls(city_tax_per_person_night=float(raw.get("city_tax_per_person_night") or 0),
                   vat_included=bool(raw.get("vat_included", True)),
                   plans=plans if isinstance(plans, dict) else {})


def _nights_of(check_in: str, nights: int) -> list[str]:
    start = date.fromisoformat(check_in)
    return [(start + timedelta(days=i)).isoformat() for i in range(nights)]


def qualify(rates: dict, room: RoomTypeInfo, check_in: str, nights: int, rooms: int,
            guests: int) -> tuple[bool, str]:
    """May this room type be offered? `rates` maps (date, room_type_id) -> row.

    Rules (all must hold): occupancy fits, a rate row exists for every night,
    available >= rooms on every night, no night is closed, and the arrival
    night's min_los <= the stay.
    """
    if room.max_occupancy * rooms < guests:
        return False, f"{guests} guests do not fit {rooms} x {room.name} (max {room.max_occupancy})"
    for index, day in enumerate(_nights_of(check_in, nights)):
        row = rates.get((day, room.id))
        if row is None:
            return False, f"no rate for {day}"
        if row["closed"]:
            return False, f"closed on {day}"
        if row["available"] < rooms:
            return False, f"only {row['available']} free on {day}"
        if index == 0 and row["min_los"] > nights:
            return False, f"minimum stay {row['min_los']} nights on {day}"
    return True, ""


def city_tax(rules: Rules, guests: int, nights: int) -> float:
    return round(rules.city_tax_per_person_night * guests * nights, 2)


def price_option(rates: dict, room: RoomTypeInfo, check_in: str, nights: int, rooms: int,
                 guests: int, rules: Rules, currency: str) -> Option:
    """Night-by-night price of one qualifying room type, with plan variants."""
    days = _nights_of(check_in, nights)
    rows = [rates[(day, room.id)] for day in days]
    nightly = [[day, row["price"]] for day, row in zip(days, rows)]
    room_total = round(sum(row["price"] for row in rows) * rooms, 2)
    taxes = city_tax(rules, guests, nights)
    free = min(row["available"] for row in rows)
    plans = []
    for plan, spec in rules.plans.items():
        spec = spec if isinstance(spec, dict) else {}
        total = room_total
        if spec.get("percent") is not None:
            total = room_total * (1 + float(spec["percent"]) / 100.0)
        if spec.get("per_person_night") is not None:
            total += float(spec["per_person_night"]) * guests * nights
        total = float(round(total))
        plans.append(asdict(PlanLine(plan=plan, label=str(spec.get("label") or plan),
                                     room_total=total, taxes=taxes, total=round(total + taxes, 2),
                                     text=fmt_money(total + taxes, currency))))
    prices = " + ".join(f"{p:g}" for _, p in nightly)
    shape = f"{nights} x {nightly[0][1]:g}" if len({p for _, p in nightly}) == 1 else prices
    reason = f"{room.name}: {shape} = {room_total:g} {currency}, {free} free"
    if rooms > 1:
        reason = f"{room.name}: {rooms} rooms, {shape} each = {room_total:g} {currency}, {free} free"
    return Option(room_type_id=room.id, name=room.name, nights=nights, rooms=rooms,
                  nightly=nightly, room_total=room_total, taxes=taxes,
                  total=round(room_total + taxes, 2), rooms_free=free, plans=plans,
                  currency=currency, total_text=fmt_money(room_total + taxes, currency),
                  room_total_text=fmt_money(room_total, currency),
                  taxes_text=fmt_money(taxes, currency), reason=reason)


def _preference_match(preference: str | None, room: RoomTypeInfo) -> bool:
    words = [w for w in re.split(r"[^a-z0-9]+", (preference or "").lower()) if len(w) >= 3]
    haystack = f"{room.name} {room.id}".lower()
    return bool(words) and any(w in haystack for w in words)


def build_options(rates: dict, rooms_info: list[RoomTypeInfo], check_in: str, nights: int,
                  rooms: int, guests: int, preference: str | None, rules: Rules,
                  currency: str, max_options: int = 3) -> tuple[list[Option], list[str]]:
    """Qualifying room types, ordered preference match, then rank, then total ascending."""
    options: list[tuple[tuple, Option]] = []
    notes: list[str] = []
    for room in rooms_info:
        ok, why = qualify(rates, room, check_in, nights, rooms, guests)
        if not ok:
            notes.append(f"{room.name}: not offered ({why})")
            continue
        option = price_option(rates, room, check_in, nights, rooms, guests, rules, currency)
        key = (0 if _preference_match(preference, room) else 1, room.rank, option.total)
        options.append((key, option))
    options.sort(key=lambda pair: pair[0])
    return [o for _, o in options][:max_options], notes


@dataclass
class Alternative:
    shift: int
    check_in: str
    check_out: str
    option: dict


def probe_alternates(rates: dict, rooms_info: list[RoomTypeInfo], check_in: str, nights: int,
                     rooms: int, guests: int, preference: str | None, rules: Rules,
                     currency: str, today: date, steps=DEFAULT_ALT_STEPS,
                     keep: int = 2) -> list[Alternative]:
    """Shift the same stay by `steps` days, in order, and keep the first `keep` that work."""
    found: list[Alternative] = []
    start = date.fromisoformat(check_in)
    for step in steps:
        shifted = start + timedelta(days=int(step))
        if shifted < today:
            continue
        options, _ = build_options(rates, rooms_info, shifted.isoformat(), nights, rooms,
                                   guests, preference, rules, currency, max_options=1)
        if options:
            found.append(Alternative(shift=int(step), check_in=shifted.isoformat(),
                                     check_out=(shifted + timedelta(days=nights)).isoformat(),
                                     option=options[0].as_dict()))
        if len(found) >= keep:
            break
    return found


# --------------------------------------------------------------------------
# the post-draft amount check
# --------------------------------------------------------------------------
def collect_amounts(options: list[dict], alternatives: list[dict], currency: str,
                    knowledge_text: str = "") -> tuple[list[str], set[float]]:
    """(required formatted strings, every amount the draft is allowed to mention)."""
    required: list[str] = []
    allowed: set[float] = set(parse_amounts(knowledge_text))
    pool = list(options) + [a["option"] for a in alternatives]
    for opt in pool:
        required.append(opt["total_text"])
        if opt["taxes"]:
            required.append(opt["taxes_text"])
        allowed |= {round(opt["total"], 2), round(opt["room_total"], 2), round(opt["taxes"], 2)}
        allowed |= {round(float(p), 2) for _, p in opt["nightly"]}
        for plan in opt["plans"]:
            allowed |= {round(plan["total"], 2), round(plan["room_total"], 2)}
    return list(dict.fromkeys(required)), allowed


def check_draft_amounts(body: str, required: list[str], allowed: set[float]) -> list[str]:
    """Problems with the amounts in a draft. An empty list means the draft is clean.

    Every required total must appear exactly as formatted; every other money amount
    must be one the engine computed (or one written in `knowledge/`).
    """
    problems = [f"missing {text}" for text in required if not _contains_amount(body, text)]
    for amount in parse_amounts(body):
        if round(amount, 2) not in allowed:
            problems.append(f"unexpected amount {amount:g}")
    return list(dict.fromkeys(problems))
