"""
Panel members are offered our own projects (2026-10-21); since CPX / Cint ended
(2026-12-19) a member with nothing to take goes back to the Panel's survey wall
through its no-survey return. Project qualifications with several age ranges and
SurveyFieldwork Panel questions.
"""
from datetime import date

import routers.traffic as traffic
from services import panel_questions as pq
from services import survey_routing as r
from tests.test_survey_routing import _project, env  # noqa: F401  (pytest fixture)

LANDING = "https://torpedo.example/takesurvey?api=true&vid=2656&cc=US&rid=pr-1&panel=SFW1"
PANEL_TERM = "https://panel.example/api/surveys/redirect/terminate?x=1"


def _no_survey(out):
    """Sent to the Panel's no-survey return (not its terminate), still for this member."""
    url = out.get("redirect_url") or ""
    return (out["allocation_success"] is False and "/api/surveys/redirect/nosurvey" in url
            and "/redirect/terminate" not in url and "panel=SFW1" in url)
SET_UP = {"enabled": True, "genders": ["f"]}  # qualifications switched on: who fits is defined
MEMBER = {"birthday_day": 1, "birthday_month": 1, "birthday_year": date.today().year - 30, "gender": "f",
          "zip_code": "", "targeting": {}, "panelAnswers": {"CORE_24": 1, "CORE_29": [1, 3]}}


def _member_env(env, monkeypatch, projects_list):
    client, url_col, projects, db = env
    monkeypatch.setenv("SURVEY_ROUTING_ENABLED", "true")
    for doc in projects_list:                 # members enter only through SFW Panel links (2026-12-24)
        doc.setdefault("vendorId", "2656")
    projects.docs += projects_list
    async def member(_pid):
        return MEMBER
    monkeypatch.setattr(traffic.panel_profile, "fetch", member)
    db["vendors"].docs.append({"vid": "2656", "vendorName": "SurveyFieldwork Panel", "vendorVariable": "rid",
                               "terminateRD": [PANEL_TERM]})
    return client, url_col, db


def _panel_store(client, url=LANDING):
    params = {"api": "true", "vid": "2656", "cc": "US", "rid": "pr-1", "panel": "SFW1"}
    body = {"params": params, "clientIp": "1.2.3.4", "sfwVisitorId": "visitor-p1", "url": url}
    return client.post("/api/store", json=body, headers={"CF-IPCountry": "US"}).json()


def test_age_ranges_and_panel_questions_evaluate():
    qual = {"enabled": True, "ageRanges": [{"min": 18, "max": 24}, {"min": 35, "max": 44}],
            "panelQuestions": [{"id": "CORE_24", "qualifying": [1, 2]}, {"id": "CORE_29", "qualifying": ["3"]}]}
    p = _project("1", qualification=qual)
    year = date.today().year
    prof = {"birthday_year": year - 40, "birthday_month": 1, "birthday_day": 1, "panelAnswers": {"CORE_24": 2, "CORE_29": [3, 4]}}
    assert r.evaluate(p, {}, prof) == (True, [])
    assert r.evaluate(p, {}, {**prof, "birthday_year": year - 30}) == (False, ["age"])        # between the ranges
    assert r.evaluate(p, {}, {**prof, "panelAnswers": {"CORE_24": 5}}) == (False, ["CORE_24", "CORE_29_missing"])
    # someone outside the panel answers on the landing page (pq_<id>, same codes)
    landing = r.clean_answers({"pq_CORE_24": "1", "pq_CORE_29": ["3"], "pq_bad id": "1", "pq_CORE_99": "x"})
    assert landing == {"pq_CORE_24": "1", "pq_CORE_29": ["3"]}
    assert r.evaluate(p, landing, {"birthday_year": year - 20, "birthday_month": 1, "birthday_day": 1}) == (True, [])


def test_panel_question_landing_wording_and_codes():
    catalog = {"CORE_24": {"id": "CORE_24", "type": "single", "countries": {
        "IN": {"text": "Employment?", "options": [{"code": 1, "label": "Full-time"}, {"code": 11, "label": "Daily wage"}]},
        "US": {"text": "Employment (US)?", "options": [{"code": 1, "label": "Full-time (35+ h)"}]}}}}
    crit = [pq.criteria([{"id": "CORE_24", "qualifying": [1]}])]
    q = pq.questions(crit, {}, "IN", catalog)[0]
    assert q == {"id": "pq_CORE_24", "type": "select", "text": "Employment?",
                 "options": [{"value": "1", "label": "Full-time"}, {"value": "11", "label": "Daily wage"}]}
    assert pq.questions(crit, {}, "US", catalog)[0]["text"] == "Employment (US)?"
    assert pq.questions(crit, {"CORE_24": 3}, "IN", catalog) == []          # a member's profile already answers it


def test_member_answers_keep_codes_only():
    assert pq.member_answers({"CORE_24": 1, "CORE_29": [1, 3], "CONTACT_01": 9876, "CORE_06": "Mumbai",
                              "CORE_14": [{"birthYear": 2014}], "x": 1}) == {"CORE_24": 1, "CORE_29": [1, 3]}


