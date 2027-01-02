"""
Survey qualification & routing engine (services/survey_routing.py) and its wiring:
landing config, /api/store (pid links, router links, country, Paid Ads PII) and
re-routing after client terminate / quota-full / security terminate.
"""
from datetime import date, datetime, timedelta

import pytest
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient

import routers.traffic as traffic
from services import survey_routing as r
from session_state import verify_session
from tests.test_respondent_quality import FakeDatabase


def _project(survey_no, country="US", qualification=None, routing=False, priority=None, **extra):
    return {"_id": ObjectId(), "surveyNo": survey_no, "projectStatus": "live", "countryCode": country,
            "liveLink": f"https://client.example/{survey_no}?rid=", "qualification": qualification or {},
            "routingEnabled": routing, "routingPriority": priority, **extra}


UNIFORM = {"enabled": True, "ageMin": 18, "ageMax": 64, "employment": ["employed_full_time", "employed_part_time"],
           "custom": [{"id": "q_uniform01", "text": "Do you wear a uniform at work?",
                       "options": ["Yes", "No"], "qualifying": ["Yes"]}]}
PROFILE_40 = {"birthday_year": date.today().year - 40, "birthday_month": 1, "birthday_day": 1, "gender": "f"}


# --- qualification -------------------------------------------------------------

def test_evaluate():
    p = _project("1", qualification=UNIFORM)
    ok_answers = {"employment": "employed_full_time", "q_uniform01": "Yes"}
    assert r.evaluate(p, ok_answers, PROFILE_40) == (True, [])
    old = {**PROFILE_40, "birthday_year": date.today().year - 70}
    assert r.evaluate(p, ok_answers, old) == (False, ["age"])
    assert r.evaluate(p, {"employment": "retired", "q_uniform01": "No"}, PROFILE_40) == (False, ["employment", "q_uniform01"])
    assert r.evaluate(p, {}, PROFILE_40)[1] == ["employment_missing", "q_uniform01_missing"]
    assert r.evaluate(_project("2"), {}, {}) == (True, [])  # no criteria = qualifies
    assert r.evaluate(_project("3", qualification={"enabled": True, "genders": ["m"]}), {}, PROFILE_40) == (False, ["gender"])


def test_bad_criteria_are_ignored_not_trusted():
    q = r.project_qualification({"qualification": {"enabled": True, "employment": ["ceo", "retired"],
                                                   "custom": [{"id": "bad id", "text": "x", "options": ["a"], "qualifying": ["a"]}]}})
    assert q["employment"] == ["retired"] and q["custom"] == []


def test_questions_for_dedupes_across_projects():
    qs = r.questions_for([_project("1", qualification=UNIFORM), _project("2", qualification=UNIFORM),
                          _project("3", qualification={"enabled": False, "occupation": ["retail"]})])
    assert [q["id"] for q in qs] == ["employment", "q_uniform01"]


def test_clean_pii_separates_verification_and_panel_consent():
    base = {"firstName": "Asha", "lastName": "Rao", "email": "Asha@Example.com", "phone": "+91 98765 43210"}
    assert r.clean_pii(base)[1]  # verification consent is required
    pii, err = r.clean_pii({**base, "verifyConsent": True})
    assert err == "" and pii["contactEmail"] == "asha@example.com"
    assert "email" not in pii and pii["panelConsent"]["given"] is False  # no panel invite without opt-in
    joined, _ = r.clean_pii({**base, "verifyConsent": True, "panelConsent": True})
    assert joined["email"] == "asha@example.com" and joined["panelConsent"]["given"] is True
    assert joined["verifyConsent"]["text"] == r.VERIFY_CONSENT_TEXT and joined["panelConsent"]["policyUrl"].startswith("https://")


# --- wiring ----------------------------------------------------------------------

@pytest.fixture
def env(monkeypatch):
    for var in ("SURVEY_ROUTING_ENABLED", "COUNTRY_ROUTING_ENABLED", "ROUTING_MAX_ATTEMPTS",
                "SFW_SCORE_ENABLED", "META_PIXEL_ID"):
        monkeypatch.delenv(var, raising=False)
    r._FULL_CACHE.clear()
    db = FakeDatabase()
    url_col, projects, vendors = db["url_parameters"], db["projects"], db["vendors"]
    vendors.docs.append({"vid": "5068", "vendorName": "Research Desk", "vendorType": "DIY Platform",
                         "vendorVariable": "id", "terminateRD": ["https://vendor.example/term?x=1"],
                         "completeRD": ["https://vendor.example/done?x=1"]})
    vendors.docs.append({"vid": "5725", "vendorName": "Facebook Ads", "vendorType": "Paid Ads", "adPlatform": "meta",
                         "vendorVariable": "rid", "completeRD": ["https://torpedo.example/adpixel?rid="]})

    async def resolve_live(pid):
        return next((p for p in projects.docs if p["surveyNo"] == str(pid) and p.get("projectStatus") == "live"), None)

    async def resolve_closed(pid):
        return next((p for p in projects.docs if p["surveyNo"] == str(pid)
                     and p.get("projectStatus") in ("close", "closed")), None)

    async def client_var(_doc):
        return ""

    monkeypatch.setattr(traffic, "get_async_url_parameters_collection", lambda: url_col)
    monkeypatch.setattr(traffic, "get_async_vendors_collection", lambda: vendors)
    monkeypatch.setattr(traffic, "get_async_collection", lambda _db, _col: projects)
    monkeypatch.setattr(traffic, "url_parameters_collection", object())
    monkeypatch.setattr(traffic, "traffic_service", None)
    monkeypatch.setattr(traffic, "_resolve_live_project_async", resolve_live)
    monkeypatch.setattr(traffic, "_resolve_closed_project_async", resolve_closed)
    monkeypatch.setattr(traffic, "_resolve_project_client_variable_async", client_var)
    # The landing-page security check (2026-10-13) is tested in test_bot_check.py;
    # these tests post without one, so it passes here. Panel lookups stay offline.
    monkeypatch.setattr(traffic.bot_check, "decide", lambda check: ("pass", "ok", 0))
    async def _no_panel(_pid):
        return None
    monkeypatch.setattr(traffic.panel_profile, "fetch", _no_panel)

    app = FastAPI()
    app.include_router(traffic.router)
    app.dependency_overrides[verify_session] = lambda: "test-user"
    return TestClient(app), url_col, projects, db


