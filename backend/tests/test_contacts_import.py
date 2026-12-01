"""Sales > Contacts add/import write to leads_enriched (the collection the page
lists) through ingest_lead, never cold-emailed, at the chosen stage."""
import asyncio
import pytest
from fastapi import HTTPException

from leads import router as lr
import leads.canonical_ingestion as ci


@pytest.fixture
def calls(monkeypatch):
    seen = {"ingest": [], "update": []}

    def fake_ingest(payload, source, detail, skip=False):
        seen["ingest"].append((payload, source, detail))
        if payload["email"] == "known@x.com":
            return {"success": True, "action": "updated", "lead_id": "65f000000000000000000002"}
        if payload["email"] == "junk@x.com":
            return {"success": True, "action": "skipped", "lead_id": None, "error": "unknown_company"}
        return {"success": True, "action": "inserted", "lead_id": "65f000000000000000000001"}

    async def fake_update(lead_id, data):
        seen["update"].append((lead_id, data))
        return {"lead": {"_id": lead_id, **data}, "account_created": None}

    monkeypatch.setattr(ci, "ingest_lead", fake_ingest)
    monkeypatch.setattr(lr, "update_lead_by_id_endpoint", fake_update)
    return seen


def run(coro):
    return asyncio.run(coro)


def test_import_sets_stage_and_blocks_cold_outreach(calls):
    out = run(lr.import_contacts({"stage": "won", "contacts": [
        {"email": "new@x.com", "first_name": "A"}, {"email": "known@x.com"},
        {"email": "junk@x.com"}, {"first_name": "no email"}]}))
    assert (out["inserted"], out["updated"], out["skipped"]) == (1, 1, 2)
    assert all(src == "manual" and p["cold_outreach_blocked"] for p, src, _ in calls["ingest"])
    assert all(d["stage"] == "won" and d["cold_outreach_blocked"] for _, d in calls["update"])
    assert {e["row"] for e in out["errors"]} == {3, 4}


def test_import_rejects_unknown_stage_and_empty(calls):
    with pytest.raises(HTTPException):
        run(lr.import_contacts({"stage": "outreach", "contacts": [{"email": "a@x.com"}]}))
    with pytest.raises(HTTPException):
        run(lr.import_contacts({"contacts": []}))


def test_manual_contact_defaults_to_discovery_call(calls):
    out = run(lr.create_manual_contact({"email": "new@x.com", "name": "A B"}))
    assert out["action"] == "inserted" and calls["update"][0][1]["stage"] == "discovery_call"
