"""
River sampling publisher layer (services/river.py, 2026-12-05): settings, the
payout ledger (held -> approved / rejected -> paid), reconciliation against the
project lifecycle and client rejects, quality auto-pause, postbacks, the Panel
offer, and its wiring into /api/store and the client redirects.
"""
import asyncio
from datetime import datetime

import pytest
from bson import ObjectId

from services import river
from tests.test_respondent_quality import FakeDatabase
from tests.test_survey_routing import _project, _store, env  # noqa: F401  (env is a fixture)


def run(coro):
    return asyncio.run(coro)


def _publisher(vid="7001", **river_settings):
    return {"_id": ObjectId(), "vid": vid, "vendorName": "Daily Quiz Media", "vendorType": "Publisher",
            "vendorVariable": "id", "terminateRD": ["https://pub.example/term?x=1"],
            "river": {**river.DEFAULTS, "dashboardToken": "t" * 48, **river_settings}}


class FakeResp:
    def __init__(self, code):
        self.status_code = code


class FakeHttp:
    def __init__(self, code=200):
        self.code, self.urls = code, []

    async def get(self, url):
        self.urls.append(url)
        return FakeResp(self.code)


# --- settings -------------------------------------------------------------------

def test_clean_settings_validates_and_dedupes():
    s, err = river.clean_settings({"currency": "usd", "defaultPayoutCents": 120,
                                   "countryRates": [{"country": "gb", "payoutCents": 200},
                                                    {"country": "UK", "payoutCents": 250}]})
    assert err == "" and s["currency"] == "USD" and s["defaultPayoutCents"] == 120
    assert s["countryRates"] == [{"country": "UK", "payoutCents": 250}]  # GB == UK, last wins
    assert len(s["dashboardToken"]) == 48

    assert river.clean_settings({"currency": "XYZ"})[1]
    assert river.clean_settings({"defaultPayoutCents": -1})[1]
    assert river.clean_settings({"countryRates": [{"country": "USA", "payoutCents": 1}]})[1]
    assert "CLICK_ID" in river.clean_settings({"postbackUrl": "https://pub.example/pb?x=1"})[1]
    assert river.clean_settings({"postbackEnabled": True})[1]  # no URL yet
    assert river.clean_settings({"panelSlug": "bad slug!"})[1]


def test_rate_for_country_and_default():
    v = _publisher(defaultPayoutCents=100, countryRates=[{"country": "US", "payoutCents": 250}])
    assert river.rate_for(v, "us") == 250
    assert river.rate_for(v, "IN") == 100


def test_entry_and_dashboard_links():
    v = _publisher()
    assert river.entry_link(v).endswith("/takesurvey?api=false&route=1&vid=7001&rid=CLICK_ID")
    assert river.dashboard_link(v).endswith("/api/river/p/" + "t" * 48)


# --- panel offer --------------------------------------------------------------------

def test_panel_offer_only_for_publishers_with_a_slug_and_never_blocked():
    rec = {"respondentId": "click-9"}
    assert river.panel_offer_url(_publisher(panelSlug=""), rec) is None
    url = river.panel_offer_url(_publisher(panelSlug="dqm"), rec)
    assert url.endswith("/signup?src=dqm&sid=click-9")
    assert river.panel_offer_url(_publisher(panelSlug="dqm", panelOffer=False), rec) is None
    assert river.panel_offer_url(_publisher(panelSlug="dqm"), {**rec, "sfwBand": "block"}) is None
    assert river.panel_offer_url({**_publisher(panelSlug="dqm"), "vendorType": "Panel"}, rec) is None


# --- ledger ---------------------------------------------------------------------------

def _complete_record(country="US", survey="101", project_id=None, **extra):
    return {"_id": ObjectId(), "vendorId": "7001", "respondentId": "click-1", "countryCode": country,
            "assignedSurveyId": survey, "projectId": str(project_id or ObjectId()), "status": "COMPLETE", **extra}


