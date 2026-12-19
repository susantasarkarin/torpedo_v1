"""Survey dashboards: Zoho webhook + uploaded export, counts by quota, downloads, and what a client can see."""
import csv
import io
import json
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth_guard
import database
import routers.survey_dashboards as R
from services import survey_dashboards as S
from session_state import verify_session
from tests._fakemongo import FakeDB

HOOK = "/api/webhooks/zoho-survey"
HEADER = ["rid", "QS1.    In which city do you reside? ", "   QS3.  Please mention your age", "QS5.    Gender. ",
          "QS10b. Tickets\n [ Online ]", "QS10b. Tickets\n [ Online ]", "IP address", "Response ID", "Response Status"]
DATA = [
    ["r1", "Delhi", "18", "Male", "a, \"b\"\nc", "", "1.1.1.1", "101", "Completed"],
    ["r2", "delhi ", "24", "Female", "", "", "1.1.1.2", "102", "Completed"],
    ["r3", "Mumbai", "25", "Female", "", "", "1.1.1.3", "103", "Completed"],
    ["r4", "Mumbai", "17", "", "", "", "1.1.1.4", "104", "Completed"],
    ["r5", "Pune", "30", "Male", "", "", "1.1.1.5", "105", "Partially Completed"],
    ["r6", "Pune", "30", "Male", "", "", "1.1.1.6", "106", ""],
]
LIVE = {"responseId": "201", "city": "Delhi", "age": "40", "gender": "Male", "status": "Completed"}


@pytest.fixture
def world(monkeypatch):
    dbs = {}
    monkeypatch.setattr(database, "get_database", lambda name: dbs.setdefault(name, FakeDB()))
    app = FastAPI()
    app.include_router(R.router)
    app.include_router(R.public_router)
    app.dependency_overrides[verify_session] = lambda: "admin"
    c = TestClient(app)
    c.app_ = app
    return c


def make(c, **body):
    r = c.post("/api/survey-dashboards", json={"name": "RBB (Wave8)", **body})
    assert r.status_code == 200, r.text
    return "/api/survey-dashboards/" + r.json()["id"]


def key_for(c, url):
    return {"X-Survey-Key": c.post(url + "/webhook-key").json()["key"]}


def upload(c, url, data=DATA, header=HEADER, name="w8.csv"):
    buf = io.StringIO()
    csv.writer(buf).writerows(([header] if header else []) + data)
    return c.post(url + "/upload", files={"file": (name, buf.getvalue().encode("utf-8-sig"))})


def read_csv(r):
    return list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"), newline="")))


# --- webhook ---------------------------------------------------------------------

@pytest.mark.parametrize("body", [
    json.dumps(LIVE),
    "Survey=" + json.dumps(LIVE),
    urlencode({"Survey": json.dumps(LIVE)}),
    json.dumps({"Survey": LIVE}),
    urlencode(LIVE),
    json.dumps({"Response ID": 201, "City": ["Delhi"], "Age": 40, "Gender": "Male", "Status": "Completed"}),
])
def test_webhook_accepts_every_format_zoho_offers(world, body):
    url = make(world)
    r = world.post(HOOK, content=body, headers=key_for(world, url))
    assert r.json() == {"received": True}
    s = world.get(url + "/summary").json()
    assert s["cities"] == [{"label": "Delhi", "total": 1, "gender": {"Male": 1}, "age": {"35-44": 1}}]


def test_same_response_sent_twice_counts_once_with_the_latest_answers(world):
    url = make(world)
    key = key_for(world, url)
    world.post(HOOK, json={**LIVE, "status": "Partial"}, headers=key)
    assert world.get(url + "/summary").json()["total"]["total"] == 0
    world.post(HOOK, json=LIVE, headers=key)
    s = world.get(url + "/summary").json()
    assert s["responses"] == 1 and s["total"]["total"] == 1


def test_webhook_needs_no_key(world):
    assert world.post(HOOK, json=LIVE).status_code == 404  # no dashboard yet
    url = make(world)
    for i, headers in enumerate(({}, {"X-Survey-Key": ""}, {"X-Survey-Key": "wrong"})):
        assert world.post(HOOK, json={**LIVE, "responseId": f"k{i}"}, headers=headers).status_code == 200
    assert world.get(url + "/summary").json()["responses"] == 3
    assert "hash" not in world.get("/api/survey-dashboards").text