def _store(client, pid="80419", vid="5068", rid="v-1", country="US", answers=None, pii=None, route=False, visitor="visitor-0001", ip="1.2.3.4", **params):
    p = {"api": "false", "vid": vid, "cc": "US", "rid": rid, **params}
    if route:
        p["route"] = "1"
    else:
        p["pid"] = pid
    body = {"params": p, "clientIp": ip, "sfwVisitorId": visitor, "qualification": answers or {},
            "birthday_day": 1, "birthday_month": 1, "birthday_year": date.today().year - 40, "gender": "f"}
    if pii:
        body["pii"] = pii
    return client.post("/api/store", json=body, headers={"CF-IPCountry": country})


def test_pid_link_without_criteria_is_unchanged(env):
    client, url_col, projects, _ = env
    projects.docs.append(_project("80419"))
    out = _store(client).json()
    assert out["allocation_success"] and out["survey_id"] == "80419"
    rec = url_col.docs[0]
    assert rec["assignedSurveyId"] == "80419" and "prescreen" not in rec
    assert rec["routingSessionId"]  # so a terminate can move on to the next study
    assert rec["entryType"] == "pid_link"  # panel / vendor link to one project, tracked by pid


def test_pid_link_prescreen_pass(env):
    client, url_col, projects, _ = env
    projects.docs.append(_project("80419", qualification=UNIFORM))
    out = _store(client, answers={"employment": "employed_full_time", "q_uniform01": "Yes"}).json()
    assert out["allocation_success"]
    assert url_col.docs[0]["prescreen"]["passed"] is True


def test_pid_link_prescreen_fail_without_routing_terminates(env):
    client, url_col, projects, _ = env
    projects.docs.append(_project("80419", qualification=UNIFORM))
    out = _store(client, answers={"employment": "retired", "q_uniform01": "No"}).json()
    assert out["allocation_success"] is False
    assert out["redirect_url"].startswith("https://vendor.example/term")  # vendor terminate
    rec = url_col.docs[0]
    assert rec["status"] == "NOT_ROUTED" and rec["prescreen"]["reasons"] == ["employment", "q_uniform01"]


def test_pid_link_prescreen_fail_routes_to_next_eligible(env, monkeypatch):
    client, url_col, projects, db = env
    monkeypatch.setenv("SURVEY_ROUTING_ENABLED", "true")
    projects.docs += [_project("80419", qualification=UNIFORM),
                      _project("70001", routing=True, priority=2),
                      _project("70002", routing=True, priority=1, qualification={"enabled": True, "ageMax": 30}),
                      _project("70003", routing=True, priority=3)]
    out = _store(client, answers={"employment": "retired", "q_uniform01": "No"}).json()
    # 70002 has priority 1 but she's 40 -> 70001 (priority 2)
    assert out["allocation_success"] and out["survey_id"] == "70001"
    rec = url_col.docs[0]
    assert (rec["assignedSurveyId"], rec["params"]["pid"], rec["routedFrom"], rec["entryPid"]) == ("70001", "70001", "80419", "80419")
    assert rec["entryType"] == "rerouted_prescreen"
    session = db["routing_sessions"].docs[0]
    assert session["tried"] == ["70001"] and session["attempts"][0]["reason"] == "prescreen_fail"


def test_country_mismatch_routes_to_respondents_country(env, monkeypatch):
    client, url_col, projects, _ = env
    monkeypatch.setenv("SURVEY_ROUTING_ENABLED", "true")
    monkeypatch.setenv("COUNTRY_ROUTING_ENABLED", "true")
    projects.docs += [_project("80419", country="US"), _project("90001", country="IN", routing=True),
                      _project("90002", country="US", routing=True)]
    out = _store(client, country="IN").json()
    assert out["survey_id"] == "90001"
    assert url_col.docs[0]["prescreen"]["reasons"] == ["country"]


def test_country_mismatch_without_routing_terminates(env, monkeypatch):
    client, _, projects, _ = env
    monkeypatch.setenv("COUNTRY_ROUTING_ENABLED", "true")
    projects.docs.append(_project("80419", country="US"))
    assert _store(client, country="GB").json()["allocation_success"] is False


# --- closed project: divert to a live project in the same country (2026-12-03) ---

def test_closed_project_diverts_to_live_project_same_country(env):
    client, url_col, projects, _ = env
    projects.docs += [_project("80419", country="US", projectStatus="close"),
                      _project("90001", country="IN"),                       # other country: never
                      _project("90002", country="US", qualification={"enabled": True, "ageMax": 30}),  # she's 40
                      _project("90003", country="US", projectStatus="pause"),
                      _project("90004", country="US")]                       # routing switch not needed
    out = _store(client, country="US").json()
    assert out["allocation_success"] and out["survey_id"] == "90004"
    rec = url_col.docs[0]
    assert (rec["entryType"], rec["routedFrom"], rec["entryPid"], rec["params"]["pid"]) == (
        "rerouted_closed", "80419", "80419", "90004")


