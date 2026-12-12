"""Ad results for Panel > Overview from each platform's own API (services/panel_ads_sync.py)."""
import json
from datetime import datetime

import pytest
from fastapi import HTTPException

from marketing import credentials
from services import panel_ads, panel_ads_sync as sync, reddit_ads

NOW = datetime(2026, 12, 12, 20, 5)      # already 13 Dec in India

CRED = {
    "chatgpt_ads": {"api_key": "KEYgpt", "settings": {}},
    "reddit_ads": {"refresh_token": "KEYold", "client_secret": "KEYsecret", "settings": {"client_id": "app1"}},
    "meta": {"system_user_token": "KEYmeta", "settings": {"ad_account_ids": {"SFW": "77"}}},
    "google_ads": {"service_account_json": '{"type": "service_account"}', "settings": {"customer_ids": "123-456-7890"}},
}


class Col:
    def __init__(self):
        self.docs, self.rows, self.updates, self.known = {}, {}, {}, []

    def find_one(self, q, *a, **k):
        return self.docs.get(q["_id"])

    def replace_one(self, q, row, upsert=False):
        self.rows[tuple(q.values())] = row

    def update_one(self, q, upd, **k):
        self.updates[q["_id"]] = upd["$set"]

    def distinct(self, field, q):
        return self.known


class Res:
    def __init__(self, body, status=200):
        self.body, self.status_code, self.text = body, status, str(body)

    def json(self):
        return self.body


class Http:
    """Answers by the first address that matches; keeps what was asked."""
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def _go(self, url, **k):
        self.asked.append((url, k))
        for part, answer in self.answers:
            if part in url:
                return answer(url, k) if callable(answer) else Res(answer)
        pytest.fail(f"unexpected call {url}")

    def get(self, url, **k):
        return self._go(url, **k)

    def post(self, url, **k):
        return self._go(url, **k)


@pytest.fixture
def db(monkeypatch):
    cred, ads = Col(), Col()
    monkeypatch.setattr(credentials, "secrets", lambda p, gd=None: CRED[p])
    gd = lambda name: {credentials.COLLECTION: cred, panel_ads.COLLECTION: ads}

    def use(*names):
        cred.docs = {n: {"_id": n, "secrets": {k: "enc" for k in CRED[n] if k != "settings"}} for n in names}
    return gd, cred, ads, use


def gpt_day(date, **k):
    return {"campaign_id": "cmpn_1", "campaign_name": "India", "readable_time": date, "impressions": 211, "clicks": 5, "spend": 0.02, **k}


def test_chatgpt_reads_every_page(db):
    gd, cred, ads, use = db
    use("chatgpt_ads")
    pages = lambda url, k: Res({"data": [gpt_day("2026-12-12", spend=None), gpt_day("2026-12-13", impressions=0, clicks=0, spend=0)], "has_more": False}
                               if "after" in k["params"] else {"data": [gpt_day("2026-12-11")], "has_more": True, "last_id": "p1"})
    http = Http([("/insights", pages), ("/ad_account", {"timezone": "Asia/Kolkata", "currency_code": "INR"})])
    assert sync.run(gd, http=http, now=NOW) == {"chatgpt_ads": 2}
    row = ads.rows[("chatgpt", "cmpn_1", "2026-12-11")]
    assert (row["impressions"], row["clicks"], row["spend"], row["currency"], row["importedAt"]) == (211, 5, 0.02, "INR", NOW)
    assert json.loads(http.asked[1][1]["params"]["time_ranges[]"]) == {"type": "date_range", "since": "2026-11-30", "until": "2026-12-13"}
    assert http.asked[2][1]["params"]["after"] == "p1" and cred.updates["chatgpt_ads"]["last_error"] is None


