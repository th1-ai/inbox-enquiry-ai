"""The whole Quoter loop on the bundled fixtures, provider=mock. No network, no credentials."""

from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, load_settings, repo_root  # noqa: E402
from core.llm import LLMPendingInteractive  # noqa: E402
from core.review import approve  # noqa: E402
from tools import decisions, handoff as ho, intake  # noqa: E402
from tools.pipeline import (local_quote, open_store, process_inbound, rate_source,  # noqa: E402
                            validate_config)
from tools.run import one_pass, run_pass  # noqa: E402


def _setup(tmp_path, *, init=False, **kw):
    s = load_settings(provider="mock", mode="shadow", **kw)
    s.agent["handoff"] = {**(s.agent.get("handoff") or {}), "dir": str(tmp_path / "hf")}
    if init:
        ho.init_folder(s)
    return s, open_store(s, path=tmp_path / "t.db")


def _inbounds(s):
    return [intake.from_message(s, m, b, save=False) for b, m in intake.fetch_imap(s, limit=50)]


def _by(inbounds, slug):
    return next(i for i in inbounds if slug in i["message_id_header"])


def _process_all(s, store):
    src = rate_source(s)
    return {i["message_id_header"].strip("<>").split("@")[0]: process_inbound(s, store, i, src, provider="mock")
            for i in _inbounds(s)}


def test_every_fixture_lands_where_the_spec_says(tmp_path):
    s, store = _setup(tmp_path)
    out = _process_all(s, store)
    status = {k.split("-", 2)[2]: v.item.review_status for k, v in out.items()}
    assert status["june-rates"] == "pending_review"
    assert status["weekend"] == "pending_review"
    assert status["six-rooms"] == "skipped" and out["enq-03-six-rooms"].outcome == "returned"
    assert out["enq-03-six-rooms"].return_reason == "5+ rooms: group desk"
    assert status["book-the-deluxe"] == "needs_human"
    assert status["italian"] == "needs_human"
    assert status["no-dates"] == "pending_review"
    assert status["king-with-dog"] == "pending_review"
    assert status["towels"] == "skipped" and "not for the Quoter" in out["enq-08-towels"].summary
    assert "automatic mail" in out["enq-10-out-of-office"].summary
    assert "newsletter" in out["enq-09-newsletter"].summary or "automatic" in out["enq-09-newsletter"].summary


def test_quote_is_priced_from_the_rate_sheet(tmp_path):
    s, store = _setup(tmp_path)
    out = _process_all(s, store)["enq-01-june-rates"]
    item = out.item
    names = [o["name"] for o in item.payload["_computed"]["options"]]
    assert names == ["Deluxe King", "Standard Queen"]           # double-double sold out, suite closed
    assert out.quote_id == "Q-ENQ-20260518-0001"
    assert "$738" in item.draft["body"] and "$588" in item.draft["body"]
    assert item.draft["subject"] == "Your quote for 12-15 June [Q-ENQ-20260518-0001]"
    assert item.draft["body"].count("Q-ENQ-20260518-0001") == 1 and "[[QUOTE_ID]]" not in item.draft["body"]
    assert local_quote(store, "Q-ENQ-20260518-0001")["total"] == 738


def test_full_weekend_offers_the_nearest_dates(tmp_path):
    s, store = _setup(tmp_path)
    item = _process_all(s, store)["enq-02-weekend"].item
    alts = item.payload["_computed"]["alternatives"]
    assert [a["shift"] for a in alts] == [-2, 2]
    assert not item.payload["_computed"]["options"]


def test_dogs_question_is_answered_from_knowledge_and_occupancy_filters(tmp_path):
    s, store = _setup(tmp_path)
    item = _process_all(s, store)["enq-07-king-with-dog"].item
    names = [o["name"] for o in item.payload["_computed"]["options"]]
    assert names == ["Deluxe King", "Double Double", "Junior Suite"]   # queen sleeps 2, a child is the third
    assert "$40 per stay" in item.draft["body"]


def test_unsupported_language_gets_an_english_draft_and_a_person(tmp_path):
    s, store = _setup(tmp_path)
    item = _process_all(s, store)["enq-05-italian"].item
    assert item.review_status == "needs_human"
    assert "guest wrote in it, not in hotel.languages" in item.draft["reasons"]
    assert item.draft["language"] == "en"