def test_webhook_goes_to_its_own_dashboard(world):
    a, b = make(world), make(world)
    world.post(HOOK, json=LIVE, headers=key_for(world, a))  # an old key still picks its dashboard
    assert world.get(a + "/summary").json()["responses"] == 1
    world.post(HOOK, json=LIVE)  # no key: the newest
    assert world.get(b + "/summary").json()["responses"] == 1
    path = next(d["webhookPath"] for d in world.get("/api/survey-dashboards").json()["dashboards"] if a.endswith(d["id"]))
    world.post(path, json={**LIVE, "responseId": "own"})
    assert world.get(a + "/summary").json()["responses"] == 2
    assert world.post(HOOK + "/000000000000000000000000", json=LIVE).status_code == 404


def test_setup_mistakes_are_shown_on_the_dashboard(world):
    url = make(world)
    key = key_for(world, url)

    def info():
        return world.get("/api/survey-dashboards").json()["dashboards"][0]
    assert world.post(HOOK, json={"foo": "bar"}, headers=key).status_code == 400
    assert "foo" in info()["lastLiveError"]
    assert world.post(HOOK, content="", headers=key).status_code == 400
    world.post(HOOK, json={"responseId": "1", "city": "Delhi", "age": ""}, headers=key)
    assert info()["lastLiveError"] is None and info()["liveMissing"] == ["gender", "status"]
    assert world.post(HOOK, content="x" * 1_000_001, headers=key).status_code == 413


def test_responses_without_a_status_count_only_when_asked(world):
    url = make(world)
    key = key_for(world, url)
    world.post(HOOK, json={k: v for k, v in LIVE.items() if k != "status"}, headers=key)
    s = world.get(url + "/summary").json()
    assert s["total"]["total"] == 0 and s["notCounted"] == {"No status": 1}
    world.put(url, json={"countNoStatus": True})
    assert world.get(url + "/summary").json()["total"]["total"] == 1


# --- file -------------------------------------------------------------------------

def test_counts_by_quota(world):
    url = make(world)
    assert upload(world, url).json() == {"responses": 6, "matchedLive": 0, "liveNotInFile": 0}
    s = world.get(url + "/summary").json()
    assert s["responses"] == 6 and s["total"]["total"] == 4 and s["liveOnly"] == 0
    assert s["genders"] == ["Male", "Female", S.NO_ANSWER]
    assert s["ages"] == ["18-24", "25-34", "35-44", "45+", S.NO_ANSWER]
    assert s["total"]["age"] == {"18-24": 2, "25-34": 1, S.NO_ANSWER: 1}
    assert [(x["label"], x["total"]) for x in s["cities"]] == [("Delhi", 2), ("Mumbai", 2)]
    assert s["notCounted"] == {"Partially Completed": 1, "No status": 1}


def test_file_and_live_responses_do_not_double_count(world):
    url = make(world)
    key = key_for(world, url)
    world.post(HOOK, json={**LIVE, "responseId": "101"}, headers=key)
    world.post(HOOK, json=LIVE, headers=key)
    assert upload(world, url).json() == {"responses": 6, "matchedLive": 1, "liveNotInFile": 1}
    assert world.get(url + "/summary").json()["responses"] == 7
    world.post(HOOK, json={**LIVE, "responseId": "105", "city": "Pune"}, headers=key)  # partial in the file, now completed
    s = world.get(url + "/summary").json()
    assert s["responses"] == 7 and s["total"]["total"] == 6 and s["liveOnly"] == 1
    newer = DATA[:5] + [["r7", "Delhi", "40", "Male", "", "", "", "201", "Completed"]]  # 106 is gone, 201 now has full data
    assert upload(world, url, newer).json() == {"responses": 6, "matchedLive": 1, "liveNotInFile": 0}
    assert world.get(url + "/summary").json()["responses"] == 6
    assert read_csv(world.get(url + "/download")) == [HEADER] + newer


def test_download(world):
    url = make(world)
    key = key_for(world, url)
    world.post(HOOK, json=LIVE, headers=key)
    assert read_csv(world.get(url + "/download")) == [S.LIVE_HEADER, ["201", "Delhi", "40", "Male", "Completed"]]
    upload(world, url)
    live = ["", "Delhi", "40", "Male", "", "", "", "201", "Completed"]
    r = world.get(url + "/download")
    assert read_csv(r) == [HEADER] + DATA + [live]
    assert "RBB%20%28Wave8%29%20-%20all%20data.csv" in r.headers["content-disposition"]
    assert [x[7] for x in read_csv(world.get(url + "/download?completed=true"))] == ["Response ID", "101", "102", "103", "104", "201"]
    world.put(url, json={"columns": {"city": "QX9."}})  # mapping no longer fits the stored file
    rows = read_csv(world.get(url + "/download"))
    assert rows[0] == HEADER + S.LIVE_HEADER and rows[-1][-5:] == ["201", "Delhi", "40", "Male", "Completed"]


