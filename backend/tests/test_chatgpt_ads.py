"""ChatGPT Ads results from OpenAI's Ads API (services/chatgpt_ads.py)."""
import json
from datetime import datetime

import pytest

from marketing import credentials
from services import chatgpt_ads, panel_ads

NOW = datetime(2026, 12, 12, 20, 0)      # already 13 Dec in India
ACCOUNT = {"id": "adacct_1", "timezone": "Asia/Kolkata", "currency_code": "INR"}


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
        self.body, self.status_code, self.text = body, status, str(body)

    def json(self):
        return self.body


@pytest.fixture
def db(monkeypatch):
    cred, ads = Col({"_id": "chatgpt_ads", "secrets": {"api_key": "enc"}}), Col()
    monkeypatch.setattr(credentials, "secrets", lambda p, gd=None: {"api_key": "KEY123", "settings": {}})
    return (lambda name: {credentials.COLLECTION: cred, panel_ads.COLLECTION: ads}), cred, ads


def day(date, **k):
    return {"id": date, "campaign_id": "cmpn_1", "campaign_name": "India", "readable_time": date, "impressions": 211, "clicks": 5, "spend": 0.02, **k}


def test_reads_every_page_and_stores_campaign_days(db):
    gd, cred, ads = db
    asked = []

    def get(url, params, headers, timeout):
        asked.append((url, params, headers))
        if url.endswith("/ad_account"):
            return Res(ACCOUNT)
        if "after" not in params:
            return Res({"data": [day("2026-12-11")], "has_more": True, "last_id": "p1"})
        return Res({"data": [day("2026-12-12", spend=None), day("2026-12-13", impressions=0, clicks=0, spend=0)], "has_more": False})
    assert chatgpt_ads.run(gd, get=get, now=NOW) == {"rows": 2}
    row = ads.rows[("chatgpt", "cmpn_1", "2026-12-11")]
    assert (row["impressions"], row["clicks"], row["spend"], row["currency"], row["importedAt"]) == (211, 5, 0.02, "INR", NOW)
    assert ads.rows[("chatgpt", "cmpn_1", "2026-12-12")]["spend"] == 0       # spend not final yet
    url, params, headers = asked[1]
    assert url == "https://api.ads.openai.com/v1/ad_account/insights" and headers["Authorization"] == "Bearer KEY123"
    assert (params["aggregation_level"], params["time_granularity"]) == ("campaign", "daily")
    assert json.loads(params["time_ranges[]"]) == {"type": "date_range", "since": "2026-11-30", "until": "2026-12-13"}
    assert asked[2][1]["after"] == "p1" and cred.updates[-1]["last_error"] is None


def test_a_refused_key_is_reported_without_showing_it(db):
    gd, cred, ads = db
    assert "refused the key" in chatgpt_ads.run(gd, get=lambda *a, **k: Res({}, 401), now=NOW)["error"]
    r = chatgpt_ads.run(gd, get=lambda *a, **k: Res("bad KEY123", 500), now=NOW)
    assert "HTTP 500" in r["error"] and "KEY123" not in str(r) + str(cred.updates) and not ads.rows
    assert "HTTP 500" in cred.updates[-1]["last_error"]


def test_skips_without_a_key(db):
    gd, cred, _ = db
    cred.doc = None
    assert "skipped" in chatgpt_ads.run(gd, get=lambda *a, **k: pytest.fail("no call expected"), now=NOW)


def test_each_channel_says_when_it_was_loaded():
    rows = [{"platform": p, "date": "2026-12-11", "currency": "INR", "clicks": 1, "importedAt": at} for p, at in (("quora", datetime(2026, 12, 11)), ("chatgpt", NOW), ("chatgpt", datetime(2026, 12, 1)))]
    by = {c["name"]: c["importedAt"] for c in panel_ads.summarise(rows, {"INR": 1.0})["channels"]}
    assert by == {"Quora": "2026-12-11T00:00:00Z", "ChatGPT": "2026-12-12T20:00:00Z"}
