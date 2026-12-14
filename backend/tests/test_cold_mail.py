"""Add to cold mail: the selected people go into their unit's campaign, everyone else is left out with a reason."""
from datetime import datetime

import pytest
from bson import ObjectId

from leads import canonical_ingestion as ci, cold_mail, company_fit
from tests._fakemongo import FakeDB

NOW = datetime(2026, 12, 14, 12, 0)
CAMP = {"sfw": "c-sfw", "cogentix": "c-cog", "bimwave": "c-bim"}


@pytest.fixture(autouse=True)
def _rules(monkeypatch):
    monkeypatch.setattr(ci, "company_role", lambda d: {"bigclient.com": "Client"}.get(d))
    monkeypatch.setattr(company_fit, "lookup", lambda name, *a, **k:
                        {"relationship": "vendor", "name": name} if name == "Our Vendor" else None)


@pytest.fixture
def c(monkeypatch):
    from app.services import email_structure
    monkeypatch.setattr(email_structure, "bounced_addresses", lambda client: set())
    client = {"email_automation": FakeDB(), "torpedo": FakeDB()}
    for unit, cid in CAMP.items():
        client["torpedo"]["outreach_campaigns_v2"].insert_one({"campaign_id": cid, "business": unit, "is_active": True})
    client["torpedo"]["outreach_campaigns_v2"].insert_one({"campaign_id": "old", "business": "bimwave", "is_active": False})
    client["torpedo"]["outreach_sends_v2"].distinct = lambda *a, **k: []
    client["email_automation"]["leads_enriched"].distinct = lambda *a, **k: []
    return client


def person(c, email="a@acme.com", **kw):
    d = {"_id": ObjectId(), "email": email, "name": "Asha Rao", "company_name": "Acme", "title": "Head of Insights",
         "email_status": "Valid", "business": "Survey Fieldwork", **kw}
    c["email_automation"]["leads_enriched"].insert_one(d)
    return d["_id"]


def queue(c):
    return c["torpedo"]["outreach_leads_v2"].docs


def add(c, *ids, apply=True):
    return cold_mail.add_people(c, list(ids), apply, "someone", NOW)


def why(r):
    return {x["why"]: x["n"] for x in r["left_out"]}


def test_each_person_goes_to_the_campaign_of_their_unit_once(c):
    ids = [person(c), person(c, "b@acme.com", business="Cogentix Research"), person(c, "c@acme.com", business="BIMwave")]
    look = add(c, *ids, apply=False)
    assert look["added"] == {"sfw": 1, "cogentix": 1, "bimwave": 1} and not queue(c)
    assert add(c, *ids)["total"] == 3
    assert {r["email"]: r["campaign_id"] for r in queue(c)} == {
        "a@acme.com": "c-sfw", "b@acme.com": "c-cog", "c@acme.com": "c-bim"}
    row = queue(c)[0]
    assert (row["workflow_status"], row["current_step"], row["sendable"]) == ("not_started", 0, True)
    assert row["lead_id"] == str(ids[0]) and row["first_name"] == "Asha"
    again = add(c, *ids)
    assert again["total"] == 0 and why(again) == {"Already in this campaign": 3} and len(queue(c)) == 3


@pytest.mark.parametrize("over,reason", [
    ({"business": ""}, "No business unit"), ({"business": "No fit"}, "No business fit"),
    ({"email": ""}, "No email address"), ({"email_status": "Unknown"}, "Email not verified"),
    ({"email_status": "bounced"}, "Bounced or unsubscribed"), ({"segment": "client"}, "Client"),
    ({"email": "a@bigclient.com"}, "Client"), ({"lead_status": "Negative"}, "Not interested"),
    ({"company_name": "Our Vendor"}, "Company is our client, vendor or competitor"),
    ({"transferred_to_vendor_leads": True}, "Moved to Vendors")])
def test_who_is_left_out(c, over, reason):
    r = add(c, person(c, **over))
    assert r["total"] == 0 and why(r) == {reason: 1} and not queue(c)


def test_unsubscribed_people_are_left_out(c):
    c["email_automation"]["suppression_list"].insert_one({"email": "a@acme.com", "reason": "unsubscribe"})
    assert why(add(c, person(c))) == {"Bounced or unsubscribed": 1}


@pytest.mark.parametrize("camp,reason", [("c-cog", "Already mailed by Cogentix Research"), ("c-sfw", "Already had this campaign")])
def test_someone_already_mailed_is_left_out_also_at_an_earlier_address(c, camp, reason):
    c["torpedo"]["outreach_sends_v2"].insert_one({"email": "old@acme.com", "campaign_id": camp, "status": "sent"})
    r = add(c, person(c, previous_emails=["old@acme.com"]))
    assert why(r) == {reason: 1} and not queue(c)


def test_waiting_in_another_campaign_moves_to_the_unit(c):
    c["torpedo"]["outreach_leads_v2"].insert_one(
        {"email": "a@acme.com", "campaign_id": "c-cog", "workflow_status": "not_started", "current_step": 0})
    assert add(c, person(c))["added"] == {"sfw": 1}
    assert {r["campaign_id"]: r["workflow_status"] for r in queue(c)} == {
        "c-cog": "moved_to_correct_bucket", "c-sfw": "not_started"}


@pytest.mark.parametrize("status,step,back", [
    ("held_campaign_rule", 0, "not_started"), ("held_campaign_rule", 2, "in_sequence"), ("completed", 4, None),
    ("suppressed", 1, None), ("paused_unauthorized_enroll", 0, None)])
def test_someone_put_aside_goes_back_in_line_but_a_finished_or_stopped_one_does_not(c, status, step, back):
    c["torpedo"]["outreach_leads_v2"].insert_one(
        {"email": "a@acme.com", "campaign_id": "c-sfw", "workflow_status": status, "current_step": step})
    assert add(c, person(c))["total"] == (1 if back else 0)
    assert [r["workflow_status"] for r in queue(c)] == [back or status]


def test_same_address_twice_is_added_once(c):
    r = add(c, person(c), person(c, name="A. Rao"))
    assert r["total"] == 1 and why(r) == {"Same address selected twice": 1} and len(queue(c)) == 1


def test_says_whether_sending_is_on_and_never_changes_it(c):
    sw = c["torpedo"]["outreach_kill_switch"]
    assert add(c, person(c), apply=False)["sending"] == []  # no switch = off
    sw.insert_one({"_id": "global", "paused": False})
    sw.insert_one({"_id": "bu:sfw", "paused": False})
    before = [dict(d) for d in sw.docs]
    assert add(c, person(c, "z@acme.com"))["sending"] == ["sfw"]
    assert sw.docs == before and not c["torpedo"]["outreach_sends_v2"].docs