def test_rows_without_or_with_repeated_response_id_are_all_kept(world):
    url = make(world)
    data = [r[:7] + [rid] + r[8:] for r, rid in zip(DATA, ["", "", "9", "9", "10", "11"])]
    assert upload(world, url, data).json()["responses"] == 6
    assert read_csv(world.get(url + "/download")) == [HEADER] + data


def test_bad_files_change_nothing(world):
    url = make(world)
    upload(world, url)
    for bad in (upload(world, url, []), upload(world, url, [], None), upload(world, url, DATA, ["x"] * 9),
                upload(world, url, name="w8.pdf"), world.post(url + "/upload", files={"file": ("a.xlsx", b"junk")})):
        assert bad.status_code == 400
    assert world.get(url + "/summary").json()["responses"] == 6


def test_excel_upload(world):
    from openpyxl import Workbook
    url, wb, out = make(world), Workbook(), io.BytesIO()
    for row in [HEADER] + [[r[0], r[1], int(r[2])] + r[3:7] + [int(r[7]), r[8]] for r in DATA[:3]]:
        wb.active.append(row)
    wb.save(out)
    world.post(HOOK, json={**LIVE, "responseId": "101"}, headers=key_for(world, url))
    r = world.post(url + "/upload", files={"file": ("w8.xlsx", out.getvalue())})
    assert r.json() == {"responses": 3, "matchedLive": 1, "liveNotInFile": 0}
    assert world.get(url + "/summary").json()["total"]["age"] == {"18-24": 2, "25-34": 1}


# --- planned quotas ----------------------------------------------------------------

PLAN = {"cities": ["Pune", "Bangalore"], "sections": [
    {"title": "Frequency", "field": "frequency", "groups": [
        {"label": "Once a week", "plan": 30},
        {"label": "Monthly", "plan": 50, "answers": ["Once in 15 days", "Once a month"]}],
     "also": [["Once every week", "Once a week"]]},
    {"title": "Male", "field": "occupation", "gender": "Male", "groups": [
        {"label": "White Collar", "plan": 24, "answers": ["Officers/executives- junior", "Skilled workers"]}]}]}


def plan(url):
    S.dashboards().update_one({"_id": S.get(url.split("/")[-1])["_id"]}, {"$set": {
        "quotas": PLAN, "columns": {**S.DEFAULT_COLUMNS, "occupation": "QN3a.", "frequency": "QS11."}}})


def test_planned_quotas(world):
    url = make(world)
    plan(url)
    key = key_for(world, url)
    for i, (city, gender, job, often) in enumerate([
            ("Bengaluru", "Male", "Officers / Executives - Junior", "Once every week"),
            ("Pune", "Male", "Astronaut", "Once a month"),
            ("Pune", "Female", "Skilled workers", ""),
            ("Delhi", "Male", "Skilled workers", "Once in 15 days")]):
        world.post(HOOK, json={**LIVE, "responseId": str(i), "city": city, "gender": gender, "occupation": job,
                               "frequency": often}, headers=key)
    s = world.get(url + "/summary").json()
    assert [(c["label"], c["total"], c["plan"]) for c in [s["total"]] + s["cities"]] == [
        ("Total", 4, 160), ("Pune", 2, 80), ("Bangalore", 1, 80), ("Delhi", 1, None)]
    often, male = s["sections"]
    assert often["rows"] == [
        {"label": "Once a week", "group": True, "plans": [60, 30, 30, None], "counts": [1, 0, 1, 0]},
        {"label": "Once in 15 days", "counts": [1, 0, 0, 1]},
        {"label": "Once a month", "counts": [1, 1, 0, 0]},
        {"label": "Monthly", "group": True, "plans": [100, 50, 50, None], "counts": [2, 1, 0, 1]},
        {"label": S.NO_ANSWER, "counts": [1, 1, 0, 0]}]
    assert male["rows"][2:] == [
        {"label": "White Collar", "group": True, "plans": [48, 24, 24, None], "counts": [2, 0, 1, 1]},
        {"label": S.NO_ANSWER, "counts": [1, 1, 0, 0]}]
    assert s["unmatched"] == {"Male: Astronaut": 1}