def test_a_missing_date_gets_one_clarifying_question_and_no_price(tmp_path):
    s, store = _setup(tmp_path)
    item = _process_all(s, store)["enq-06-no-dates"].item
    assert item.draft["mode"] == "clarify" and "$" not in item.draft["body"]
    assert item.draft["quote_id"] == "" and local_quote(store, "Q-ENQ-20260520-0001") is None


def test_accepted_quote_becomes_a_hand_over_to_a_person(tmp_path):
    s, store = _setup(tmp_path)
    out = _process_all(s, store)["enq-04-book-the-deluxe"]
    assert out.item.review_status == "needs_human"
    assert "guest accepted quote Q-ENQ-20260518-0001: book it in the PMS" in out.item.draft["reasons"]
    assert out.item.draft["mode"] == "handover"
    assert local_quote(store, "Q-ENQ-20260518-0001")["status"] == "accepted"


def test_post_draft_amount_check_catches_a_changed_price(tmp_path):
    s, store = _setup(tmp_path)
    path = repo_root() / "fixtures/expected/reply/enq-01-june-rates.json"
    data = json.loads(path.read_text())
    data["body_md"] = data["body_md"].replace("$738", "$639")
    path.write_text(json.dumps(data))
    item = _process_all(s, store)["enq-01-june-rates"].item
    assert item.review_status == "needs_human" and "draft price mismatch" in item.draft["reasons"]
    assert "missing $738" in item.draft["amount_problems"]
    assert "unexpected amount 639" in item.draft["amount_problems"]


def test_gbp_persona_formats_every_amount_in_pounds(tmp_path):
    s, store = _setup(tmp_path)
    s.hotel.currency = "GBP"
    path = repo_root() / "fixtures/expected/reply/enq-01-june-rates.json"
    data = json.loads(path.read_text())
    data["body_md"] = data["body_md"].replace("$", "£")
    path.write_text(json.dumps(data))
    item = _process_all(s, store)["enq-01-june-rates"].item
    assert item.review_status == "pending_review", item.draft["amount_problems"]
    assert "£738" in item.draft["body"]


def test_shadow_mode_sends_nothing_and_the_quote_file_waits_for_approval(tmp_path):
    s, store = _setup(tmp_path, init=True)
    item = _process_all(s, store)["enq-01-june-rates"].item
    quotes = ho.handoff_dir(s) / "quotes"
    assert not list(quotes.glob("*.json"))                      # a draft is not a quote record
    approved = approve(store, item.id)
    decisions.after_decision(s, store, approved, "approved")
    body = json.loads((quotes / "Q-ENQ-20260518-0001.json").read_text())
    assert body["shadow"] is True and body["status"] == "open" and body["total"] == 738
    assert body["subject"].endswith("[Q-ENQ-20260518-0001]") and body["mailbox_address"] == "reservations@example.com"
    assert decisions.send_approved(s, store) == {"sent": 0, "blocked": 1, "failed": 0}
    assert store.counts().get("sent", 0) == 0
    assert not (repo_root() / "data/exports/sent_email.jsonl").exists()


def test_rerun_does_not_process_or_number_twice(tmp_path):
    s, store = _setup(tmp_path)
    first = run_pass(s, store, store, limit=50, provider="mock")[1]
    again = run_pass(s, store, store, limit=50, provider="mock")[1]
    assert first["processed"] == 10 and again["processed"] == 0
    assert store.db.execute("SELECT value FROM sequences WHERE name='quote'").fetchone()[0] == 4


def test_dry_run_writes_no_items_numbers_or_handoff_files(tmp_path):
    s, store = _setup(tmp_path, init=True, dry_run=True)
    before = sorted(str(p) for p in ho.handoff_dir(s).rglob("*"))
    code, stats = one_pass(s, store, limit=50, provider="mock")
    assert code == 0 and stats["drafted"] == 6
    assert store.counts() == {} and store.db.execute("SELECT COUNT(*) FROM sequences").fetchone()[0] == 0
    assert sorted(str(p) for p in ho.handoff_dir(s).rglob("*")) == before
    again = one_pass(s, store, limit=50, provider="mock")[1]          # twice: no IntegrityError
    assert again["drafted"] == 6
    runs = store.db.execute("SELECT stats_json FROM runs").fetchall()
    assert len(runs) == 2 and all(json.loads(r[0]).get("dry_run") for r in runs)


