"""Content scores: per-page score from Search Console / GA4 / tracker / crawl, history, markets, index watch."""
from datetime import datetime, timedelta

from marketing import content_score as C
from tests._fakemongo import FakeDB

NOW = datetime(2026, 12, 20, 3, 0)
DOM = "cogentixresearch.com"


def world():
    d = {"email_automation": FakeDB(), "marketing_db": FakeDB()}
    return d, (lambda n: d[n])


def seed(ea, days=5):
    ea["seo_audits"].insert_one({"site": DOM, "started_at": NOW - timedelta(days=1), "page_rows": [
        {"url": f"https://{DOM}/", "status": 200}, {"url": f"https://{DOM}/panel.html", "status": 200},
        {"url": f"https://{DOM}/old.html", "status": 200}]})
    for i in range(1, days + 1):
        day = (NOW - timedelta(days=i)).strftime("%Y-%m-%d")
        ea["gsc_pages_daily"].insert_one({"date": day, "page": f"https://{DOM}/", "impressions": 400, "clicks": 40, "position": 2.0})
        ea["gsc_pages_daily"].insert_one({"date": day, "page": f"https://www.{DOM}/panel.html", "impressions": 100, "clicks": 0, "position": 14.0})
        ea["gsc_queries_daily"].insert_one({"date": day, "page": f"https://{DOM}/panel.html", "country": "gbr", "impressions": 60, "clicks": 0})
        ea["gsc_queries_daily"].insert_one({"date": day, "page": f"https://{DOM}/panel.html", "country": "ind", "impressions": 40, "clicks": 0})
    for _ in range(30):
        ea["web_events"].insert_one({"host": DOM, "path": "/", "type": "page_view", "at": NOW - timedelta(days=2)})
    ea["web_events"].insert_one({"host": DOM, "path": "/", "type": "form_submit", "at": NOW - timedelta(days=2)})
    ea["web_events"].insert_one({"host": DOM, "path": "/panel.html", "type": "page_view", "at": NOW - timedelta(days=2)})
    ea["seo_issues"].insert_one({"site": DOM, "status": "open", "url": f"https://{DOM}/old.html", "code": "meta_missing"})


def test_markets_and_url_keys():
    assert C.market_of("are") == "middle_east" and C.market_of("deu") == "europe" and C.market_of("bra") == "other"
    assert C.url_key("https://www.x.com/a/index.html?q=1") == "x.com/a" == C.url_key("https://x.com/a/")


def test_scores_rank_pages_and_rescale_for_missing_sources():
    d, gd = world()
    seed(d["email_automation"])
    s = C.score_pages(C.gather(gd, DOM, NOW))
    home, panel, old = s[f"{DOM}/"], s[f"{DOM}/panel.html"], s[f"{DOM}/old.html"]
    assert home["score"] > panel["score"] > old["score"]
    assert home["raw"]["impressions"] == 2000 and home["raw"]["position"] == 2.0
    assert panel["parts"]["ctr"] == 0 and panel["markets"]["uk"]["impressions"] == 300
    assert old["raw"]["issues"] == 1
    # no URL Inspection data: health counts out of 7, so the home page is only held back by its CTR
    # (10% at position 2 against the usual 15%): 96, not 100
    assert home["score"] == 96 and home["parts"]["ctr"] < 10


def test_run_stores_history_and_latest_shows_change():
    d, gd = world()
    ea = d["email_automation"]
    seed(ea)
    C.run_site(gd, DOM, NOW - timedelta(days=7), notify=lambda urls: None)
    ea["gsc_pages_daily"].insert_one({"date": (NOW - timedelta(days=1)).strftime("%Y-%m-%d"), "page": f"https://{DOM}/panel.html",
                                      "impressions": 900, "clicks": 60, "position": 4.0})
    rep = C.run_site(gd, DOM, NOW, notify=lambda urls: None)
    assert rep["pages"] == 3 and rep["markets"]["uk"]["impressions"] == 300
    lat = C.latest(gd, DOM)
    panel = next(p for p in lat["pages"] if p["key"] == f"{DOM}/panel.html")
    assert panel["change_7d"] > 0 and len(lat["trend"]) == 2
    assert [h["score"] for h in C.history(gd, DOM, f"{DOM}/panel.html", days=3650)][-1] == panel["score"]