def test_reddit_converts_spend_and_keeps_a_replaced_token(db, monkeypatch):
    gd, cred, ads, use = db
    use("reddit_ads")
    saved = []
    monkeypatch.setattr(credentials, "save", lambda p, **k: saved.append((p, k["secrets"])))
    page2 = f"{reddit_ads.API}/ad_accounts/x/reports?page.token=2"
    metric = lambda day: {"campaign_id": "9", "date": f"{day}T00:00:00Z", "impressions": 8411, "clicks": 200, "spend": 9748200}
    http = Http([("access_token", {"access_token": "AT", "refresh_token": "KEYnew"}),
                 ("page.token=2", {"data": {"metrics": [metric("2026-12-02")]}}),
                 ("/reports", {"data": {"metrics": [metric("2026-12-01")]}, "pagination": {"next_url": page2}}),
                 ("/campaigns", {"data": [{"id": "9", "name": "India Panel"}]}), ("/ad_accounts/", {"data": {"currency": "USD"}})])
    assert sync.run(gd, http=http, now=NOW) == {"reddit_ads": 2}
    row = ads.rows[("reddit", "9", "2026-12-01")]
    assert (row["spend"], row["currency"], row["campaign"]) == (9.7482, "USD", "India Panel")
    assert saved == [("reddit_ads", {"refresh_token": "KEYnew"})]
    asked = next(k for u, k in http.asked if u.endswith("/reports"))
    assert asked["json"]["data"]["starts_at"] == "2026-11-29T00:00:00Z" and asked["json"]["data"]["ends_at"] == "2026-12-12T20:00:00Z"
    assert asked["headers"]["Authorization"] == "Bearer AT" and reddit_ads.ACCOUNT in http.asked[1][0]


def test_reddit_token_is_not_sent_to_another_site():
    with pytest.raises(RuntimeError, match="another site"):
        reddit_ads._pages(lambda u: {"pagination": {"next_url": "https://evil.example/api/v3"}}, reddit_ads.API)


def test_facebook_keeps_only_campaigns_that_open_the_panel(db):
    gd, cred, ads, use = db
    use("meta")
    ads.known = ["3"]
    day = lambda cid: {"campaign_id": cid, "campaign_name": cid, "account_currency": "INR", "date_start": "2026-12-11", "impressions": "10", "inline_link_clicks": "2", "spend": "3.5"}
    http = Http([("/insights", {"data": [day("1"), day("2"), day("3")]}),
                 ("/ads", {"data": [{"campaign_id": "1", "creative": {"object_story_spec": {"link_data": {"link": "https://surveyfieldwork.com/in/"}}}},
                                    {"campaign_id": "2", "creative": {"link_url": "https://api.whatsapp.com/send"}}]})])
    assert sync.run(gd, http=http, now=NOW) == {"meta": 2}
    assert {k[1] for k in ads.rows} == {"1", "3"} and ads.rows[("meta", "1", "2026-12-11")]["clicks"] == 2
    assert "act_77/insights" in http.asked[0][0]


def test_google_keeps_only_campaigns_that_open_the_panel(db, monkeypatch):
    from marketing import google_ads
    monkeypatch.setattr(google_ads, "service_token", lambda info: ("AT", datetime(2099, 1, 1)))
    gd, cred, ads, use = db
    use("google_ads")

    def search(url, k):
        q = k["json"]["query"]
        if "FROM ad_group_ad" in q:
            return Res([{"results": [{"campaign": {"id": "1"}, "adGroupAd": {"ad": {"finalUrls": ["https://surveyfieldwork.com/join"]}}}]}])
        if "FROM asset_group" in q:
            return Res([{"results": [{"campaign": {"id": "2"}, "assetGroup": {"finalUrls": ["https://cogentixresearch.com/"]}}]}])
        return Res([{"results": [{"campaign": {"id": c, "name": c}, "customer": {"currencyCode": "INR"}, "segments": {"date": "2026-12-11"},
                                  "metrics": {"impressions": "100", "clicks": "4", "costMicros": "12500000"}} for c in ("1", "2")]}])
    http = Http([("customers/1234567890/", search)])
    assert sync.run(gd, http=http, now=NOW) == {"google_ads": 1}
    assert ads.rows[("google", "1", "2026-12-11")]["spend"] == 12.5


