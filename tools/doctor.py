#!/usr/bin/env python3
"""tools/doctor.py - is the Quoter configured and reachable right now?

    make doctor
    python3 tools/doctor.py

Runs the generic core checks (python, deps, config, .env, hotel identity, mode, llm
provider, every adapter, the store, knowledge) plus the Quoter's own: where work comes
from, the rates and rooms the quote engine reads (the same loader the run uses), the
rate rules, every mailbox, the prompts, and the "guest-facing actions are drafts" lock.
Exits 0 when nothing failed, 1 when a FAIL line needs fixing. Never a traceback.
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, Settings, load_settings, repo_root  # noqa: E402
from core.doctor import FAIL, PASS, WARN, Check, print_table, run_checks  # noqa: E402
from tools import handoff as ho  # noqa: E402
from tools import intake  # noqa: E402
from tools.pipeline import load_rules, rate_source, validate_config  # noqa: E402


def check_lock(settings: Settings) -> Check:
    try:
        validate_config(settings)
    except ConfigError as exc:
        return Check("guest sends locked to draft", FAIL, str(exc), "Edit config/agent.yaml.")
    return Check("guest sends locked to draft", PASS, "every guest-facing action is draft")


def check_intake(settings: Settings) -> Check:
    try:
        mode, why = ho.resolve_intake_detail(settings)
    except (ConfigError, ho.HandoffError) as exc:
        return Check("intake", FAIL, str(exc), "Set intake.mode: imap in config/agent.yaml, "
                     "or run `python3 tools/handoff.py init` and start inbox-router-ai.")
    if mode == "imap" and not ho.folder_ready(settings):
        return Check("intake", WARN, f"imap ({why}); handoff folder {ho.shown_dir(settings)} "
                     "is not set up, so quotes stay in the local store",
                     "Run `python3 tools/handoff.py init` when you add the follow-up agent.")
    return Check("intake", PASS, f"{mode} ({why})")


def check_rates(settings: Settings) -> Check:
    """Read rates and rooms exactly the way a real pass does."""
    try:
        src = rate_source(settings)
        # A real PMS is checked from today onward; the shipped sample is dated, so check all of it.
        start = date.today() if settings.systems.pms.adapter != "mock" else date(2000, 1, 1)
        rows = src.get_rates(start.isoformat(), (start + timedelta(days=36500)).isoformat())
        rooms = src.list_room_types()
    except Exception as exc:  # noqa: BLE001 - doctor never shows a traceback
        return Check("rates and rooms", FAIL, str(exc).splitlines()[0],
                     "See docs/integrations.md (PMS CSV).")
    where = (repo_root() / "fixtures" / "hotel") if settings.systems.pms.adapter == "mock" \
        else getattr(src, "dir", "the PMS")
    if not rooms:
        return Check("rates and rooms", FAIL, f"no rooms found in {where}/rooms.csv",
                     "Export your room types as rooms.csv: id, name, max_occupancy, count, rank.")
    if not rows:
        return Check("rates and rooms", WARN,
                     f"{len(rooms)} room types, but no rates from today onward in {where}/rates.csv",
                     "Export rates.csv: date, room_type_id, price, currency, min_los, available, closed.")
    if settings.systems.pms.adapter == "mock":
        return Check("rates and rooms", WARN, f"{len(rooms)} room types, {len(rows)} rate rows "
                     "(shipped sample fixtures, not your property)",
                     "Set systems.pms.adapter: csv and put your exports in data/imports/.")
    return Check("rates and rooms", PASS, f"{len(rooms)} room types, {len(rows)} rate rows in {where}")


def check_rules(settings: Settings) -> Check:
    try:
        rules = load_rules(settings)
    except ConfigError as exc:
        return Check("rate rules", FAIL, str(exc), "Fix knowledge/rate-rules.yaml.")
    plans = ", ".join(rules.plans) or "none"
    return Check("rate rules", PASS, f"city tax {rules.city_tax_per_person_night:g} per person night; "
                 f"plans: {plans}")


def check_mailboxes(settings: Settings) -> list[Check]:
    out = []
    for box in intake.mailboxes(settings):
        label = f"mailbox {box['name']}"
        if settings.systems.email.adapter != "imap":
            out.append(Check(label, PASS, f"{box['address']} via the {settings.systems.email.adapter} adapter"))
            continue
        health = intake.email_adapter_for(settings, box).ping()
        out.append(Check(label, PASS if health.ok else FAIL,
                         health.detail or box["address"], health.fix_hint))
    return out


def check_prompts(settings: Settings) -> Check:
    names = [f"prompts/{t}.md" for t in ("gate", "extract", "reply")]
    names += [f"prompts/schemas/{t}.json" for t in ("gate", "extract", "reply")]
    missing = [n for n in names if not (REPO_ROOT / n).is_file()]
    if missing:
        return Check("prompts", FAIL, f"missing {', '.join(missing)}", "Restore them from git.")
    return Check("prompts", PASS, "gate, extract and reply prompts + schemas present")


def main() -> int:
    try:
        settings = load_settings()
    except ConfigError as exc:
        checks = run_checks(None) + [Check("config", FAIL, str(exc),
                                           "Fix config/hotel.yaml or config/agent.yaml.")]
        return print_table(checks, title="Inbox Enquiry AI - doctor")
    extras = [check_lock, check_intake, check_rates, check_rules, check_prompts]
    checks = run_checks(settings, extra=extras)
    checks += check_mailboxes(settings)
    return print_table(checks, title="Inbox Enquiry AI - doctor")


if __name__ == "__main__":
    raise SystemExit(main())