def test_closed_project_diverts_by_the_respondents_own_country(env):
    """Owner, 2026-12-17: country is the first filter, and it is the person's country."""
    client, _, projects, _ = env
    projects.docs += [_project("80419", country="US", projectStatus="closed"),
                      _project("90002", country="US", priority=1), _project("90001", country="IN", priority=2)]
    assert _store(client, country="IN").json()["survey_id"] == "90001"


def test_closed_project_without_a_match_terminates(env):
    client, url_col, projects, _ = env
    projects.docs += [_project("80419", country="US", projectStatus="close"),
                      _project("90001", country="US", qualification={"enabled": True, "genders": ["m"]})]  # she is f
    out = _store(client).json()
    assert out["allocation_success"] is False and out["redirect_url"].startswith("https://vendor.example/term")
    assert (url_col.docs[0]["status"], url_col.docs[0]["notRoutedReason"]) == ("NOT_ROUTED", "project_closed")


@pytest.mark.parametrize("entry", [{"projectStatus": "pause"}, {"liveLink": ""}, None])
def test_paused_linkless_or_missing_project_is_diverted(env, entry):
    """Owner, 2026-12-17 (replaces 'paused is not diverted', 2026-12-03)."""
    client, _, projects, _ = env
    projects.docs += [_project("90001", country="IN"), _project("90004", country="US")]
    if entry is not None:
        projects.docs.append(_project("80419", country="US", **entry))
    out = _store(client).json()
    assert out["allocation_success"] and out["survey_id"] == "90004"


def test_router_link_priority_full_and_already_entered(env, monkeypatch):
    client, url_col, projects, _ = env
    monkeypatch.setenv("SURVEY_ROUTING_ENABLED", "true")
    projects.docs += [_project("1", routing=True, priority=1, totalCompletesRequired="1"),
                      _project("2", routing=True, priority=2),
                      _project("3", routing=True, priority=3)]
    url_col.docs.append({"_id": ObjectId(), "params": {"pid": "1", "api": "false"}, "status": "COMPLETE"})  # 1 is full
    url_col.docs.append({"_id": ObjectId(), "assignedSurveyId": "2", "sfwVisitorId": "visitor-0001", "status": "TERMINATED"})
    out = _store(client, route=True).json()
    assert out["survey_id"] == "3"
    rec = url_col.docs[-1]
    assert (rec["entryType"], rec["routedFrom"], rec["vendorId"], rec["respondentId"]) == ("router_link", "router", "5068", "v-1")


def test_routing_on_unless_switched_off_and_only_live(env, monkeypatch):
    """No routingEnabled field = on (2026-11-28); false = never; only Live studies get traffic."""
    client, _, projects, _ = env
    monkeypatch.setenv("SURVEY_ROUTING_ENABLED", "true")
    unset = _project("2", priority=2)
    unset.pop("routingEnabled")
    projects.docs += [_project("1", routing=False, priority=1), unset,
                      _project("3", routing=True, priority=3, projectStatus="close")]
    assert _store(client, route=True).json()["survey_id"] == "2"
    projects.docs.remove(unset)
    assert _store(client, route=True, rid="v-2", visitor="visitor-0002").json()["allocation_success"] is False


def test_router_link_off_without_switch(env):
    client, _, projects, _ = env
    projects.docs.append(_project("1", routing=True))
    assert _store(client, route=True).json()["allocation_success"] is False


def test_paid_ads_requires_pii_and_consent(env):
    client, url_col, projects, _ = env
    projects.docs.append(_project("65806", country="US"))
    resp = _store(client, pid="65806", vid="5725", rid="", utm_source="meta")
    assert resp.status_code == 400 and "name" in resp.json()["detail"]
    no_consent = {"firstName": "Asha", "lastName": "Rao", "email": "asha@example.com", "phone": "+15551234567"}
    assert _store(client, pid="65806", vid="5725", rid="ad-1", pii=no_consent).status_code == 400
    ok = _store(client, pid="65806", vid="5725", rid="ad-1", pii={**no_consent, "verifyConsent": True})
    assert ok.json()["allocation_success"]
    rec = url_col.docs[-1]
    assert (rec["contactEmail"], rec["firstName"], rec["phone"], rec["paidAds"]) == ("asha@example.com", "Asha", "+15551234567", True)
    assert not rec.get("email") and rec["panelConsent"]["given"] is False  # not mailed as a panel lead
    _store(client, pid="65806", vid="5725", rid="ad-2", visitor="visitor-0002",
           pii={**no_consent, "verifyConsent": True, "panelConsent": True})
    assert url_col.docs[-1]["email"] == "asha@example.com"  # opted in -> panel-lead promotion


def test_non_paid_traffic_never_asked_for_pii(env):
    client, url_col, projects, _ = env
    projects.docs.append(_project("80419"))
    assert _store(client).json()["allocation_success"]
    assert "firstName" not in url_col.docs[0]


# --- re-routing after the client's redirect ---------------------------------------

def _routed_start(env, monkeypatch, n_projects=4):
    client, url_col, projects, db = env
    monkeypatch.setenv("SURVEY_ROUTING_ENABLED", "true")
    projects.docs += [_project(str(100 + i), routing=True, priority=i) for i in range(1, n_projects + 1)]
    out = _store(client, route=True).json()
    return client, url_col, db, out["id"]