def test_planned_quotas_keep_their_columns_and_download(world):
    url = make(world)
    plan(url)
    assert world.put(url, json={"name": "New", "columns": S.DEFAULT_COLUMNS}).json()["columns"]["frequency"] == "QS11."
    key = key_for(world, url)
    world.post(HOOK, json={**LIVE, "occupation": "Student", "frequency": "Once a week"}, headers=key)
    assert read_csv(world.get(url + "/download")) == [
        S.LIVE_HEADER + ["Occupation", "Frequency"], ["201", "Delhi", "40", "Male", "Completed", "Student", "Once a week"]]
    world.post(HOOK, json=LIVE, headers=key)
    assert world.get("/api/survey-dashboards").json()["dashboards"][0]["liveMissing"] == ["occupation", "frequency"]
    header = HEADER + ["QN3a.  Your current occupation is", "QS11a. How frequently", "QS11. How often"]
    assert upload(world, url, [r + ["Student", "x", "Once a week"] for r in DATA], header).status_code == 200
    s = world.get(url + "/summary").json()
    assert s["sections"][0]["rows"][0]["counts"][0] == 4


# --- settings and access ------------------------------------------------------------

def test_age_groups_can_change(world):
    url = make(world, ageBands="18-30, 31+")
    upload(world, url)
    assert world.get(url + "/summary").json()["total"]["age"] == {"18-30": 3, S.NO_ANSWER: 1}
    for bad in ("18-24, 20-30", "abc", "30-20"):
        assert world.put(url, json={"ageBands": bad}).status_code == 400


def test_client_link_shows_counts_only_without_a_login(world):
    url = make(world)
    upload(world, url)
    link = world.post(url + "/client-access").json()["clientPath"].split("/")[-1]
    r = world.get("/api/quota-view/" + link)
    assert set(r.json()) == {"name", "genders", "ages", "total", "cities", "sections", "updatedAt"}
    assert r.json()["total"]["total"] == 4 and "1.1.1.1" not in r.text
    assert r.headers["cache-control"] == "no-store"
    assert world.get("/api/quota-view/unknown").status_code == 404
    again = world.post(url + "/client-access").json()["clientPath"].split("/")[-1]  # a new link replaces the old one
    assert again != link and world.get("/api/quota-view/" + link).status_code == 404
    assert world.get("/api/quota-view/" + again).status_code == 200
    world.delete(url + "/client-access")
    assert world.get("/api/quota-view/" + again).status_code == 404


def test_team_endpoints_need_a_login(world):
    url = make(world)
    world.app_.dependency_overrides.clear()
    for method, path in (("get", "/api/survey-dashboards"), ("get", url + "/summary"), ("get", url + "/download"),
                         ("post", url + "/webhook-key"), ("post", url + "/client-access"), ("delete", url)):
        assert getattr(world, method)(path).status_code == 401, path
    assert auth_guard.is_public("/api/quota-view/abc") and auth_guard.is_public(HOOK)
    assert not auth_guard.is_public("/api/survey-dashboards")


def test_delete_removes_the_responses(world):
    url = make(world)
    upload(world, url)
    world.delete(url)
    assert S.rows().docs == [] and world.get(url + "/summary").status_code == 404


def test_no_response_id_is_kept_once_and_replaced_by_the_file(world):
    url = make(world)
    no_id = {k: v for k, v in LIVE.items() if k != "responseId"}
    # Zoho posts each response twice: counted once
    assert world.post(HOOK, json=no_id).status_code == 200
    assert world.post(HOOK, json=no_id).status_code == 200
    s = world.get(url + "/summary").json()
    assert s["responses"] == 1 and s["total"]["total"] == 1
    info = world.get("/api/survey-dashboards").json()["dashboards"][0]
    assert info["lastLiveError"] is None and "responseId" in info["liveMissing"]
    # a different respondent is a second response
    world.post(HOOK, json={**no_id, "gender": "Female"})
    assert world.get(url + "/summary").json()["responses"] == 2
    # the uploaded export has every response with its real ID: stand-ins are dropped
    r = upload(world, url)
    assert r.status_code == 200 and r.json()["liveNotInFile"] == 0
    assert world.get(url + "/summary").json()["responses"] == len(DATA)
