"""The inbox-handoff/1 contract (tools/handoff.py): keys, claims, queue, quotes, dry-run."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, load_settings  # noqa: E402
from tools import handoff as ho  # noqa: E402

BOX = "Reservations@Example.com"


def _settings(tmp_path, **kw):
    s = load_settings(provider="mock", mode="shadow", **kw)
    s.agent["handoff"] = {**(s.agent.get("handoff") or {}), "dir": str(tmp_path / "hf")}
    return s


def _queued(s, name="ho_aaaaaaaaaaaaaaaa_1", created="2026-06-02T08:12:04Z"):
    root = ho.init_folder(s)
    data = json.loads((REPO_ROOT / "fixtures/handoff/queue/enquiry" /
                       sorted(p.name for p in (REPO_ROOT / "fixtures/handoff/queue/enquiry").glob("*.json"))[0]
                       ).read_text())
    data.update(handoff_id=name, dedup_key=name[3:19], created_at=created)
    path = root / "queue" / "enquiry" / f"{name}.json"
    path.write_text(json.dumps(data))
    return path


def test_dedup_key_follows_the_contract():
    msg = {"message_id_header": "<A1B2@Mail.Example.com>"}
    expected = hashlib.sha256(b"reservations@example.com\na1b2@mail.example.com").hexdigest()[:16]
    assert ho.dedup_key(msg, BOX) == expected
    assert ho.dedup_key({"message_id_header": "a1b2@mail.example.com"}, BOX) == expected
    nomsg = {"from_email": "Dana@Example.com", "subject": "Hi", "received_at": "2026-06-02T08:11:40Z",
             "body_text": "x" * 800}
    raw = "dana@example.com\nHi\n2026-06-02T08:11:40Z\n" + "x" * 500
    assert ho.dedup_key(nomsg, BOX) == hashlib.sha256(raw.encode()).hexdigest()[:16]


def test_ids_and_quote_ids():
    assert ho.make_handoff_id("3f9a2c1b7d4e8a90", 2) == "ho_3f9a2c1b7d4e8a90_2"
    assert ho.thread_key("<A1B2@x>") == ho.thread_key("a1b2@x")
    when = datetime(2026, 6, 2, tzinfo=timezone.utc)
    assert ho.make_quote_id(7, when, "ENQ") == "Q-ENQ-20260602-0007"


def test_atomic_claim_moves_the_file_and_stamps_it(tmp_path):
    s = _settings(tmp_path)
    queued = _queued(s)
    claimed = ho.claim_next("enquiry", s)
    assert len(claimed) == 1 and not queued.exists()
    h = claimed[0]
    assert h.path.parent.name == "enquiry" and h.path.parent.parent.name == "claimed"
    assert h.data["status"] == "claimed" and h.data["history"][-1]["by"] == "inbox-enquiry-ai"
    # a second pass resumes what we already hold instead of losing it
    assert [x.handoff_id for x in ho.claim_next("enquiry", s)] == [h.handoff_id]


def test_finish_and_return_write_the_documented_folders(tmp_path):
    s = _settings(tmp_path)
    _queued(s, "ho_aaaaaaaaaaaaaaaa_1")
    _queued(s, "ho_bbbbbbbbbbbbbbbb_1", created="2026-06-02T09:00:00Z")
    first, second = ho.claim_next("enquiry", s)
    done = ho.finish(first, {"outcome": "drafted", "item_id": "42", "summary": "Quoted 2 room types"}, s)
    assert done.parent.parent.name == "enquiry" and done.parent.parent.parent.name == "done"
    body = json.loads(done.read_text())
    assert body["status"] == "done" and body["result"]["by"] == "inbox-enquiry-ai"
    again = ho.update_done(first.handoff_id, {"outcome": "sent"}, "sent", s)
    assert again == done and json.loads(done.read_text())["result"]["outcome"] == "sent"
    back = ho.return_to_router(second, "5+ rooms: group desk", s)
    assert back.parent.name == "returned"
    assert json.loads(back.read_text())["result"]["outcome"] == "skipped"
    assert not list((ho.handoff_dir(s) / "claimed" / "enquiry").glob("*.json"))


def test_claims_are_exclusive_and_dry_run_writes_nothing(tmp_path):
    s = _settings(tmp_path)
    ho.init_folder(s)
    assert ho.claim_email("0123456789abcdef", "inbox-enquiry-ai", "", s) is True
    assert ho.claim_email("0123456789abcdef", "inbox-enquiry-ai", "", s) is True   # same owner
    assert ho.claim_email("0123456789abcdef", "inbox-groups-ai", "", s) is False   # taken
    assert ho.claim_owner("0123456789abcdef", s) == "inbox-enquiry-ai"
    d = _settings(tmp_path, dry_run=True)
    before = sorted(str(p) for p in ho.handoff_dir(d).rglob("*"))
    assert ho.claim_email("fedcba9876543210", "inbox-enquiry-ai", "", d) is True
    assert ho.write_heartbeat("enquiry", d) is False
    assert ho.write_quote({"quote_id": "Q-ENQ-20260602-0001"}, d) is None
    assert ho.register_thread("<m@x>", "enquiry", 1, "", d) is None
    assert sorted(str(p) for p in ho.handoff_dir(d).rglob("*")) == before


def test_heartbeat_and_intake_choice(tmp_path):
    s = _settings(tmp_path)
    s.agent["intake"] = {"mode": "auto"}
    assert ho.resolve_intake(s) == "imap"                      # no folder, no router
    ho.init_folder(s)
    ho.write_heartbeat("enquiry", s)
    beat = json.loads((ho.handoff_dir(s) / "agents" / "enquiry.heartbeat.json").read_text())
    assert beat["slug"] == "inbox-enquiry-ai" and beat["mode"] == "shadow"
    fresh = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    router = ho.handoff_dir(s) / "router.heartbeat.json"
    router.write_text(json.dumps({"at": fresh, "pass_id": "p", "mailboxes": []}))
    assert ho.resolve_intake(s) == "handoff"
    old = (datetime.now(timezone.utc) - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    router.write_text(json.dumps({"at": old}))
    assert ho.resolve_intake(s) == "imap"


def test_handoff_mode_without_a_folder_says_exactly_what_to_do(tmp_path):
    s = _settings(tmp_path)
    s.agent["intake"] = {"mode": "handoff"}
    with pytest.raises(ho.HandoffError) as err:
        ho.resolve_intake(s)
    assert str(err.value).startswith("handoff folder ")
    assert "not found: run inbox-router-ai setup or set intake.mode: imap" in str(err.value)
    s.agent["intake"] = {"mode": "sideways"}
    with pytest.raises(ConfigError):
        ho.resolve_intake(s)


def test_a_file_with_another_contract_is_left_untouched(tmp_path, capsys):
    s = _settings(tmp_path)
    path = _queued(s)
    data = json.loads(path.read_text())
    data["contract"] = "inbox-handoff/9"
    path.write_text(json.dumps(data))
    assert ho.claim_next("enquiry", s) == []
    assert path.exists() and "left untouched" in capsys.readouterr().err


def test_quotes_threads_and_updates(tmp_path):
    s = _settings(tmp_path)
    ho.init_folder(s)
    quote = {"quote_id": "Q-ENQ-20260602-0007", "guest_email": "dana@example.com",
             "sent_at": "2026-06-02T08:40:00Z", "total": 1245.0, "currency": "USD"}
    path = ho.write_quote(quote, s)
    body = json.loads(path.read_text())
    assert body["contract"] == "inbox-handoff/1" and body["status"] == "open"
    assert body["chases"] == [] and body["shadow"] is False and body["agent"] == "enquiry"
    assert [q["quote_id"] for q in ho.read_quotes("open", s)] == ["Q-ENQ-20260602-0007"]
    ho.update_quote("Q-ENQ-20260602-0007", s, status="declined", closed_reason="no")
    assert ho.read_quotes("open", s) == [] and len(ho.read_quotes("declined", s)) == 1
    t = ho.register_thread("<q7@mail.example.com>", "enquiry", 42, "Q-ENQ-20260602-0007", s)
    assert t.name == ho.thread_key("<q7@mail.example.com>") + ".json"
    assert ho.find_thread(["<nope@x>", "<Q7@mail.example.com>"], s)["quote_id"] == "Q-ENQ-20260602-0007"
    with pytest.raises(ho.HandoffError):
        ho.update_quote("not-a-quote", s, status="x")


def test_nothing_is_written_to_a_folder_that_was_never_set_up(tmp_path):
    s = _settings(tmp_path)
    assert not ho.folder_ready(s)
    assert ho.write_quote({"quote_id": "Q-ENQ-20260602-0001"}, s) is None
    assert ho.claim_email("abc", "inbox-enquiry-ai", "", s) is True
    assert not (tmp_path / "hf").exists()
