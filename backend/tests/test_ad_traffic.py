"""
Ad Traffic module phase 1 (2026-12-05): the sources registry (services/ad_sources.py)
behind ad attribution, the single Ad Traffic vendor and per-source entry links.
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import routers.ad_traffic as ad_traffic
from services import ad_sources
from services.ad_tracking import derive_traffic_source, extract_ad_tracking, get_platform_config, is_ad_platform
from session_state import verify_session
from tests.test_respondent_quality import FakeDatabase


@pytest.fixture(autouse=True)
def clean_registry(monkeypatch):
    for var in ("META_PIXEL_ID", "META_PIXEL_ENABLED", "QUORA_PIXEL_ID", "REDDIT_PIXEL_ID", "REDDIT_PIXEL_ENABLED"):
        monkeypatch.delenv(var, raising=False)
    ad_sources.set_overrides_for_tests({})
    yield
    ad_sources.set_overrides_for_tests({})


# --- defaults reproduce the pre-registry behaviour ------------------------------

def test_default_attribution_unchanged():
    assert derive_traffic_source({"utm_source": "reditt"}) == "reddit"
    assert derive_traffic_source({"utm_source": "Facebook"}) == "meta"
    assert derive_traffic_source({"fbclid": "x"}) == "meta"
    assert derive_traffic_source({"qclid": "x"}) == "quora"
    assert derive_traffic_source({"rdt_cid": "x"}) == "reddit"
    assert derive_traffic_source({"utm_source": "newsletter"}) == "newsletter"
    assert derive_traffic_source({}) == "direct"
    assert derive_traffic_source({"utm_source": "chatgpt"}) == "chatgpt"  # new source
    assert is_ad_platform("quora") and is_ad_platform("chatgpt") and not is_ad_platform("newsletter")


def test_default_pixels_unchanged(monkeypatch):
    assert get_platform_config("reddit") == {"platform": "reddit", "pixel_id": "a2_k24tyf2yclpn"}
    assert get_platform_config("meta") is None  # no META_PIXEL_ID
    monkeypatch.setenv("META_PIXEL_ID", "1234567890")
    assert get_platform_config("meta")["pixel_id"] == "1234567890"
    monkeypatch.setenv("META_PIXEL_ENABLED", "false")
    assert get_platform_config("meta") is None
    assert get_platform_config("chatgpt") is None  # no browser pixel yet
    assert get_platform_config("google_ads") is None  # off by default


def test_meta_click_tracking_still_captured():
    out = extract_ad_tracking({"utm_source": "fb", "fbclid": "abc", "utm_campaign": "123", "ad_name": "{{ad.name}}"}, {}, {})
    assert out["traffic_source"] == "meta"
    assert out["adTracking"]["fbclid"] == "abc" and out["adTracking"]["utm_campaign"] == "123"
    assert "ad_name" not in out["adTracking"]  # unfilled macro skipped
    assert out["adTracking"]["fbc"].endswith(".abc")


# --- admin overrides and new sources ----------------------------------------------

def test_override_beats_env_and_default(monkeypatch):
    monkeypatch.setenv("REDDIT_PIXEL_ID", "t2_envpixel1")
    assert get_platform_config("reddit")["pixel_id"] == "t2_envpixel1"
    ad_sources.set_overrides_for_tests({"reddit": {"key": "reddit", "pixelId": "a2_adminpixel"}})
    assert get_platform_config("reddit")["pixel_id"] == "a2_adminpixel"
    ad_sources.set_overrides_for_tests({"reddit": {"key": "reddit", "enabled": False}})
    assert get_platform_config("reddit") is None


def test_new_source_without_code():
    ad_sources.set_overrides_for_tests({"taboola": {"key": "taboola", "name": "Taboola", "enabled": True,
                                                    "pixelType": "none", "clickIdParams": ["tblci"],
                                                    "utmAliases": ["taboola"]}})
    assert derive_traffic_source({"tblci": "z"}) == "taboola"
    assert derive_traffic_source({"utm_source": "TABOOLA"}) == "taboola"
    assert is_ad_platform("taboola") and get_platform_config("taboola") is None
    assert extract_ad_tracking({"tblci": "z"}, {}, {})["adTracking"]["tblci"] == "z"


def test_clean_source_validation():
    ok, err = ad_sources.clean_source({"utmAliases": "Quora, quora_ads", "clickIdParams": ["QCLID"]}, "quora")
    assert err == "" and ok["utmAliases"] == ["quora", "quora_ads"] and ok["clickIdParams"] == ["qclid"]
    assert ad_sources.clean_source({"pixelType": "meta", "pixelId": "abc"}, "meta")[1]
    assert ad_sources.clean_source({"pixelType": "snap"}, "x1")[1]
    assert "vid" in ad_sources.clean_source({"linkParams": "vid=1&a=b"}, "meta")[1]
    assert ad_sources.clean_source({"linkParams": "a=b c"}, "meta")[1]
    assert ad_sources.clean_source({}, "Bad Key")[1]
    assert ad_sources.conflicts("chatgpt", {"clickIdParams": ["fbclid"]}).startswith("click-id parameter fbclid")
    assert ad_sources.conflicts("chatgpt", {"utmAliases": ["reditt"]}).startswith("utm_source reditt")


# --- admin API --------------------------------------------------------------------

@pytest.fixture
def api(monkeypatch):
    db = FakeDatabase()
    monkeypatch.setattr(ad_traffic, "get_async_collection", lambda _db, _col: db["projects"])
    monkeypatch.setattr(ad_traffic, "get_async_vendors_collection", lambda: db["vendors"])
    monkeypatch.setenv("FRONTEND_URL", "https://torpedo.example")
    app = FastAPI()
    app.include_router(ad_traffic.router)
    app.dependency_overrides[verify_session] = lambda: "test-user"
    return TestClient(app), db


def test_vendor_is_created_once(api):
    client, db = api
    first = client.post("/api/ad-traffic/vendor").json()
    assert first["created"] is True
    again = client.post("/api/ad-traffic/vendor").json()
    assert again == {"vid": first["vid"], "created": False}
    vendor = db["vendors"].docs[0]
    assert (vendor["vendorName"], vendor["vendorType"], vendor["adPlatform"]) == ("Ad Traffic", "Paid Ads", "multi")
    assert vendor["completeRD"] == ["https://torpedo.example/adpixel?rid="]
    assert len(db["vendors"].docs) == 1


def test_overview_entry_links(api):
    client, _ = api
    assert all(s["entryLink"] == "" for s in client.get("/api/ad-traffic").json()["sources"])  # no vendor yet
    vid = client.post("/api/ad-traffic/vendor").json()["vid"]
    sources = {s["key"]: s for s in client.get("/api/ad-traffic").json()["sources"]}
    assert set(sources) >= {"meta", "quora", "reddit", "chatgpt"}
    meta = sources["meta"]["entryLink"]
    assert meta.startswith(f"https://torpedo.example/takesurvey?api=false&route=1&vid={vid}&utm_source=meta&")
    assert "utm_campaign={{campaign.id}}" in meta
    assert sources["reddit"]["pixelActive"] and sources["reddit"]["pixelFrom"] == "default"
    assert sources["quora"]["entryLink"].endswith("&utm_source=quora")


def test_edit_and_add_sources(api):
    client, db = api
    resp = client.put("/api/ad-traffic/sources/quora", json={"linkParams": "utm_campaign={{campaign}}"})
    assert resp.status_code == 200 and resp.json()["linkParams"] == "utm_campaign={{campaign}}"
    assert db["ad_sources"].docs[0]["key"] == "quora"
    assert client.put("/api/ad-traffic/sources/nope", json={}).status_code == 404
    clash = client.put("/api/ad-traffic/sources/chatgpt", json={"utmAliases": ["fb"]})
    assert clash.status_code == 400 and "meta" in clash.json()["detail"]

    added = client.post("/api/ad-traffic/sources", json={"key": "taboola", "name": "Taboola", "clickIdParams": ["tblci"]})
    assert added.status_code == 200 and added.json()["custom"] is True
    assert derive_traffic_source({"tblci": "1"}) == "taboola"
    assert client.post("/api/ad-traffic/sources", json={"key": "taboola", "name": "Again"}).status_code == 400


# --- stage 2: base profile and fraud gate ---------------------------------------------

from services import respondent_quality as sfw_quality


def test_tz_mismatch():
    assert not sfw_quality.tz_mismatch("Asia/Kolkata", "IN")
    assert not sfw_quality.tz_mismatch("Asia/Calcutta", "in")
    assert sfw_quality.tz_mismatch("America/New_York", "IN")
    assert sfw_quality.tz_mismatch("Etc/UTC", "IN")
    assert not sfw_quality.tz_mismatch("America/Chicago", "US")
    assert not sfw_quality.tz_mismatch("Europe/London", "GB")
    assert not sfw_quality.tz_mismatch("", "IN")               # unknown zone: no flag
    assert not sfw_quality.tz_mismatch("Asia/Tokyo", "JP")     # country not listed: no flag


def test_time_zone_stored_with_signals():
    out = sfw_quality.entry_quality_fields({"botSignals": {"webdriver": False, "languages": 2},
                                            "fingerprintComponents": {"timeZone": "Asia/Kolkata"}})
    assert out["sfwSignals"]["timeZone"] == "Asia/Kolkata"


def test_ad_gate_blocks_more_than_vendor_traffic(monkeypatch):
    monkeypatch.setenv("SFW_SCORE_ENABLED", "true")
    monkeypatch.setenv("SFW_SCORE_ENFORCE", "false")
    monkeypatch.delenv("AD_ENFORCE_FLAGS", raising=False)
    monkeypatch.delenv("AD_FRAUD_GATE", raising=False)
    q = {"sfwFlags": ["tz_mismatch"]}
    assert sfw_quality.should_block(q, "1234", paid_ads=True)
    assert not sfw_quality.should_block(q, "1234")              # vendor traffic: flag only
    assert not sfw_quality.should_block({"sfwFlags": ["bot_no_languages"]}, "1234", paid_ads=True)
    monkeypatch.setenv("AD_FRAUD_GATE", "false")
    assert not sfw_quality.should_block(q, "1234", paid_ads=True)
    monkeypatch.setenv("SFW_SCORE_ENFORCE", "true")
    assert sfw_quality.should_block({"sfwFlags": ["tor"]}, "1234", paid_ads=True)  # normal flags still apply


def test_overview_reports_fraud_gate(api, monkeypatch):
    client, _ = api
    monkeypatch.setenv("SFW_SCORE_ENABLED", "true")
    monkeypatch.delenv("IPQS_API_KEY", raising=False)
    gate = client.get("/api/ad-traffic").json()["fraudGate"]
    assert gate["scoring"] and not gate["ipIntel"] and "vpn_proxy" in gate["flags"]


# --- stage 3: conversion routing and the Panel-signup dead end ---------------------------

from tests.test_ad_thank_you_pixel import _add_record, env  # noqa: F401  (fixture)


def test_panel_signup_url(monkeypatch):
    monkeypatch.delenv("PANEL_SIGNUP_URL", raising=False)
    url = ad_sources.panel_signup_url({"traffic_source": "reddit", "adTracking": {"utm_campaign": "c1", "rdt_cid": "x"}})
    assert url == "https://surveyfieldwork.com/join?utm_source=reddit&utm_medium=ad_traffic&utm_content=no_survey&utm_campaign=c1"
    assert "rdt_cid" not in url and "fbclid" not in url and "src=" not in url  # never a supplier claim
    assert "utm_campaign" not in ad_sources.panel_signup_url({"traffic_source": "meta", "adTracking": {"utm_campaign": "{{campaign.id}}"}})


def test_screened_out_ad_visitor_goes_to_panel_signup(env):
    client, url_params, _ = env
    rid = _add_record(url_params, traffic_source="quora", paidAds=True)
    resp = client.get("/surveyterminate", params={"rid": rid}, follow_redirects=False)
    assert resp.headers["location"].startswith("https://surveyfieldwork.com/join?utm_source=quora")
    assert url_params.docs[0]["deadEnd"] == "panel_signup"
    resp = client.get("/surveyquotafull", params={"rid": _add_record(url_params, traffic_source="meta", paidAds=True)},
                      follow_redirects=False)
    assert "utm_source=meta" in resp.headers["location"]


def test_no_signup_offer_for_blocked_security_or_vendor_traffic(env):
    client, url_params, _ = env
    blocked = _add_record(url_params, traffic_source="meta", paidAds=True, sfwBand="block")
    assert "surveyfieldwork.com/join" not in client.get("/surveyterminate", params={"rid": blocked},
                                                         follow_redirects=False).headers["location"]
    sec = _add_record(url_params, traffic_source="meta", paidAds=True)
    assert "surveyfieldwork.com/join" not in client.get("/surveyterminate", params={"rid": sec, "type": "security"},
                                                         follow_redirects=False).headers["location"]
    vendor = _add_record(url_params, vendorId="5068")
    assert "surveyfieldwork.com/join" not in client.get("/surveyterminate", params={"rid": vendor},
                                                         follow_redirects=False).headers["location"]


# --- stage 5: manual spend and cost per complete --------------------------------------

from datetime import date, datetime

from services import ad_report


def test_day_range_and_ist_bounds():
    today = date(2026, 12, 5)
    assert ad_report.day_range(None, None, today)[:2] == (date(2026, 11, 29), today)
    assert ad_report.day_range("2026-12-05", "2026-12-01", today)[2]
    assert ad_report.day_range("2026-01-01", "2026-12-01", today)[2]  # > 92 days
    lo, hi = ad_report.utc_bounds(date(2026, 12, 5), date(2026, 12, 5))
    assert (lo, hi) == (datetime(2026, 12, 4, 18, 30), datetime(2026, 12, 5, 18, 30))


def test_summarise_funnel_and_costs():
    recs = [
        {"traffic_source": "meta", "adTracking": {"utm_campaign": "c1"}, "status": "COMPLETE", "assignedSurveyId": "1"},
        {"traffic_source": "meta", "adTracking": {"utm_campaign": "c1"}, "status": "TERMINATED", "assignedSurveyId": "1"},
        {"traffic_source": "meta", "adTracking": {"utm_campaign": "c1"}, "status": "COMPLETE", "assignedSurveyId": "2",
         "routingAttempt": 2},                                    # reroute: a complete, not a new visit
        {"traffic_source": "meta", "adTracking": {"utm_campaign": "c2"}, "status": "SFW_BLOCKED", "assignedSurveyId": "3"},
        {"traffic_source": "quora", "adTracking": {}, "status": "NOT_ROUTED", "deadEnd": "panel_signup"},
    ]
    spend = [{"source": "meta", "campaign": "c1", "amount": 300}, {"source": "meta", "campaign": "", "amount": 100}]
    by_source = {r["source"]: r for r in ad_report.summarise(recs, spend, by_campaign=False)}
    meta = by_source["meta"]
    assert (meta["visits"], meta["blocked"], meta["inSurvey"], meta["completes"], meta["terminates"]) == (3, 1, 2, 2, 1)
    assert (meta["spend"], meta["costPerComplete"], meta["costPerVisit"]) == (400, 200, 133.33)
    assert by_source["quora"]["panelSignup"] == 1 and by_source["quora"]["costPerComplete"] is None
    by_campaign = {(r["source"], r["campaign"]): r for r in ad_report.summarise(recs, spend, by_campaign=True)}
    assert by_campaign[("meta", "c1")]["costPerComplete"] == 150
    assert by_campaign[("meta", "")]["spend"] == 100 and by_campaign[("meta", "")]["visits"] == 0
    t = ad_report.totals(list(by_source.values()))
    assert (t["visits"], t["completes"], t["spend"], t["costPerComplete"]) == (4, 2, 400, 200)


def test_spend_api_and_report(api, monkeypatch):
    client, db = api
    monkeypatch.setattr(ad_traffic, "get_async_url_parameters_collection", lambda: db["url_parameters"])
    assert client.put("/api/ad-traffic/spend", json={"date": "2026-12-05", "source": "nope", "amount": 5}).status_code == 400
    assert client.put("/api/ad-traffic/spend", json={"date": "05-12-2026", "source": "meta", "amount": 5}).status_code == 400
    e = client.put("/api/ad-traffic/spend", json={"date": "2026-12-05", "source": "meta", "campaign": "c1", "amount": 250}).json()
    again = client.put("/api/ad-traffic/spend", json={"date": "2026-12-05", "source": "meta", "campaign": "c1", "amount": 300}).json()
    assert again["id"] == e["id"] and again["amount"] == 300           # same day+source+campaign replaces
    listed = client.get("/api/ad-traffic/spend", params={"from": "2026-12-01", "to": "2026-12-05"}).json()
    assert listed["currency"] == "INR" and len(listed["entries"]) == 1
    db["url_parameters"].docs += [
        {"paidAds": True, "traffic_source": "meta", "status": "COMPLETE", "assignedSurveyId": "1",
         "createdAt": datetime(2026, 12, 5, 10, 0)},
        {"paidAds": True, "traffic_source": "meta", "status": "COMPLETE", "assignedSurveyId": "1",
         "createdAt": datetime(2026, 12, 5, 19, 0)},                 # 6 Dec in India: outside the range
        {"traffic_source": "meta", "status": "COMPLETE", "createdAt": datetime(2026, 12, 5, 10, 0)},  # not paid ads
    ]
    rep = client.get("/api/ad-traffic/report", params={"from": "2026-12-05", "to": "2026-12-05"}).json()
    assert rep["totals"]["completes"] == 1 and rep["totals"]["costPerComplete"] == 300
    assert client.put("/api/ad-traffic/currency", json={"currency": "GBP"}).json() == {"currency": "GBP"}
    assert client.delete(f"/api/ad-traffic/spend/{e['id']}").json() == {"ok": True}
    assert client.get("/api/ad-traffic/spend", params={"from": "2026-12-05", "to": "2026-12-05"}).json()["entries"] == []


# --- stage 6: ChatGPT ads (OpenAI Measurement Pixel) --------------------------------------

def test_chatgpt_click_id_and_pixel(monkeypatch):
    monkeypatch.delenv("OPENAI_PIXEL_ID", raising=False)
    monkeypatch.delenv("OPENAI_PIXEL_ENABLED", raising=False)
    assert derive_traffic_source({"oppref": "abc123"}) == "chatgpt"
    assert extract_ad_tracking({"oppref": "abc123", "utm_source": "chatgpt"}, {}, {})["adTracking"]["oppref"] == "abc123"
    assert get_platform_config("chatgpt") is None                     # no pixel id yet: nothing fires
    monkeypatch.setenv("OPENAI_PIXEL_ID", "px_live_7Hk2")
    assert get_platform_config("chatgpt") == {"platform": "openai", "pixel_id": "px_live_7Hk2", "source": "chatgpt"}
    monkeypatch.setenv("OPENAI_PIXEL_ENABLED", "false")
    assert get_platform_config("chatgpt") is None
    assert ad_sources.clean_source({"pixelType": "openai", "pixelId": "bad id!"}, "chatgpt")[1]
    assert ad_sources.clean_source({"pixelType": "openai", "pixelId": "px_live_7Hk2"}, "chatgpt")[1] == ""


def test_panel_signup_url_after_complete(monkeypatch):
    monkeypatch.delenv("PANEL_SIGNUP_URL", raising=False)
    url = ad_sources.panel_signup_url({"traffic_source": "quora"}, content="survey_complete")
    assert "utm_content=survey_complete" in url and "utm_source=quora" in url