def test_guest_facing_send_is_refused_in_config(tmp_path):
    s, _ = _setup(tmp_path)
    s.agent["autonomy"]["quote_reply"] = "send"
    with pytest.raises(ConfigError) as err:
        validate_config(s)
    assert "locked to 'draft'" in str(err.value) and "\n" not in str(err.value)


def test_interactive_pause_resumes_at_the_open_stage(tmp_path):
    s, store = _setup(tmp_path, init=True)
    s.llm.provider = "interactive"
    src = rate_source(s)
    inbound = _by(_inbounds(s), "enq-01-june-rates")
    asked = []
    for _ in range(8):
        try:
            out = process_inbound(s, store, inbound, src)
            break
        except LLMPendingInteractive as pause:
            task = pause.pending_id.split("-", 1)[0]
            asked.append(task)
            if task == "gate":                                # nothing may be claimed before the gate answers
                assert not list((ho.handoff_dir(s) / "claims").glob("*.json"))
            fixture = json.loads((repo_root() / f"fixtures/expected/{task}/enq-01-june-rates.json").read_text())
            Path(pause.answer_path).write_text(json.dumps(fixture))
    assert asked == ["gate", "extract", "reply"]                 # each asked exactly once
    assert out.item.review_status == "pending_review"
    assert (ho.handoff_dir(s) / "claims" / f"{inbound['dedup_key']}.json").exists()
    assert store.db.execute("SELECT value FROM sequences WHERE name='quote'").fetchone()[0] == 1


def _handoff_copy(tmp_path):
    dest = tmp_path / "hf"
    shutil.copytree(repo_root() / "fixtures/handoff", dest)
    (dest / "router.heartbeat.json").write_text(json.dumps(
        {"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "pass_id": "t", "mailboxes": []}))
    return dest


def test_handoff_mode_and_imap_mode_make_the_same_items(tmp_path):
    imap_s, imap_store = _setup(tmp_path / "a" if (tmp_path / "a").mkdir() is None else tmp_path)
    run_pass(imap_s, imap_store, imap_store, limit=50, provider="mock")

    sub = tmp_path / "b"
    sub.mkdir()
    ho_s, ho_store = _setup(sub)
    _handoff_copy(sub)
    ho_s.agent["intake"] = {"mode": "auto"}
    assert ho.resolve_intake(ho_s) == "handoff"
    code, stats = run_pass(ho_s, ho_store, ho_store, limit=50, provider="mock")
    assert code == 0 and stats["processed"] == 7

    for item in ho_store.list_items(kind="email", limit=50):
        twin = imap_store.get_by_external("email", item.external_id)
        assert twin is not None, "same email, same dedup_key in both modes"
        assert (twin.review_status, twin.intent) == (item.review_status, item.intent)
        assert (twin.draft or {}).get("body") == (item.draft or {}).get("body")
    root = ho.handoff_dir(ho_s)
    assert len(list((root / "done" / "enquiry").glob("*/*.json"))) == 6
    assert len(list((root / "returned").glob("*.json"))) == 1
    assert not list((root / "queue" / "enquiry").glob("*.json"))
    assert not list((root / "claimed" / "enquiry").glob("*.json"))


def test_live_send_goes_out_threaded_and_records_quote_thread_and_done(tmp_path):
    s, store = _setup(tmp_path, init=True)
    out = _process_all(s, store)["enq-01-june-rates"]
    s.mode = "live"                                            # the approval below is what lets it through
    approved = approve(store, out.item.id)
    decisions.after_decision(s, store, approved, "approved")
    assert not list((ho.handoff_dir(s) / "quotes").glob("*.json"))     # live: written after the send
    assert decisions.send_approved(s, store) == {"sent": 1, "blocked": 0, "failed": 0}
    sent = json.loads((repo_root() / "data/exports/sent_email.jsonl").read_text().splitlines()[0])
    assert sent["to"] == ["dana.whitfield@example.com"]
    assert sent["in_reply_to"] == "<enq-01-june-rates@guest.example.com>"
    quote = json.loads((ho.handoff_dir(s) / "quotes" / "Q-ENQ-20260518-0001.json").read_text())
    assert quote["shadow"] is False and quote["sent_message_id"].startswith("mock-")
    thread = ho.find_thread([quote["sent_message_id"]], s)
    assert thread["agent"] == "enquiry" and thread["quote_id"] == "Q-ENQ-20260518-0001"
    assert store.get_item(out.item.id).review_status == "sent"
    assert local_quote(store, "Q-ENQ-20260518-0001")["status"] == "sent"
