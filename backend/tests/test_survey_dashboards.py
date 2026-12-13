"""Survey dashboards: sheet -> Mongo copy, counts by quota, downloads, and what a client can see."""
import csv
import io
import re
from urllib.parse import unquote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth_guard
import database
import routers.survey_dashboards as R
from services import survey_dashboards as S
from session_state import verify_session
from tests._fakemongo import FakeDB

HEADER = ["rid", "QS1.    In which city do you reside? ", "   QS3.  Please mention your age", "QS5.    Gender. ",
          "QS10b. Tickets\n [ Online ]", "QS10b. Tickets\n [ Online ]", "IP address", "Response Status"]
DATA = [
    ["r1", "Delhi", "18", "Male", "a, \"b\"\nc", "", "1.1.1.1", "Completed"],
    ["r2", "delhi ", "24", "Female", "", "", "1.1.1.2", "Completed"],
    ["r3", "Mumbai", "25", "Female", "", "", "1.1.1.3", "Completed"],
    ["r4", "Mumbai", "17", "", "", "", "1.1.1.4", "Completed"],
    ["r5", "Pune", "30", "Male", "", "", "1.1.1.5", "Partially Completed"],
    ["r6", "Pune", "30", "Male", "", "", "1.1.1.6", ""],
]
LINK = "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz/edit#gid=0"


class Answer:
    def __init__(self, body, code=200):
        self.body, self.status_code = body, code

    def json(self):
        return self.body


class Sheets:
    """The two Google Sheets calls the sync makes. Drops trailing blanks, as the real API does."""
    def __init__(self, grid, extra_rows=400):
        self.grid, self.row_count, self.error = grid, len(grid) + extra_rows, None

    def get(self, url, timeout=None):
        if self.error:
            return self.error
        if "/values/" not in url:
            return Answer({"sheets": [{"properties": {"title": "Sheet1", "gridProperties": {"rowCount": self.row_count}}}]})
        first, last = map(int, re.search(r"'Sheet1'!(\d+):(\d+)", unquote(url)).groups())
        assert last <= self.row_count  # past the grid the real API answers 400
        values = []
        for row in self.grid[first - 1:last]:
            row = list(row)
            while row and row[-1] == "":
                row.pop()
            values.append(row)
        while values and not values[-1]:
            values.pop()
        return Answer({"values": values} if values else {})


@pytest.fixture
def world(monkeypatch):
    dbs = {}
    monkeypatch.setattr(database, "get_database", lambda name: dbs.setdefault(name, FakeDB()))
    sheets = Sheets([HEADER] + [list(r) for r in DATA])
    monkeypatch.setattr(S, "google_session", lambda gd=None: (sheets, "torpedo@example.iam"))
    app = FastAPI()
    app.include_router(R.router)
    app.include_router(R.public_router)
    app.dependency_overrides[verify_session] = lambda: "admin"
    c = TestClient(app)
    c.sheets = sheets
    c.app_ = app
    return c


def make(c, **body):
    r = c.post("/api/survey-dashboards", json={"name": "RBB (Wave8)", "sheetLink": LINK, **body})
    assert r.status_code == 200, r.text
    return "/api/survey-dashboards/" + r.json()["id"]


def read_csv(r):
    return list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"), newline="")))


def test_counts_by_quota(world):
    url = make(world)
    assert world.post(url + "/sync").json() == {"responses": 6, "written": 7, "removed": 0}
    s = world.get(url + "/summary").json()
    assert s["responses"] == 6 and s["total"]["total"] == 4
    assert s["genders"] == ["Male", "Female", S.NO_ANSWER]
    assert s["ages"] == ["18-24", "25-34", "35-44", "45+", S.NO_ANSWER]
    assert s["total"]["age"] == {"18-24": 2, "25-34": 1, S.NO_ANSWER: 1}
    assert [(x["label"], x["total"]) for x in s["cities"]] == [("Delhi", 2), ("Mumbai", 2)]
    assert s["cities"][0]["gender"] == {"Male": 1, "Female": 1}
    assert s["notCounted"] == {"Partially Completed": 1, "No status": 1}


def test_sync_follows_the_sheet_and_writes_only_changes(world):
    url = make(world)
    world.post(url + "/sync")
    assert world.post(url + "/sync").json()["written"] == 0
    world.sheets.grid[5][7] = "Completed"
    world.sheets.grid.append(["r7", "Delhi", "50", "Male", "", "", "", "Completed"])
    assert world.post(url + "/sync").json() == {"responses": 7, "written": 2, "removed": 0}
    del world.sheets.grid[-1]
    assert world.post(url + "/sync").json() == {"responses": 6, "written": 0, "removed": 1}
    assert world.get(url + "/summary").json()["total"]["total"] == 5


def test_more_rows_than_one_request(world):
    world.sheets.grid += [[f"x{i}", "Pune", "40", "Male", "", "", "", "Completed"] for i in range(700)]
    world.sheets.row_count = len(world.sheets.grid)
    url = make(world)
    assert world.post(url + "/sync").json()["responses"] == 706
    assert len(read_csv(world.get(url + "/download"))) == 707


def test_header_only_sheet_shows_zero(world):
    world.sheets.grid = [HEADER]
    url = make(world)
    assert world.post(url + "/sync").json()["responses"] == 0
    assert world.get(url + "/summary").json()["total"]["total"] == 0