def test_panel_member_goes_to_our_matching_project_first(env, monkeypatch):
    fits = _project("201", routing=True, loi="12", qualification={"enabled": True, "panelQuestions": [{"id": "CORE_24", "qualifying": [1]}]})
    client, url_col, db = _member_env(env, monkeypatch, [fits])
    out = _panel_store(client)
    assert out["allocation_success"] and out["source"] == "PROJECT"
    rec = url_col.docs[0]
    assert (rec["assignedSurveyId"], rec["entryType"], rec["routedFrom"], rec["panelFirst"], rec["surveyLoi"]) == \
        ("201", "panel_project", "panel", True, 12.0)
    assert rec["params"]["pid"] == "201" and rec["params"]["api"] == "false"
    assert rec["profilingData"]["panelAnswers"] == MEMBER["panelAnswers"]


def test_panel_member_with_no_fitting_project_gets_no_survey(env, monkeypatch):
    other = _project("202", routing=True, qualification={"enabled": True, "panelQuestions": [{"id": "CORE_24", "qualifying": [4]}]})
    client, url_col, db = _member_env(env, monkeypatch, [other])
    out = _panel_store(client)
    assert _no_survey(out)
    assert (url_col.docs[0]["status"], url_col.docs[0]["notRoutedReason"]) == ("NOT_ROUTED", "panel_no_survey")


def test_step_by_step_back_to_wall_after_each_study_then_no_survey(env, monkeypatch):
    """Owner, 2026-11-29: one step per click. A screen-out in our study goes back to
    the survey wall; the next click gets the next study that fits; "no surveys now"
    when none is left."""
    fits = [_project("303", routing=True, qualification=SET_UP), _project("313", routing=True, qualification=SET_UP)]
    client, url_col, db = _member_env(env, monkeypatch, fits)

    def click(rid, visitor):
        params = {"api": "true", "vid": "2656", "cc": "US", "rid": rid, "panel": "SFW1"}
        body = {"params": params, "clientIp": "1.2.3.4", "sfwVisitorId": visitor, "url": LANDING}
        return client.post("/api/store", json=body, headers={"CF-IPCountry": "US"}).json()

    first = click("pr-1", "visitor-p1")
    loc = client.get("/surveyterminate", params={"rid": first["id"]}, follow_redirects=False).headers["location"]
    assert "takesurvey" not in loc and "after=projects" not in loc      # back to the wall
    second = click("pr-2", "visitor-p2")
    assert {first["survey_id"], second["survey_id"]} == {"303", "313"}
    client.get("/surveyquotafull", params={"rid": second["id"]}, follow_redirects=False)
    third = click("pr-3", "visitor-p3")
    assert _no_survey(third)                                            # no study left


def test_old_chain_when_step_by_step_is_off(env, monkeypatch):
    """PANEL_STEP_BY_STEP=false: a terminate chains straight to the next study of ours
    (there is no CPX / Cint leg any more)."""
    monkeypatch.setenv("PANEL_STEP_BY_STEP", "false")
    fits = [_project("203", routing=True, qualification=SET_UP), _project("213", routing=True, qualification=SET_UP)]
    client, url_col, db = _member_env(env, monkeypatch, fits)
    first = _panel_store(client)
    loc = client.get("/surveyterminate", params={"rid": first["id"]}, follow_redirects=False).headers["location"]
    other = ({"203", "213"} - {first["survey_id"]}).pop()
    assert loc.startswith(f"https://client.example/{other}?") and "after=projects" not in loc


def test_security_terminate_never_routes_on(env, monkeypatch):
    client, url_col, db = _member_env(env, monkeypatch, [_project("204", routing=True, qualification=SET_UP)])
    rid = _panel_store(client)["id"]
    resp = client.get("/surveysecurity", params={"rid": rid}, follow_redirects=False)
    assert "after=projects" not in resp.headers.get("location", "")


def test_switch_off_means_no_survey(env, monkeypatch):
    monkeypatch.setenv("PANEL_PROJECTS_FIRST", "false")
    client, url_col, db = _member_env(env, monkeypatch, [_project("205", routing=True)])
    assert _no_survey(_panel_store(client))


def test_members_enter_only_through_the_sfw_panel_link(env, monkeypatch):
    """SFW Panel is the default supplier (2026-12-24): a study whose only link is another
    supplier's is not offered; with an SFW Panel link the member goes in through that one."""
    study = "https://client.example/rbb?rid="
    dynata = _project("401", routing=True, liveLink=study, vendorId="3374")
    client, url_col, db = _member_env(env, monkeypatch, [dynata])
    assert _no_survey(_panel_store(client))
    db["projects"].docs.append(_project("402", routing=True, liveLink=study, vendorId="2656"))
    out = _panel_store(client)
    assert out["allocation_success"] and out["survey_id"] == "402"