def test_terminate_routes_through_every_study_then_stops(env, monkeypatch):
    client, url_col, db, rid1 = _routed_start(env, monkeypatch, n_projects=3)
    resp = client.get("/surveyterminate", params={"rid": rid1}, follow_redirects=False)
    assert resp.headers["location"].startswith("https://client.example/102?rid=")
    rid2 = resp.headers["location"].split("rid=")[1]
    attempt2 = next(d for d in url_col.docs if str(d["_id"]) == rid2)
    assert (attempt2["routingAttempt"], attempt2["routedFrom"], attempt2["respondentId"]) == (2, "101", "v-1")
    assert attempt2["entryType"] == "rerouted_after_terminated"

    resp = client.get("/surveyquotafull", params={"rid": rid2}, follow_redirects=False)
    assert resp.headers["location"].startswith("https://client.example/103?rid=")
    rid3 = resp.headers["location"].split("rid=")[1]

    resp = client.get("/surveyterminate", params={"rid": rid3}, follow_redirects=False)
    assert resp.headers["location"].startswith("https://vendor.example/term")  # no study left: final
    session = db["routing_sessions"].docs[0]
    assert [a["outcome"] for a in session["attempts"]] == ["TERMINATED", "OVERQUOTA", "TERMINATED"]
    assert session["final"]["outcome"] == "TERMINATED"


def test_complete_stops_routing(env, monkeypatch):
    client, _, db, rid1 = _routed_start(env, monkeypatch)
    resp = client.get("/surveycomplete", params={"rid": rid1}, follow_redirects=False)
    assert resp.headers["location"].startswith("https://vendor.example/done")
    assert db["routing_sessions"].docs[0]["final"]["outcome"] == "COMPLETE"


def test_security_terminate_is_final(env, monkeypatch):
    client, url_col, db, rid1 = _routed_start(env, monkeypatch)
    resp = client.get("/surveysecurity", params={"rid": rid1}, follow_redirects=False)
    assert resp.headers["location"].startswith("https://vendor.example/term")
    assert url_col.docs[0]["status"] == "SECURITY_TERMINATED"
    assert db["routing_sessions"].docs[0]["final"]["outcome"] == "SECURITY_TERMINATED"
    assert len([d for d in url_col.docs if d.get("routingAttempt")]) == 1  # no new attempt


def test_security_via_terminate_type_param(env, monkeypatch):
    """The URL clients get: /surveyterminate?rid=..&type=security (nginx already proxies it)."""
    client, url_col, db, rid1 = _routed_start(env, monkeypatch)
    resp = client.get("/surveyterminate", params={"rid": rid1, "type": "security"}, follow_redirects=False)
    assert resp.headers["location"].startswith("https://vendor.example/term")
    assert url_col.docs[0]["status"] == "SECURITY_TERMINATED"
    assert len([d for d in url_col.docs if d.get("routingAttempt")]) == 1


def test_no_more_eligible_surveys_ends_at_vendor(env, monkeypatch):
    client, _, _, rid1 = _routed_start(env, monkeypatch, n_projects=1)
    resp = client.get("/surveyterminate", params={"rid": rid1}, follow_redirects=False)
    assert resp.headers["location"].startswith("https://vendor.example/term")


# --- landing config --------------------------------------------------------------

def test_landing_config(env, monkeypatch):
    client, _, projects, _ = env
    projects.docs.append(_project("80419", qualification=UNIFORM))
    cfg = client.get("/api/routing/landing", params={"pid": "80419", "vid": "5068"}, headers={"CF-IPCountry": "US"}).json()
    assert cfg["country"] == "US" and [q["id"] for q in cfg["questions"]] == ["employment", "q_uniform01"]
    assert cfg["pii"] == {"required": False}
    paid = client.get("/api/routing/landing", params={"pid": "80419", "vid": "5725"}).json()
    assert paid["pii"]["required"] is True
    assert paid["pii"]["verifyText"] == r.VERIFY_CONSENT_TEXT and "Optional" in paid["pii"]["panelText"]


def _landing(client, country="IN", **params):
    return client.get("/api/routing/landing", params={"vid": "5068", **params}, headers={"CF-IPCountry": country}).json()


def test_everyone_is_asked_what_all_live_studies_in_the_country_need(env, monkeypatch):
    client, _, projects, _ = env
    monkeypatch.setenv("COUNTRY_ROUTING_ENABLED", "true")
    projects.docs += [
        _project("1", country="IN", routing=True, qualification={"enabled": True, "cities": "Pune"}),
        _project("2", country="IN", routing=True, qualification={"enabled": True, "genders": ["m"], "occupation": ["retail"]}),
        _project("3", country="US", routing=True, qualification={"enabled": True, "zipPrefixes": ["1"]}),
        _project("4", country="IN", routing=True, projectStatus="pause", qualification={"enabled": True, "childrenMin": 1}),
    ]
    for pid in ("1", "2"):                                   # same questions whichever link they open
        cfg = _landing(client, pid=pid)
        assert cfg["ask"] == ["dob", "city", "gender"]
        assert [q["id"] for q in cfg["questions"]] == ["occupation", "p_city"]   # no US, no paused study
    # ad traffic keeps its base profile
    assert _landing(client, pid="1", vid="5725")["ask"] == ["dob", "state", "city", "gender"]


def test_study_reached_after_a_terminate_has_its_answers(env):
    """Rid test123, 2026-12-21: gender was not asked on 72920, so 24842 (men) was skipped."""
    client, _, projects, _ = env
    projects.docs += [_project("72920", routing=True),
                      _project("24842", routing=True, qualification={"enabled": True, "genders": ["f"]})]
    assert "gender" in _landing(client, country="US", pid="72920")["ask"]
    rid = _store(client, pid="72920").json()["id"]
    loc = client.get("/surveyterminate", params={"rid": rid}, follow_redirects=False).headers["location"]
    assert loc.startswith("https://client.example/24842")