@pytest.mark.parametrize("grid", [[HEADER], []])
def test_emptied_sheet_keeps_the_copy(world, grid):
    url = make(world)
    world.post(url + "/sync")
    world.sheets.grid = grid
    r = world.post(url + "/sync")
    assert r.status_code == 400 and "kept" in r.json()["detail"]
    assert world.get(url + "/summary").json()["responses"] == 6


def test_download_is_the_full_data(world):
    url = make(world)
    world.post(url + "/sync")
    r = world.get(url + "/download")
    assert read_csv(r) == [HEADER] + DATA
    assert "RBB%20%28Wave8%29%20-%20all%20data.csv" in r.headers["content-disposition"]
    assert [x[0] for x in read_csv(world.get(url + "/download?completed=true"))] == ["rid", "r1", "r2", "r3", "r4"]


def test_clear_errors(world):
    url = make(world)
    world.sheets.error = Answer({"error": {"message": "The caller does not have permission"}}, 403)
    assert "Share it with torpedo@example.iam" in world.post(url + "/sync").json()["detail"]
    world.sheets.error = Answer({"error": {"message": "Google Sheets API has not been used in project 1 before"}}, 403)
    assert "switched off" in world.post(url + "/sync").json()["detail"]
    assert "switched off" in world.get("/api/survey-dashboards").json()["dashboards"][0]["lastError"]
    world.sheets.error = None
    world.put(url, json={"columns": {"city": "QX9."}})
    assert 'No column starts with "QX9."' in world.post(url + "/sync").json()["detail"]
    assert world.post("/api/survey-dashboards", json={"name": "x", "sheetLink": "hello"}).status_code == 400


def test_age_groups_can_change(world):
    url = make(world, ageBands="18-30, 31+")
    world.post(url + "/sync")
    assert world.get(url + "/summary").json()["total"]["age"] == {"18-30": 3, S.NO_ANSWER: 1}
    for bad in ("18-24, 20-30", "abc", "30-20"):
        assert world.put(url, json={"ageBands": bad}).status_code == 400


def test_upload_instead_of_sheet(world):
    url = make(world, sheetLink="")
    buf = io.StringIO()
    csv.writer(buf).writerows([HEADER] + DATA)
    r = world.post(url + "/upload", files={"file": ("w8.csv", buf.getvalue().encode("utf-8-sig"))})
    assert r.json()["responses"] == 6
    from openpyxl import Workbook
    wb = Workbook()
    for row in [HEADER] + [[r[0], r[1], int(r[2])] + r[3:] for r in DATA[:3]]:
        wb.active.append(row)
    out = io.BytesIO()
    wb.save(out)
    r = world.post(url + "/upload", files={"file": ("w8.xlsx", out.getvalue())})
    assert r.json()["responses"] == 3
    assert world.get(url + "/summary").json()["total"]["age"] == {"18-24": 2, "25-34": 1}
    assert world.post(url + "/upload", files={"file": ("w8.pdf", b"x")}).status_code == 400


def test_client_sees_counts_only(world):
    url = make(world)
    world.post(url + "/sync")
    access = world.post(url + "/client-access").json()
    view = "/api/quota-view/" + access["clientPath"].split("/")[-1]
    r = world.post(view, json={"passcode": access["passcode"]})
    assert set(r.json()) == {"name", "genders", "ages", "total", "cities", "updatedAt"}
    assert r.json()["total"]["total"] == 4 and "1.1.1.1" not in r.text
    for body in ({"passcode": "wrong"}, {}, {"passcode": None}):
        assert world.post(view, json=body).status_code == 401
    assert world.post("/api/quota-view/unknown", json={"passcode": access["passcode"]}).status_code == 401
    listed = world.get("/api/survey-dashboards").text
    assert access["passcode"] not in listed and "hash" not in listed
    again = world.post(url + "/client-access").json()  # a new pair replaces the old one
    assert world.post(view, json={"passcode": access["passcode"]}).status_code == 401
    world.delete(url + "/client-access")
    closed = "/api/quota-view/" + again["clientPath"].split("/")[-1]
    assert world.post(closed, json={"passcode": again["passcode"]}).status_code == 401


def test_team_endpoints_need_a_login(world):
    url = make(world)
    world.app_.dependency_overrides.clear()
    for method, path in (("get", "/api/survey-dashboards"), ("get", url + "/summary"), ("get", url + "/download"),
                         ("post", url + "/sync"), ("post", url + "/client-access"), ("delete", url)):
        assert getattr(world, method)(path).status_code == 401, path
    assert auth_guard.is_public("/api/quota-view/abc")
    assert not auth_guard.is_public("/api/survey-dashboards")


def test_delete_removes_the_responses(world):
    url = make(world)
    world.post(url + "/sync")
    world.delete(url)
    assert S.rows().docs == [] and world.get(url + "/summary").status_code == 404


def test_scheduled_sync_survives_a_failing_sheet(world):
    make(world, tab="Nope")
    good = make(world)
    make(world, autoSync=False)
    make(world, sheetLink="")
    assert S.sync_all() == {"synced": 1, "failed": 1}
    assert world.get(good + "/summary").json()["responses"] == 6