def test_an_entry_under_another_link_still_counts_as_taken(env, monkeypatch):
    study = "https://client.example/rbb?rid="
    client, url_col, db = _member_env(env, monkeypatch, [_project("411", routing=True, liveLink=study, vendorId="3374"),
                                                        _project("412", routing=True, liveLink=study)])
    url_col.docs.append({"assignedSurveyId": "411", "panelId": "SFW1", "status": "TERMINATED"})  # routed in before
    assert _no_survey(_panel_store(client))


def test_projects_without_qualifications_get_panel_members(env, monkeypatch):
    # 2026-11-24: any live routing-enabled project is offered, qualifications or not
    client, url_col, db = _member_env(env, monkeypatch, [_project("207", routing=True)])
    out = _panel_store(client)
    assert out["source"] == "PROJECT" and out["survey_id"] == "207"


def test_routing_disabled_project_never_gets_panel_members(env, monkeypatch):
    client, url_col, db = _member_env(env, monkeypatch, [_project("208", routing=False)])
    assert _no_survey(_panel_store(client))


def test_non_members_get_their_vendor_terminate(env, monkeypatch):
    client, url_col, projects, db = env
    monkeypatch.setenv("SURVEY_ROUTING_ENABLED", "true")
    projects.docs.append(_project("206", routing=True))
    body = {"params": {"api": "true", "vid": "5068", "cc": "US", "rid": "v-9"}, "clientIp": "1.2.3.4", "sfwVisitorId": "v9"}
    out = client.post("/api/store", json=body, headers={"CF-IPCountry": "US"}).json()
    assert out["allocation_success"] is False and out["redirect_url"].startswith("https://vendor.example/term")
    assert "nosurvey" not in out["redirect_url"]


def test_member_study_answers_remembered_and_not_asked_again(env, monkeypatch):
    """A Panel member answers a study question once (2026-11-29): later visits are
    not asked it again, and routing still sees the remembered answer."""
    emp = {"enabled": True, "employment": ["employed_full_time"]}
    client, url_col, db = _member_env(env, monkeypatch, [
        _project("71", routing=True, qualification=emp), _project("72", routing=True, qualification=emp)])

    def store(rid, visitor, answers):
        params = {"api": "true", "vid": "2656", "cc": "US", "rid": rid, "panel": "SFW1"}
        body = {"params": params, "clientIp": "1.2.3.4", "sfwVisitorId": visitor, "url": LANDING,
                "qualification": answers}
        return client.post("/api/store", json=body, headers={"CF-IPCountry": "US"}).json()

    first = store("pr-1", "visitor-p1", {"employment": "employed_full_time"})
    assert first["survey_id"] in {"71", "72"}
    saved = db["panel_member_answers"].docs[0]
    assert saved["_id"] == "SFW1" and saved["answers"]["employment"]["value"] == "employed_full_time"

    second = store("pr-2", "visitor-p2", {})  # not asked this time
    assert second["survey_id"] in {"71", "72"}  # still qualifies: the remembered answer counts

    projects = [_project("71", routing=True, qualification=emp)]
    assert [q["id"] for q in r.questions_for(projects)] == ["employment"]
    assert r.questions_for(projects, answered={"employment": "employed_full_time"}) == []


def test_panel_member_never_enters_the_same_survey_twice(env, monkeypatch):
    """New visit, new rid, new browser: still the same Panel member (2026-11-29)."""
    client, url_col, db = _member_env(env, monkeypatch, [_project("81", routing=True), _project("82", routing=True)])

    def store(rid, visitor):
        params = {"api": "true", "vid": "2656", "cc": "US", "rid": rid, "panel": "SFW1"}
        body = {"params": params, "clientIp": "1.2.3.4", "sfwVisitorId": visitor, "url": LANDING}
        return client.post("/api/store", json=body, headers={"CF-IPCountry": "US"}).json()

    first = store("pr-1", "visitor-p1")["survey_id"]
    second = store("pr-2", "visitor-p2")["survey_id"]
    assert {first, second} == {"81", "82"}


def test_shared_mobile_ip_does_not_block_a_member(env, monkeypatch):
    """2026-12-24: a Dynata respondent on the same Jio IP (1.2.3.4 here) entered the study
    before; the member never did and still gets it. Vendor traffic keeps the IP rule."""
    study = "https://client.example/setu?rid="
    client, url_col, db = _member_env(env, monkeypatch, [_project("501", routing=True, liveLink=study, vendorId="3374"),
                                                        _project("502", routing=True, liveLink=study)])
    url_col.docs.append({"assignedSurveyId": "501", "vendorId": "3374", "respondentId": "dyn-1",
                         "sfwVisitorId": "someone-else", "clientIp": "1.2.3.4", "status": "TERMINATED"})
    out = _panel_store(client)
    assert out["allocation_success"] and out["survey_id"] == "502"


def test_who_counts_as_a_panel_member_entry():
    assert r.is_panel_member_record({"vendorId": "2656", "panelId": "SFW795D176F97"})
    assert not r.is_panel_member_record({"vendorId": "2656", "panelId": "[%PANEL%]"})
    assert not r.is_panel_member_record({"vendorId": "2656", "panelId": ""})
    assert not r.is_panel_member_record({"vendorId": "3374", "panelId": "SFW795D176F97"})