def test_record_complete_freezes_rate_once_and_posts_back():
    db = FakeDatabase()
    http = FakeHttp()
    v = _publisher(defaultPayoutCents=150, postbackEnabled=True, postbackEvents=["complete", "approved"],
                   postbackUrl="https://pub.example/pb?cid={CLICK_ID}&e={EVENT}&p={PAYOUT}&c={CURRENCY}")
    rec = _complete_record()
    row = run(river.record_complete(db, v, rec, client=http, wait_postback=True))
    assert (row["status"], row["payoutCents"], row["clickId"], row["surveyNo"]) == ("held", 150, "click-1", "101")
    assert http.urls == ["https://pub.example/pb?cid=click-1&e=complete&p=1.50&c=USD"]
    assert db[river.LEDGER].docs[0]["postbacks"][0]["status"] == "sent"

    # a second redirect for the same RID never creates a second payable row
    v["river"]["defaultPayoutCents"] = 999
    again = run(river.record_complete(db, v, rec, client=http, wait_postback=True))
    assert again["payoutCents"] == 150 and len(db[river.LEDGER].docs) == 1


def test_postback_by_default_only_on_approval():
    v = _publisher(postbackEnabled=True, postbackUrl="https://pub.example/pb?cid={CLICK_ID}&e={EVENT}")
    row = {"_id": "r1", "clickId": "c1", "payoutCents": 100}
    assert river.postback_url(v, row, "complete") is None
    assert river.postback_url(v, row, "rejected") is None
    assert river.postback_url(v, row, "approved") == "https://pub.example/pb?cid=c1&e=approved"
    assert river.clean_settings({"postbackEvents": ["paid"]})[1]
    assert river.clean_settings({"postbackEvents": ["rejected", "approved"]})[0]["postbackEvents"] == ["approved", "rejected"]


def test_record_complete_ignores_non_publishers():
    db = FakeDatabase()
    assert run(river.record_complete(db, {**_publisher(), "vendorType": "Panel"}, _complete_record())) is None
    assert db[river.LEDGER].docs == []


def _reconcile_setup(project_status, rejected=False):
    db = FakeDatabase()
    url_col, projects, vendors = db["url_parameters"], db["projects"], db["vendors"]
    project = {"_id": ObjectId(), "surveyNo": "101", "lifecycle_status": project_status}
    projects.docs.append(project)
    v = _publisher(defaultPayoutCents=100)
    vendors.docs.append(v)
    rec = _complete_record(project_id=project["_id"])
    if rejected:
        rec.update({"clientRejected": True, "clientRejectReason": "straightliner"})
    url_col.docs.append(rec)
    run(river.record_complete(db, v, rec, wait_postback=True))
    return db, projects, vendors


def test_open_project_stays_held():
    db, projects, vendors = _reconcile_setup("live")
    out = run(river.reconcile(db, projects, vendors))
    assert out["stillHeld"] == 1 and db[river.LEDGER].docs[0]["status"] == "held"


def test_reconciled_project_approves_accepted_and_rejects_client_rejects():
    db, projects, vendors = _reconcile_setup("closed")
    assert run(river.reconcile(db, projects, vendors))["approved"] == 1
    assert db[river.LEDGER].docs[0]["status"] == "approved"

    db, projects, vendors = _reconcile_setup("invoiced", rejected=True)
    assert run(river.reconcile(db, projects, vendors))["rejected"] == 1
    row = db[river.LEDGER].docs[0]
    assert row["status"] == "rejected" and row["history"][-1]["reason"] == "straightliner"


def test_mark_paid_only_touches_approved():
    db, projects, vendors = _reconcile_setup("closed")
    run(river.reconcile(db, projects, vendors))
    assert run(river.mark_paid(db, "7001", "NEFT-123", by="ops")) == 1
    row = db[river.LEDGER].docs[0]
    assert (row["status"], row["paymentRef"]) == ("paid", "NEFT-123")
    assert run(river.mark_paid(db, "7001", "NEFT-124")) == 0


def test_high_reject_rate_pauses_publisher(monkeypatch):
    monkeypatch.setenv("RIVER_MIN_DECIDED", "4")
    monkeypatch.setenv("RIVER_MAX_REJECT_RATE", "0.25")
    db = FakeDatabase()
    v = _publisher()
    db["vendors"].docs.append(v)
    for status in ("approved", "approved", "rejected", "rejected"):
        db[river.LEDGER].docs.append({"_id": str(ObjectId()), "vid": "7001", "status": status})
    assert run(river.check_quality(db, db["vendors"], v)) is True
    stored = db["vendors"].docs[0]["river"]
    assert stored["paused"] is True and "50%" in stored["pausedReason"]