def test_one_failure_keeps_the_rest_and_hides_secrets(db):
    gd, cred, ads, use = db
    use("chatgpt_ads", "meta")

    def meta_down(url, k):
        raise ConnectionError(f"{url}?access_token=KEYmeta")
    http = Http([("graph.facebook.com", meta_down), ("/insights", {"data": [gpt_day("2026-12-11")]}), ("/ad_account", {"currency_code": "INR"})])
    rep = sync.run(gd, http=http, now=NOW)
    assert rep["chatgpt_ads"] == 1 and "access_token=***" in rep["meta"]
    assert "KEY" not in str(rep) + str(cred.updates) and "Panel ad results" in cred.updates["meta"]["last_error"]
    refused = sync.run(gd, http=Http([("", lambda u, k: Res({}, 401))]), now=NOW)
    assert "refused the key" in refused["chatgpt_ads"]


def test_platforms_without_full_access_are_left_alone(db):
    gd, cred, ads, use = db
    use("reddit_ads")
    cred.docs["reddit_ads"]["secrets"].pop("refresh_token")       # app entered, Connect not pressed yet
    assert sync.run(gd, http=Http([]), now=NOW) == {}


def test_every_platform_is_listed_and_says_when_it_was_loaded():
    rows = [{"platform": p, "date": "2026-12-11", "currency": "INR", "clicks": 1, "importedAt": at}
            for p, at in (("quora", datetime(2026, 12, 11)), ("chatgpt", NOW), ("chatgpt", datetime(2026, 12, 1)))]

    class Stored(Col):
        find = lambda self, *a: rows
        find_one = lambda self, *a, **k: {"importedAt": NOW}
    by = {c["name"]: c for c in panel_ads.load({panel_ads.COLLECTION: Stored()}, 30, {"INR": 1.0}, NOW)["channels"]}
    assert set(by) == {"Quora", "Reddit", "Facebook", "ChatGPT", "Google"}
    assert by["Quora"]["importedAt"] == "2026-12-11T00:00:00Z" and by["ChatGPT"]["importedAt"] == "2026-12-12T20:05:00Z"
    assert by["Google"] == {"name": "Google", "impressions": 0, "clicks": 0, "spendInr": 0.0, "dataTo": "", "importedAt": None}


def test_connect_reddit_uses_the_link_once(monkeypatch):
    from routers import marketing_integrations as page

    class Cred:
        doc, marks = {}, []

        def update_one(self, q, upd, **k):
            self.doc = upd["$set"]["connect"]

        def find_one_and_update(self, q, upd):
            hit = self.doc and self.doc["state"] == q["connect.state"] and self.doc["at"] >= q["connect.at"]["$gte"]
            was, self.doc = self.doc, (None if hit else self.doc)
            return {"connect": was} if hit else None
    col, saved, errors = Cred(), [], []
    monkeypatch.setattr(page.credentials, "_col", lambda gd=None: col)
    monkeypatch.setattr(page.credentials, "secrets", lambda p, gd=None: CRED["reddit_ads"])
    monkeypatch.setattr(page.credentials, "save", lambda p, **k: saved.append((k["secrets"], k["actor"])))
    monkeypatch.setattr(page.credentials, "mark", lambda p, **k: errors.append(k["error"]))
    monkeypatch.setattr(page.reddit_ads, "token", lambda cred, http, **k: {"refresh_token": "RT"})
    url = page.connect_reddit(user="owner")["url"]
    assert "scope=adsread" in url and "duration=permanent" in url and "KEY" not in url
    state = url.split("state=")[1].split("&")[0]
    assert state not in str(col.doc)
    with pytest.raises(HTTPException):
        page.reddit_callback(state="guess", code="c", error="")
    assert page.reddit_callback(state=state, code="c", error="").status_code == 303
    assert saved == [({"refresh_token": "RT"}, "owner")] and not errors
    with pytest.raises(HTTPException):
        page.reddit_callback(state=state, code="c", error="")
