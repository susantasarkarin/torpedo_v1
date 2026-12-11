"""Daily ad results for the Panel journey chart from the Supermetrics API (services/panel_ads_sync.py)."""
from datetime import datetime, timedelta

import pytest

from marketing import credentials
from services import panel_ads_sync as sync

NOW = datetime(2026, 12, 12, 1, 20)


class Col:
    def __init__(self, doc=None):
        self.doc, self.rows, self.updates = doc, {}, []

    def find_one(self, q, *a, **k):
        return self.doc

    def replace_one(self, q, row, upsert=False):
        self.rows[tuple(q.values())] = row

    def update_one(self, q, upd, **k):
        self.updates.append(upd["$set"])


class Res:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return self.body


def ok(rows):
    return Res({"meta": {"status_code": "SUCCESS"}, "data": rows})


@pytest.fixture
def db(monkeypatch):
    cred, ads = Col({"_id": "supermetrics", "secrets": {"api_key": "enc"}}), Col()
    monkeypatch.setattr(credentials, "secrets", lambda p, gd=None: {"api_key": "KEY123", "settings": {}})
    gd = lambda name: {credentials.COLLECTION: cred, "panel_ad_metrics": ads}
    return gd, cred, ads


DATA = {
    "QA": [["Date", "Currency", "ID", "Name", "Impressions", "Clicks", "Cost"],
           ["2026-12-11", "INR", "1", "India", "100", "5", "50.5"], ["2026-12-10", "INR", "2", "USA", "0", "0", "0"]],
    "FA": [["2026-12-11", "INR", "9", "Traffic", "https://surveyfieldwork.com/in/", "10", "2", "3"],
           ["2026-12-11", "INR", "9", "Traffic", "https://surveyfieldwork.com/us/", "20", None, "1"],
           ["2026-12-11", "INR", "8", "Rent", "https://api.whatsapp.com/send", "999", "9", "9"]],
    "RDA": [], "CGPTA": [["2026-12-11", "INR", "c", "India", "7", "1", "2"]],
}


def test_refresh_stores_panel_ads_only(db):
    gd, cred, ads = db
    sent = []
    rep = sync.run(gd, now=NOW, post=lambda url, json, headers, timeout: sent.append((json, headers)) or ok(DATA[json["ds_id"]]))
    assert rep == {"rows": {"quora": 1, "meta": 1, "reddit": 0, "chatgpt": 1}, "errors": []}
    assert ads.rows[("quora", "1", "2026-12-11")]["spend"] == 50.5
    fb = ads.rows[("meta", "9", "2026-12-11")]
    assert (fb["impressions"], fb["clicks"], fb["spend"]) == (30, 2, 4)      # destinations added up; WhatsApp ad left out
    body, headers = sent[0]
    assert (body["start_date"], body["end_date"]) == ("2026-11-29", "2026-12-12") and headers["Authorization"] == "Bearer KEY123"
    assert cred.updates[-1]["last_error"] is None


def test_one_platform_failing_keeps_the_rest_and_hides_the_key(db):
    gd, cred, ads = db

    def post(url, json, headers, timeout):
        if json["ds_id"] == "QA":
            return Res({"error": {"code": "UNAUTHORIZED", "message": "bad key KEY123"}}, 401)
        if json["ds_id"] == "RDA":
            return Res({"meta": {"status_code": "RUNNING"}, "data": []})
        return ok(DATA[json["ds_id"]])
    rep = sync.run(gd, now=NOW, post=post)
    assert set(rep["rows"]) == {"meta", "chatgpt"} and len(rep["errors"]) == 2
    assert "KEY123" not in str(rep) and "KEY123" not in str(cred.updates)


def test_skips_without_a_key_or_when_done_today(db):
    gd, cred, ads = db
    boom = lambda *a, **k: pytest.fail("no call expected")
    cred.doc = {"_id": "supermetrics", "secrets": {"api_key": "enc"}, "last_ok_at": NOW - timedelta(hours=3)}
    assert "skipped" in sync.run(gd, now=NOW, post=boom)
    cred.doc = None
    assert "skipped" in sync.run(gd, now=NOW, post=boom)
