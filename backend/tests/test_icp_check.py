"""The last check before a cold mail, and merged copies staying merged."""
import pytest
from bson import ObjectId

from leads import canonical_ingestion as ci, company_fit, icp_check
from tests._fakemongo import FakeDB


@pytest.fixture(autouse=True)
def _rules(monkeypatch):
    monkeypatch.setattr(ci, "company_role", lambda d: {"bigclient.com": "Client"}.get(d))
    monkeypatch.setattr(company_fit, "lookup", lambda *a, **k: {"type": "brand", "name": "Acme"})


def client(**kw):
    c = {"email_automation": FakeDB(), "torpedo": FakeDB()}
    c["email_automation"]["leads_enriched"].insert_one({
        "_id": ObjectId(), "email": "a@acme.com", "email_status": "Valid", "business": "Survey Fieldwork", **kw})
    return c


def gate(c, business="sfw", email="a@acme.com"):
    return icp_check.gate(email, business, "Acme", "Head", client=c)[0]


@pytest.mark.parametrize("value,want", [
    ("Survey Fieldwork", "sfw"), ("Survey Fieldwork (SFW)", "sfw"), ("cogentix", "cogentix"), ("BIMwave", "bimwave"),
    ("C", "bimwave"), ("No fit", "No fit"), ("", None), (None, None), ("Both", None)])
def test_icp_names(value, want):
    assert icp_check.parse_icp(value) == want


def test_only_the_records_icp_is_mailed():
    assert gate(client()) == "send"
    assert gate(client(), "bimwave") == "stop"
    assert gate(client(business="")) == "hold"
    assert gate(client(), email="unknown@acme.com") == "hold"


@pytest.mark.parametrize("mark", [
    {"segment": "client"}, {"company_relationship": "vendor"}, {"lead_status": "Negative"}, {"mail_two_way": True},
    {"stage": "won"}, {"transferred_to_vendor_leads": True}, {"superseded_by": "x"}, {"cold_outreach_blocked": True},
    {"email_status": "bounced"}, {"business": "No fit"}])
def test_people_who_must_not_get_cold_mail_are_stopped(mark):
    assert gate(client(**mark)) == "stop"


def test_a_client_by_address_or_company_is_stopped(monkeypatch):
    assert gate(client(email="a@bigclient.com"), email="a@bigclient.com") == "stop"
    monkeypatch.setattr(company_fit, "lookup", lambda *a, **k: {"relationship": "client", "name": "Acme"})
    assert gate(client()) == "stop"


def test_a_merged_copy_does_not_come_back_or_overwrite_the_kept_record(monkeypatch):
    u1, u2 = "https://www.linkedin.com/in/asha-rao", "https://in.linkedin.com/in/asha-rao"
    c = client(title="Head", linkedin_url=u1, merged_emails=["old@else.com"], merged_linkedin=[u2], merged_raw_ids=["raw2"])
    col = c["email_automation"]["leads_enriched"]
    kept = str(col.docs[0]["_id"])
    monkeypatch.setattr(ci, "leads_enriched", col)
    for raw, key in (({"email": "old@else.com", "linkedin_url": u1, "title": "Old"}, "raw9"),
                     ({"email": None, "linkedin_url": u2, "title": "Old"}, "raw8"),
                     ({"email": "x@y.com", "linkedin_url": None, "title": "Old"}, "raw2")):
        assert ci.sync_to_enriched(raw, key) == kept
    assert len(col.docs) == 1 and col.docs[0]["title"] == "Head"
