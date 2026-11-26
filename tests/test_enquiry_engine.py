"""The Quoter's decisions (tools/quote_engine.py): dates, size, availability, price, ordering."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import quote_engine as qe  # noqa: E402

ROOMS = [qe.RoomTypeInfo("king", "Deluxe King", 3, 1), qe.RoomTypeInfo("queen", "Standard Queen", 2, 2),
         qe.RoomTypeInfo("suite", "Junior Suite", 4, 4)]
RULES = qe.Rules.from_dict({"city_tax_per_person_night": 3.5, "vat_included": True, "plans": {
    "non_refundable": {"label": "Non-refundable", "percent": -10},
    "breakfast": {"label": "With breakfast", "per_person_night": 18}}})


def _rates(days=14, start=date(2026, 6, 1), price=None, overrides=None):
    rates = {}
    for i in range(days):
        d = date.fromordinal(start.toordinal() + i).isoformat()
        for room in ROOMS:
            rates[(d, room.id)] = {"price": (price or {"king": 250, "queen": 200, "suite": 320})[room.id],
                                   "available": 4, "closed": False, "min_los": 1}
    for (d, rid), patch in (overrides or {}).items():
        rates[(d, rid)] = {**rates[(d, rid)], **patch}
    return rates


def test_night_by_night_price_and_plan_variants():
    rates = _rates(overrides={("2026-06-02", "king"): {"price": 300}})
    opts, _ = qe.build_options(rates, ROOMS, "2026-06-01", 3, 1, 2, None, RULES, "USD")
    king = next(o for o in opts if o.room_type_id == "king")
    assert king.room_total == 800                       # 250 + 300 + 250
    assert king.taxes == 21.0                           # 3.50 x 2 guests x 3 nights
    assert king.total == 821 and king.total_text == "$821"
    plans = {p["plan"]: p for p in king.plans}
    assert plans["non_refundable"]["room_total"] == 720  # -10 percent, whole units
    assert plans["breakfast"]["room_total"] == 908       # 800 + 18 x 2 x 3
    assert king.reason.startswith("Deluxe King: 250 + 300 + 250 = 800 USD")


def test_closed_night_and_sold_out_night_exclude_a_room_type():
    rates = _rates(overrides={("2026-06-02", "king"): {"closed": True},
                              ("2026-06-03", "queen"): {"available": 0}})
    ok_king, why_king = qe.qualify(rates, ROOMS[0], "2026-06-01", 3, 1, 2)
    ok_queen, why_queen = qe.qualify(rates, ROOMS[1], "2026-06-01", 3, 1, 2)
    assert not ok_king and "closed" in why_king
    assert not ok_queen and "only 0 free" in why_queen


def test_min_los_applies_to_the_arrival_night():
    rates = _rates(overrides={("2026-06-06", "king"): {"min_los": 2}})
    assert qe.qualify(rates, ROOMS[0], "2026-06-06", 1, 1, 2)[0] is False
    assert qe.qualify(rates, ROOMS[0], "2026-06-06", 2, 1, 2)[0] is True
    assert qe.qualify(rates, ROOMS[0], "2026-06-05", 2, 1, 2)[0] is True   # min_los only counts on arrival


def test_occupancy_must_fit_all_rooms():
    rates = _rates()
    assert qe.qualify(rates, ROOMS[1], "2026-06-01", 1, 1, 3)[0] is False   # queen sleeps 2
    assert qe.qualify(rates, ROOMS[1], "2026-06-01", 1, 2, 3)[0] is True    # two queens sleep 4


def test_options_are_ordered_preference_then_rank_then_total():
    rates = _rates()
    plain, _ = qe.build_options(rates, ROOMS, "2026-06-01", 2, 1, 2, None, RULES, "USD")
    assert [o.room_type_id for o in plain] == ["king", "queen", "suite"]     # rank 1, 2, 4
    wish, _ = qe.build_options(rates, ROOMS, "2026-06-01", 2, 1, 2, "a suite please", RULES, "USD")
    assert wish[0].room_type_id == "suite"                                   # preference first
    capped, _ = qe.build_options(rates, ROOMS, "2026-06-01", 2, 1, 2, None, RULES, "USD", max_options=2)
    assert len(capped) == 2


def test_alternate_dates_are_probed_in_the_documented_order():
    # Sold out on the 5th and 6th (every type): the stay 5-7 June cannot be quoted.
    full = {(d, r.id): {"available": 0} for d in ("2026-06-05", "2026-06-06") for r in ROOMS}
    rates = _rates(overrides=full)
    alts = qe.probe_alternates(rates, ROOMS, "2026-06-05", 2, 1, 2, None, RULES, "USD",
                               today=date(2026, 6, 1))
    # -1 (4-6) and +1 (6-8) both touch a sold-out night; -2 (3-5) is the first that works.
    assert [a.shift for a in alts] == [-2, 2]
    assert alts[0].check_in == "2026-06-03" and alts[1].check_in == "2026-06-07"
    past = qe.probe_alternates(rates, ROOMS, "2026-06-05", 2, 1, 2, None, RULES, "USD",
                               today=date(2026, 6, 4))
    assert all(date.fromisoformat(a.check_in) >= date(2026, 6, 4) for a in past)


def test_group_size_goes_to_the_groups_desk():
    assert qe.size_gate(5, 4, 0) == "5+ rooms: group desk"
    assert qe.size_gate(2, 8, 2) == "10+ guests: group desk"
    assert qe.size_gate(1, 2, 0) == ""


def test_relative_dates_resolve_against_the_email_date_not_today():
    sent = date(2026, 5, 18)                                  # a Monday
    r = qe.resolve_dates({"date_text": "next weekend"}, sent)
    assert (r.check_in, r.check_out, r.nights) == ("2026-05-29", "2026-05-31", 2)
    r = qe.resolve_dates({"date_text": "this weekend"}, sent)
    assert r.check_in == "2026-05-22"
    r = qe.resolve_dates({"date_text": "the 12th", "nights": 3}, sent)
    assert (r.check_in, r.check_out) == ("2026-06-12", "2026-06-15")
    assert qe.resolve_dates({"check_in": "2026-06-01"}, sent).missing == "length of stay"
    assert qe.resolve_dates({}, sent).missing == "dates"


def test_bad_dates_are_flagged_not_quoted():
    sent = date(2026, 5, 18)
    assert "before the date of the email" in qe.resolve_dates(
        {"check_in": "2026-05-10", "check_out": "2026-05-12"}, sent).problem
    assert "not after" in qe.resolve_dates(
        {"check_in": "2026-06-10", "check_out": "2026-06-10"}, sent).problem
    assert "longer than 21" in qe.resolve_dates(
        {"check_in": "2026-06-01", "check_out": "2026-07-10"}, sent).problem


def test_amount_check_catches_a_changed_or_invented_price():
    opts, _ = qe.build_options(_rates(), ROOMS, "2026-06-01", 2, 1, 2, None, RULES, "USD")
    options = [o.as_dict() for o in opts]
    required, allowed = qe.collect_amounts(options, [], "USD")
    good = " ".join(f"{o['name']} {o['total_text']} plus {o['taxes_text']} tax" for o in options)
    assert qe.check_draft_amounts(good, required, allowed) == []
    bad = good.replace(options[0]["total_text"], "$1")
    problems = qe.check_draft_amounts(bad + " and a $99 upgrade", required, allowed)
    assert any(p.startswith("missing") for p in problems)
    assert "unexpected amount 99" in problems
    # $245 must not be found inside $1,245
    assert qe.check_draft_amounts("total $1,245", ["$245"], {1245.0}) == ["missing $245"]


def test_money_uses_the_hotel_currency():
    assert qe.fmt_money(1245, "USD") == "$1,245"
    assert qe.fmt_money(1245.5, "GBP") == "£1,245.50"
    assert qe.fmt_money(1245, "NOK") == "NOK 1,245"
    opts, _ = qe.build_options(_rates(), ROOMS, "2026-06-01", 2, 1, 2, None, RULES, "GBP")
    assert opts[0].total_text.startswith("£")