def test_rewrite_candidates_are_weak_pages_with_impressions():
    d, gd = world()
    seed(d["email_automation"])
    C.run_site(gd, DOM, NOW, notify=lambda urls: None)
    cands = C.rewrite_candidates(gd, DOM)
    assert [c["url"] for c in cands] == [f"https://www.{DOM}/panel.html"] or [c["url"] for c in cands] == [f"https://{DOM}/panel.html"]
    assert cands[0]["top_market"] == "uk" and cands[0]["weakest"] in ("ctr", "ranking", "engagement", "conversion")


def test_index_watch_renotifies_then_flags_or_confirms():
    d, gd = world()
    ea = d["email_automation"]
    deployed = NOW - timedelta(days=4)
    ea["growth_proposals"].insert_one({"site": DOM, "status": "live", "deployed_at": deployed, "url": f"https://{DOM}/panel.html", "title": "Rewrite"})
    ea["growth_proposals"].insert_one({"site": DOM, "status": "live", "deployed_at": deployed, "url": f"https://{DOM}/llms.txt", "title": "x"})
    sent = []
    C.refresh_watch(gd, DOM, NOW)
    assert [w["key"] for w in ea["index_watch"].docs] == [f"{DOM}/panel.html"]      # text files are not watched
    assert C.check_watch(gd, DOM, NOW, notify=sent.append)["renotified"] == 1 and sent == [[f"https://{DOM}/panel.html"]]
    assert C.check_watch(gd, DOM, NOW, notify=sent.append)["renotified"] == 0      # only once
    # Google inspected it after the change and it passed: indexed
    ea["gsc_url_index"].insert_one({"url": f"https://{DOM}/panel.html", "verdict": "PASS", "updated_at": NOW - timedelta(days=1)})
    assert C.check_watch(gd, DOM, NOW, notify=sent.append)["indexed"] == 1
    # an old change never indexed is flagged after 14 days
    ea["growth_proposals"].insert_one({"site": DOM, "status": "live", "deployed_at": NOW - timedelta(days=13), "url": f"https://{DOM}/x.html", "title": "y"})
    C.refresh_watch(gd, DOM, NOW)
    assert C.check_watch(gd, DOM, NOW + timedelta(days=2), notify=sent.append)["not_indexed"] == 1
    assert C.watch_urls(gd) == []


def test_job_applications_are_not_enquiries():
    d, gd = world()
    ea = d["email_automation"]
    seed(ea)
    for _ in range(40):
        ea["web_events"].insert_one({"host": DOM, "path": "/careers.html", "type": "form_submit", "at": NOW - timedelta(days=1)})
    ea["web_events"].insert_one({"host": DOM, "path": "/careers.html", "type": "page_view", "at": NOW - timedelta(days=1)})
    s = C.score_pages(C.gather(gd, DOM, NOW))
    assert s[f"{DOM}/careers.html"]["raw"]["conversions"] is None and s[f"{DOM}/careers.html"]["raw"]["views"] == 1
    assert s[f"{DOM}/"]["raw"]["conversions"] == 1


def test_pages_new_in_the_latest_crawl_join_the_watch():
    d, gd = world()
    ea = d["email_automation"]
    rows = [{"url": f"https://{DOM}/", "status": 200}, {"url": f"https://{DOM}/panel.html", "status": 200}]
    ea["seo_audits"].insert_one({"site": DOM, "started_at": NOW - timedelta(days=8), "page_rows": rows})
    # one crawl only: nothing counts as new yet
    assert C.refresh_watch(gd, DOM, NOW - timedelta(days=7)) == []
    ea["seo_audits"].insert_one({"site": DOM, "started_at": NOW - timedelta(days=1), "page_rows": rows + [
        {"url": f"https://{DOM}/markets.html", "status": 200}, {"url": f"https://{DOM}/gone.html", "status": 404},
        {"url": f"https://{DOM}/sitemap.xml", "status": 200}]})
    # a later crawl that also has the page must not hide it (it is still new within the window)
    ea["seo_audits"].insert_one({"site": DOM, "started_at": NOW - timedelta(hours=1), "page_rows": rows + [
        {"url": f"https://{DOM}/markets.html", "status": 200}]})
    watched = C.refresh_watch(gd, DOM, NOW)
    assert [w["key"] for w in watched] == [f"{DOM}/markets.html"]
    assert watched[0]["why"] == "new page" and watched[0]["changed_at"] == NOW - timedelta(days=1)