def test_visitor_from_another_country_is_asked_for_their_own_countrys_studies(env, monkeypatch):
    client, _, projects, _ = env
    monkeypatch.setenv("SURVEY_ROUTING_ENABLED", "true")
    monkeypatch.setenv("COUNTRY_ROUTING_ENABLED", "true")
    projects.docs += [_project("1", country="IN", qualification={"enabled": True, "cities": "Pune"}),
                      _project("2", country="US", routing=True, qualification={"enabled": True, "genders": ["f"]})]
    assert _landing(client, country="US", pid="1")["ask"] == ["dob", "gender"]


def test_preview_is_what_the_landing_page_asks(env):
    client, _, projects, _ = env
    qual = {"enabled": True, "ageRanges": [{"min": 18, "max": 40}], "cities": "Pune", "employment": ["student"], "nccs": ["A1"]}
    projects.docs += [_project("1", country="IN", routing=True, qualification=qual),
                      _project("2", country="IN", routing=True, qualification={"enabled": True, "genders": ["m"]})]
    cfg = _landing(client, pid="1")
    preview = client.post("/api/routing/question-preview",
                          json={"countryCode": "IN", "qualification": qual, "surveyNo": "1"}).json()
    assert preview["ask"] == cfg["ask"] == ["dob", "city", "gender"]
    assert preview["questions"] == cfg["questions"]
    assert preview["own"] == ["dob", "city", "employment", "p_city"]   # gender is for study 2


def test_the_panel_gender_question_is_the_gender_criterion():
    def genders(own, codes):
        q = r.project_qualification({"qualification": {"enabled": True, "genders": own,
                                                       "panelQuestions": [{"id": "CORE_03", "qualifying": codes}]}})
        assert q["panelQuestions"] == []
        return q["genders"]
    assert genders(["m"], [1]) == ["m"]
    assert genders([], ["2"]) == ["f"]
    assert genders(["m", "f"], [1]) == ["m"]
    assert genders(["m"], [2]) == ["m"]


def test_a_city_only_study_takes_people_who_were_not_asked_gender(env):
    client, _, projects, _ = env
    projects.docs.append(_project("80419", qualification={"enabled": True, "cities": "Pune"}))
    body = {"params": {"api": "false", "vid": "5068", "cc": "US", "rid": "x", "pid": "80419"}, "clientIp": "1.2.3.4",
            "sfwVisitorId": "visitor-0009", "qualification": {"p_city": "Pune"}, "zip_code": "", "gender": "",
            "birthday_day": 1, "birthday_month": 1, "birthday_year": 1990}
    assert client.post("/api/store", json=body, headers={"CF-IPCountry": "US"}).json()["allocation_success"] is True


# --- question bank ---------------------------------------------------------------

def test_question_bank_create_use_and_archive(env, monkeypatch):
    client, url_col, projects, db = env
    r.invalidate_bank()
    bad = client.post("/api/routing/questions", json={"text": "Uniform?", "options": ["Yes"]})
    assert bad.status_code == 400  # needs two options
    q = client.post("/api/routing/questions", json={"text": "Do you wear a uniform at work?", "options": ["Yes", "No", "Yes"]}).json()
    assert q["id"].startswith("q_") and q["options"] == ["Yes", "No"]
    assert db["qualification_questions"].docs[0]["createdBy"] == "test-user"

    # two projects reuse the same bank question with their own qualifying answers
    projects.docs.append(_project("80419", qualification={"enabled": True, "bank": [{"id": q["id"], "qualifying": ["Yes"]}]}))
    projects.docs.append(_project("80420", qualification={"enabled": True, "bank": [{"id": q["id"], "qualifying": ["No"]}]}))
    cfg = client.get("/api/routing/landing", params={"pid": "80419", "vid": "5068"}, headers={"CF-IPCountry": "US"}).json()
    assert [x["text"] for x in cfg["questions"]] == ["Do you wear a uniform at work?"]
    assert _store(client, answers={q["id"]: "Yes"}).json()["allocation_success"] is True
    assert _store(client, rid="v-2", visitor="visitor-0002", ip="1.2.3.5", answers={q["id"]: "No"}).json()["allocation_success"] is False
    assert _store(client, pid="80420", rid="v-3", visitor="visitor-0003", ip="1.2.3.6", answers={q["id"]: "No"}).json()["allocation_success"] is True

    lib = client.get("/api/routing/question-library").json()
    assert [b["id"] for b in lib["bank"]] == [q["id"]]
    client.put(f"/api/routing/questions/{q['id']}", json={"active": False})
    archived = client.get("/api/routing/question-library").json()["bank"][0]
    assert archived["active"] is False
    # archived questions keep working for projects that already use them
    assert _store(client, rid="v-4", visitor="visitor-0004", ip="1.2.3.7", answers={q["id"]: "Yes"}).json()["allocation_success"] is True


def test_unknown_bank_reference_is_ignored():
    p = _project("1", qualification={"enabled": True, "bank": [{"id": "q_missing123", "qualifying": ["Yes"]}]})
    assert r.evaluate(p, {}, PROFILE_40, bank={}) == (True, [])


# --- panel members skip the security check (2026-10-19) --------------------

def test_verified_panel_member_skips_the_security_check(env, monkeypatch):
    client, url_col, projects, _ = env
    projects.docs.append(_project("80419"))

    async def member(_pid):
        return {"birthday_day": 1, "birthday_month": 1, "birthday_year": 1985, "gender": "f", "zip_code": ""}
    monkeypatch.setattr(traffic.panel_profile, "fetch", member)
    monkeypatch.setattr(traffic.bot_check, "decide", lambda check: ("term", "missing", 0))  # would end a visitor
    out = _store(client, panel="PM123").json()
    assert out["allocation_success"] and not out.get("security_term")