def test_stats_counts_entries_not_reroutes():
    db = FakeDatabase()
    v = _publisher(defaultPayoutCents=100)
    now = datetime.utcnow()
    db["url_parameters"].docs += [
        {"_id": ObjectId(), "vendorId": "7001", "createdAt": now},
        {"_id": ObjectId(), "vendorId": "7001", "createdAt": now, "routingAttempt": 2},  # same visitor
        {"_id": ObjectId(), "vendorId": "7001", "createdAt": now},
    ]
    db[river.LEDGER].docs += [
        {"_id": "a", "vid": "7001", "status": "held", "payoutCents": 100, "country": "US", "completedAt": now},
        {"_id": "b", "vid": "7001", "status": "rejected", "payoutCents": 100, "country": "US", "completedAt": now},
    ]
    s = run(river.stats(db, v, 30))
    assert (s["visits"], s["completes"], s["conversionRate"]) == (2, 2, 1.0)
    assert (s["pendingCents"], s["payableCents"], s["rejectRate"]) == (100, 0, 1.0)
    assert s["byCountry"]["US"] == {"completes": 2, "rejected": 1}


# --- wiring: /api/store and the client redirects ------------------------------------

def _add_publisher(env_tuple, **settings):
    _, _, _, db = env_tuple
    v = _publisher(**settings)
    db["vendors"].docs.append(v)
    return v


def test_publisher_complete_goes_on_the_ledger(env, monkeypatch):
    client, url_col, projects, db = env
    monkeypatch.setenv("SURVEY_ROUTING_ENABLED", "true")
    _add_publisher(env, defaultPayoutCents=175)
    projects.docs.append(_project("101", routing=True, priority=1))
    out = _store(client, route=True, vid="7001", rid="click-42").json()
    assert out["allocation_success"]
    resp = client.get("/surveycomplete", params={"rid": out["id"]}, follow_redirects=False)
    assert resp.status_code in (302, 307)
    row = db[river.LEDGER].docs[0]
    assert (row["_id"], row["clickId"], row["payoutCents"], row["status"]) == (out["id"], "click-42", 175, "held")


def test_publisher_dead_end_is_offered_panel_membership(env, monkeypatch):
    client, url_col, projects, db = env
    monkeypatch.setenv("SURVEY_ROUTING_ENABLED", "true")
    monkeypatch.setenv("ROUTING_MAX_ATTEMPTS", "1")
    _add_publisher(env, panelSlug="dqm")
    projects.docs.append(_project("101", routing=True, priority=1))
    out = _store(client, route=True, vid="7001", rid="click-43").json()
    resp = client.get("/surveyterminate", params={"rid": out["id"]}, follow_redirects=False)
    assert resp.headers["location"].endswith("/signup?src=dqm&sid=click-43")
    assert db[river.LEDGER].docs == []

    # a security terminate is never offered the Panel
    out = _store(client, route=True, vid="7001", rid="click-44", visitor="visitor-0002").json()
    resp = client.get("/surveyterminate", params={"rid": out["id"], "type": "security"}, follow_redirects=False)
    assert resp.headers["location"].startswith("https://pub.example/term")


def test_publisher_with_no_survey_at_entry_gets_panel_offer(env, monkeypatch):
    client, _, _, _ = env
    monkeypatch.setenv("SURVEY_ROUTING_ENABLED", "true")
    _add_publisher(env, panelSlug="dqm")
    out = _store(client, route=True, vid="7001", rid="click-45").json()
    assert not out["allocation_success"]
    assert out["redirect_url"].endswith("/signup?src=dqm&sid=click-45")


def test_non_publisher_vendor_is_unchanged(env, monkeypatch):
    client, url_col, projects, db = env
    monkeypatch.setenv("SURVEY_ROUTING_ENABLED", "true")
    projects.docs.append(_project("101", routing=True, priority=1))
    out = _store(client, route=True).json()  # vid 5068, a DIY Platform vendor
    client.get("/surveycomplete", params={"rid": out["id"]}, follow_redirects=False)
    assert db[river.LEDGER].docs == []


def test_paused_publisher_is_turned_away_at_takesurvey(env):
    client, _, _, _ = env
    _add_publisher(env, paused=True)
    resp = client.get("/takesurvey", params={"api": "false", "route": "1", "vid": "7001", "rid": "c-1"},
                      follow_redirects=False)
    assert "error=source_paused" in resp.headers["location"]