def test_unknown_panel_id_still_gets_the_check(env, monkeypatch):
    client, url_col, projects, _ = env
    projects.docs.append(_project("80419"))
    monkeypatch.setattr(traffic.bot_check, "decide", lambda check: ("term", "missing", 0))
    out = _store(client, panel="not-a-member").json()          # panel_profile.fetch -> None (fixture)
    assert out.get("security_term") is True


# --- Ad Traffic (2026-12-05, stages 2-3) ------------------------------------------------

_AD_PII = {"firstName": "Asha", "lastName": "Rao", "email": "asha@example.com", "phone": "+15551234567",
           "verifyConsent": True}


def test_ad_visitor_must_give_dob_and_gender(env, monkeypatch):
    client, url_col, projects, _ = env
    monkeypatch.setenv("SURVEY_ROUTING_ENABLED", "true")
    projects.docs.append(_project("1", routing=True))
    body = {"params": {"api": "false", "vid": "5725", "cc": "US", "rid": "ad-9", "route": "1", "utm_source": "meta"},
            "clientIp": "1.2.3.4", "sfwVisitorId": "visitor-0009", "pii": _AD_PII}
    resp = client.post("/api/store", json=body, headers={"CF-IPCountry": "US"})
    assert resp.status_code == 400 and "date of birth" in resp.json()["detail"]
    ok = _store(client, vid="5725", rid="ad-9", route=True, pii=_AD_PII, utm_source="meta").json()
    assert ok["allocation_success"]
    prof = url_col.docs[-1]["adProfile"]
    assert (prof["country"], prof["age"], prof["gender"]) == ("US", 40, "f")


def test_ad_visitor_with_no_fitting_survey_goes_to_panel_signup(env, monkeypatch):
    client, url_col, projects, _ = env
    monkeypatch.setenv("SURVEY_ROUTING_ENABLED", "true")
    out = _store(client, vid="5725", rid="ad-10", route=True, pii=_AD_PII, utm_source="meta", utm_campaign="c7").json()
    assert out["allocation_success"] is False
    assert out["redirect_url"] == ("https://surveyfieldwork.com/join?utm_source=meta&utm_medium=ad_traffic"
                                   "&utm_content=no_survey&utm_campaign=c7")
    assert url_col.docs[-1]["deadEnd"] == "panel_signup"
    # vendor traffic still ends at the vendor
    assert _store(client, route=True).json()["redirect_url"].startswith("https://vendor.example/term")


def test_ad_visitor_rerouted_then_panel_signup_when_no_study_is_left(env, monkeypatch):
    client, url_col, projects, _ = env
    monkeypatch.setenv("SURVEY_ROUTING_ENABLED", "true")
    projects.docs += [_project(str(100 + i), routing=True, priority=i) for i in range(1, 4)]
    rid = _store(client, vid="5725", rid="ad-11", route=True, pii=_AD_PII, utm_source="quora").json()["id"]
    for _ in range(2):
        loc = client.get("/surveyterminate", params={"rid": rid}, follow_redirects=False).headers["location"]
        assert loc.startswith("https://client.example/")
        rid = loc.split("rid=")[1]
    loc = client.get("/surveyterminate", params={"rid": rid}, follow_redirects=False).headers["location"]
    assert loc.startswith("https://surveyfieldwork.com/join?utm_source=quora")


# --- one client study, several supplier links (2026-12-17) ---------------------------

def test_terminated_person_is_not_sent_to_the_same_study_by_another_link(env, monkeypatch):
    client, _, projects, _ = env
    same = "https://client.example/study-a?uid="
    projects.docs += [_project("101", liveLink=same), _project("102", liveLink=same, priority=1),
                      _project("103", priority=2)]
    for doc in projects.docs:
        doc["routingEnabled"] = True
    rid = _store(client, pid="101").json()["id"]
    loc = client.get("/surveyterminate", params={"rid": rid}, follow_redirects=False).headers["location"]
    assert loc.startswith("https://client.example/103")  # never 102: same client survey as 101


def test_returning_person_is_not_sent_to_a_study_taken_by_another_link(env):
    client, url_col, projects, _ = env
    same = "https://client.example/study-a?uid="
    projects.docs += [_project("80419", projectStatus="pause"), _project("101", liveLink=same, projectStatus="pause"),
                      _project("102", liveLink=same, priority=1), _project("103", priority=2)]
    url_col.docs.append({"_id": ObjectId(), "assignedSurveyId": "101", "sfwVisitorId": "visitor-0001",
                         "status": "TERMINATED"})
    assert _store(client).json()["survey_id"] == "103"


def test_a_test_link_visits_every_live_study_despite_earlier_tests(env):
    client, url_col, projects, _ = env
    projects.docs += [_project(no, routing=True, priority=i) for i, no in enumerate(("101", "102", "103", "104"))]
    for no in ("102", "103"):  # someone else's earlier tests with the same unreplaced link
        url_col.docs.append({"_id": ObjectId(), "assignedSurveyId": no, "sfwVisitorId": "visitor-other",
                             "vendorId": "5068", "respondentId": "[%RID%]", "status": "TERMINATED"})
    out = _store(client, pid="101", rid="[%RID%]").json()
    seen, rid = [out["survey_id"]], out["id"]
    while True:
        loc = client.get("/surveyterminate", params={"rid": rid}, follow_redirects=False).headers["location"]
        if not loc.startswith("https://client.example/"):
            break
        no, rid = loc.rsplit("/", 1)[1].split("?rid=")
        seen.append(no)
    assert seen[0] == "101" and sorted(seen) == ["101", "102", "103", "104"]
    assert loc.startswith("https://vendor.example/term")


# --- repeats and fraud stops (2026-12-21) ---------------------------------------------

def _past(survey_no, status="TERMINATED", ip="1.2.3.4", visitor="someone-else"):
    return {"_id": ObjectId(), "assignedSurveyId": survey_no, "sfwVisitorId": visitor, "clientIp": ip, "status": status}


@pytest.mark.parametrize("past,reason", [
    (_past("102"), "ip_repeat"), (_past("102", "COMPLETE"), "ip_repeat"), (_past("102", "INCOMPLETE"), "ip_repeat"),
    (_past("102", ip="9.9.9.9", visitor="visitor-0001"), "already_taken")])
def test_a_repeat_goes_to_the_next_study(env, past, reason):
    client, url_col, projects, _ = env
    same = "https://client.example/study-a?uid="
    projects.docs += [_project("101", routing=True, liveLink=same),
                      _project("102", routing=True, priority=1, liveLink=same), _project("103", routing=True, priority=2)]
    url_col.docs.append(past)                                 # same client study by another supplier's link
    out = _store(client, pid="101").json()
    assert out["survey_id"] == "103"
    assert next(d for d in url_col.docs if str(d["_id"]) == out["id"])["prescreen"]["reasons"] == [reason]


def test_ip_check_also_applies_after_a_terminate_and_ends_at_the_vendor(env):
    client, url_col, projects, _ = env
    projects.docs += [_project("101", routing=True), _project("102", routing=True)]
    url_col.docs.append(_past("102"))
    rid = _store(client, pid="101").json()["id"]
    loc = client.get("/surveyterminate", params={"rid": rid}, follow_redirects=False).headers["location"]
    assert loc.startswith("https://vendor.example/term")


def test_another_ip_or_the_switch_lets_people_in(env, monkeypatch):
    client, url_col, projects, _ = env
    projects.docs.append(_project("101"))
    url_col.docs.append(_past("101", ip="9.9.9.9"))
    assert _store(client, pid="101").json()["survey_id"] == "101"
    assert _store(client, pid="101", rid="v-2", visitor="visitor-0002").json()["allocation_success"] is False
    monkeypatch.setenv("IP_DUPLICATE_CHECK", "false")
    assert _store(client, pid="101", rid="v-3", visitor="visitor-0003").json()["survey_id"] == "101"


BORN = {"birthday_year": str(date.today().year - 40), "birthday_month": 1, "birthday_day": 1}   # as _store sends it


def _done(survey_no, device="fp_1", born=BORN, status="COMPLETE"):
    return {**_past(survey_no, status, ip="9.9.9.9"), "deviceFingerprint": device, "profilingData": born}


def _device_store(client, **kw):
    real = client.post
    client.post = lambda url, json, headers: real(url, json={**json, "deviceFingerprint": "fp_1"}, headers=headers)
    try:
        return _store(client, **kw)
    finally:
        client.post = real


def test_a_completed_study_is_not_offered_again_to_the_same_device_and_birth_date(env, monkeypatch):
    client, url_col, projects, _ = env
    same = "https://client.example/study-a?uid="
    projects.docs += [_project("101", routing=True, liveLink=same),
                      _project("102", routing=True, priority=1, liveLink=same), _project("103", routing=True, priority=2)]
    url_col.docs.append(_done("102"))                         # completed by another supplier's link, other IP and browser
    out = _device_store(client, pid="101").json()
    assert out["survey_id"] == "103"
    assert next(d for d in url_col.docs if str(d["_id"]) == out["id"])["prescreen"]["reasons"] == ["completed_before"]
    monkeypatch.setenv("REPEAT_COMPLETE_CHECK", "false")
    assert _device_store(client, pid="101", rid="v-2", visitor="visitor-0002", ip="5.5.5.5").json()["survey_id"] == "101"


def test_completed_study_is_skipped_after_a_terminate_too(env):
    client, url_col, projects, _ = env
    projects.docs += [_project("101", routing=True), _project("102", routing=True)]
    url_col.docs.append(_done("102"))
    rid = _device_store(client, pid="101").json()["id"]
    loc = client.get("/surveyterminate", params={"rid": rid}, follow_redirects=False).headers["location"]
    assert loc.startswith("https://vendor.example/term")


@pytest.mark.parametrize("past", [
    _done("101", device="fp_2"), _done("101", born={**BORN, "birthday_day": 2}), _done("101", born={}),
    _done("101", status="TERMINATED")])
def test_device_or_birth_date_alone_or_no_complete_lets_people_in(env, past):
    client, url_col, projects, _ = env
    projects.docs.append(_project("101"))
    url_col.docs.append(past)
    assert _device_store(client, pid="101").json()["survey_id"] == "101"


def _finish(client, url_col, projects, minutes, status="INCOMPLETE", loi="12"):
    projects.docs.append(_project("101", loi=loi))
    rid = _store(client, pid="101").json()["id"]
    doc = next(d for d in url_col.docs if str(d["_id"]) == rid)
    doc.update(createdAt=datetime.utcnow() - timedelta(minutes=minutes), status=status)
    go = lambda: client.get("/surveycomplete", params={"rid": rid}, follow_redirects=False).headers["location"]
    return go, doc


def test_speeder_complete_is_refused_and_stays_refused(env):
    client, url_col, projects, _ = env
    go, doc = _finish(client, url_col, projects, minutes=3)      # under a third of 12 minutes
    assert go().startswith("https://vendor.example/term")
    assert (doc["status"], doc["clientStatus"], doc["fraudStop"]) == ("SECURITY_TERMINATED", "COMPLETE", "speeder")
    doc["createdAt"] = datetime.utcnow() - timedelta(minutes=30)  # reloads the complete page later
    assert go().startswith("https://vendor.example/term") and doc["fraudStop"] == "speeder"


@pytest.mark.parametrize("minutes,loi", [(5, "12"), (1, "")])
def test_normal_complete_still_counts(env, minutes, loi):
    client, url_col, projects, _ = env
    go, doc = _finish(client, url_col, projects, minutes=minutes, loi=loi)
    assert go().startswith("https://vendor.example/done") and doc["status"] == "COMPLETE"
    assert go().startswith("https://vendor.example/done")        # page reloaded: still a complete


def test_complete_after_a_terminate_is_refused(env):
    client, url_col, projects, _ = env
    go, doc = _finish(client, url_col, projects, minutes=20, status="TERMINATED")
    assert go().startswith("https://vendor.example/term") and doc["fraudStop"] == "complete_after_terminate"


@pytest.mark.parametrize("status,reason", [("live", "country"), ("pause", "project_closed"), ("close", "project_closed")])
def test_no_live_study_in_the_respondents_country_ends_at_the_vendor_terminate(env, monkeypatch, status, reason):
    """CPX / Cint ended 2026-12-19: no study in the person's country is a terminate."""
    client, url_col, projects, _ = env
    monkeypatch.setenv("COUNTRY_ROUTING_ENABLED", "true")
    projects.docs += [_project("80419", country="IN", projectStatus=status), _project("90001", country="IN")]
    out = _store(client, country="US", cc="IN").json()
    assert out["allocation_success"] is False and out["redirect_url"].startswith("https://vendor.example/term")
    rec = url_col.docs[0]
    assert (rec["status"], rec["notRoutedReason"]) == ("NOT_ROUTED", reason)
    assert rec.get("surveySource") != "CPX"


def test_api_traffic_ends_at_the_vendor_terminate(env):
    client, url_col, _, _ = env
    body = {"params": {"api": "true", "vid": "5068", "cc": "US", "rid": "v-9"}, "clientIp": "1.2.3.4", "sfwVisitorId": "v9"}
    out = client.post("/api/store", json=body, headers={"CF-IPCountry": "US"}).json()
    assert out["allocation_success"] is False and out["redirect_url"] == "https://vendor.example/term?x=1&id=v-9"
    assert (url_col.docs[0]["status"], url_col.docs[0]["notRoutedReason"]) == ("NOT_ROUTED", "no_exchange")


def test_country_has_studies_but_none_fits_is_a_terminate(env):
    client, _, projects, _ = env
    projects.docs += [_project("80419", projectStatus="pause"),
                      _project("90001", qualification={"enabled": True, "genders": ["m"]})]  # she is f
    out = _store(client).json()
    assert out["allocation_success"] is False and out["redirect_url"].startswith("https://vendor.example/term")


def test_default_criteria_when_none_are_set():
    born = lambda age: {"birthday_year": date.today().year - age, "birthday_month": 1, "birthday_day": 1}  # noqa: E731
    open_study = _project("1")
    assert r.evaluate(open_study, {}, {**born(18), "gender": "m"})[0] and r.evaluate(open_study, {}, {**born(99), "gender": "f"})[0]
    assert r.evaluate(open_study, {}, {**born(17), "gender": "m"}) == (False, ["age"])
    assert r.evaluate(open_study, {}, {**born(100), "gender": "m"}) == (False, ["age"])
    assert r.evaluate(open_study, {}, {**born(40), "gender": "o"}) == (False, ["gender"])
    women = _project("2", qualification={"enabled": True, "genders": ["f"]})  # age not set -> 18-99
    assert r.evaluate(women, {}, {**born(100), "gender": "f"}) == (False, ["age"])


def test_study_without_a_country_gets_no_routed_traffic(env):
    client, _, projects, _ = env
    projects.docs += [_project("80419", projectStatus="pause"), _project("90001", country="")]
    assert _store(client).json()["allocation_success"] is False


@pytest.mark.parametrize("crit", [{"ageRanges": [{"min": 18, "max": 30}]}, {"genders": ["m"]}, {"cities": "Mumbai"}])
def test_paused_study_diverts_only_to_a_study_the_person_qualifies_for(env, crit):
    client, _, projects, _ = env  # she is 40, f, city not given
    projects.docs += [_project("80419", projectStatus="pause"),
                      _project("90001", priority=1, qualification={"enabled": True, **crit})]
    out = _store(client).json()
    assert out["allocation_success"] is False and out["redirect_url"].startswith("https://vendor.example/term")
    projects.docs.append(_project("90002", priority=2))
    assert _store(client, rid="v-2", visitor="visitor-0002").json()["survey_id"] == "90002"


def test_not_routed_shows_as_terminate():
    from app.services import traffic_service as ts
    assert ts.TrafficService._normalize_status(None, "NOT_ROUTED") == "Terminate"
    assert "NOT_ROUTED" in ts.raw_statuses_for("Terminate")


def test_routed_respondents_use_their_own_suppliers_links():
    """Owner 2026-12-25: routed people enter only their own supplier's link of a study;
    a source with no live link of its own (ad traffic) uses SurveyFieldwork Panel's."""
    from services.survey_routing import own_supplier_vendor, panel_vendor_id
    projects = [{"surveyNo": "24842", "vendorId": "3374"}, {"surveyNo": "60231", "vendorId": "2656"},
                {"surveyNo": "98063", "vendorId": "8236"}]
    assert own_supplier_vendor({"vendorId": "3374"}, projects) == "3374"
    assert own_supplier_vendor({"vendorId": " 8236 "}, projects) == "8236"
    assert own_supplier_vendor({"vendorId": "6499"}, projects) == panel_vendor_id()
    assert own_supplier_vendor({}, projects) == panel_vendor_id()
    assert own_supplier_vendor({"vendorId": "6499"}, [{"surveyNo": "1", "vendorId": "3374"}]) == ""
