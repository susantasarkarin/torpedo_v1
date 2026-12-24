"""Content scores (owner, 2026-12-19): one 0-100 score per page per day, its history, and the index check.

The daily loop, in scheduler order (IST):
  07:00  google_data.run      Search Console (pages, queries x country), GA4 landing pages, URL Inspection
                              of every page on the index watch list
  08:30  content_score.run    THIS MODULE: score every page, store today's snapshot (history), refresh the
                              index watch list, re-notify search engines for pages Google has not indexed
  09:30  growth.run_all       weakest pages with real impressions -> rewrite / rearrange proposals
  10:15  demand.run_all       topics nobody on the site answers -> new articles
  owner approves -> deploy -> the changed URL joins the watch list -> the next day starts at 07:00 again

Score (each part only counts when its data exists; the total is rescaled to 100 over the parts present):
  visibility  25  Google impressions, log scale against the site's best page
  ranking     20  average position: 20 at position <= 3, falling to 0 at 50
  ctr         10  clicks / impressions against the usual CTR for that position
  engagement  20  page views (Torpedo website tracker) + GA4 engaged sessions, log scale against the best page
  conversion  10  form submits, WhatsApp and email clicks (tracker) + GA4 key events
  health      15  indexed (URL Inspection PASS) 8, no open crawl issue 7 (-2 per issue)

Markets (owner: every site is for customers in India, the US, the UK, the Middle East and Europe):
Search Console countries are grouped into those five markets plus "other", per page and per site.

Indexing: Google has no API that forces a normal page into the index (the Indexing API is only for job
postings and live videos). What we can do, and do: sitemap resubmit + IndexNow straight after a change,
URL Inspection every day while the page is on the watch list, one more resubmit after 3 days, and a flag
for the owner after 14 days ("Request indexing" in Search Console is a manual button).
"""
import logging
import math
import re
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from marketing import schema
from marketing.schema import utcnow

logger = logging.getLogger(__name__)

WINDOW_DAYS = 28
WEIGHTS = {"visibility": 25, "ranking": 20, "ctr": 10, "engagement": 20, "conversion": 10, "health": 15}
# usual organic CTR by position (rounded industry curves); used only as a yardstick
EXPECTED_CTR = [(1, 0.28), (2, 0.15), (3, 0.10), (5, 0.06), (10, 0.03), (20, 0.01), (999, 0.005)]
CONVERSION_EVENTS = ("form_submit", "whatsapp_click", "email_click")
# Forms that are not client enquiries: job applications (careers.html had 51 of them on 2026-12-19, mostly
# job seekers sent by ChatGPT) and panel sign-ups. They never count as conversions.
NOT_ENQUIRY_PATH = re.compile(r"career|/jobs?\b|join-panel|/join\b", re.I)
WATCH_DAYS = 14
RENOTIFY_AFTER_DAYS = 3

# Search Console country codes (ISO 3166 alpha-3, lower case) -> the owner's markets
MARKETS = {
    "india": {"ind"},
    "us": {"usa"},
    "uk": {"gbr"},
    "middle_east": {"are", "sau", "qat", "kwt", "bhr", "omn", "isr", "jor", "egy", "lbn", "tur"},
    "europe": {"deu", "fra", "nld", "bel", "lux", "irl", "esp", "prt", "ita", "che", "aut", "swe", "nor", "dnk",
               "fin", "isl", "pol", "cze", "hun", "grc", "rou", "bgr", "hrv", "svn", "svk", "est", "lva", "ltu"},
}
_COUNTRY_MARKET = {c: m for m, cs in MARKETS.items() for c in cs}


def market_of(country: Optional[str]) -> str:
    return _COUNTRY_MARKET.get((country or "").lower(), "other")


def url_key(u: str) -> str:
    """https://www.x.com/a/index.html?q=1 -> x.com/a"""
    p = urlparse(u or "")
    path = re.sub(r"/index\.html?$", "/", p.path or "/")
    return (p.hostname or "").removeprefix("www.") + (path.rstrip("/") or "/")


def expected_ctr(pos: float) -> float:
    for limit, ctr in EXPECTED_CTR:
        if pos <= limit:
            return ctr
    return 0.005


def _log_share(v: float, best: float) -> float:
    return math.log10(1 + v) / math.log10(1 + best) if best > 0 else 0.0


# ---------------------------------------------------------------------------
# Gather
# ---------------------------------------------------------------------------

def site_pages(gd: Callable, domain: str) -> Dict[str, str]:
    """url_key -> canonical URL for every page we know: latest crawl, blog posts, Search Console pages."""
    ea = gd(schema.DB)
    out: Dict[str, str] = {}
    audits = list(ea["seo_audits"].find({"site": domain}, {"page_rows": 1, "started_at": 1}))
    audit = max(audits, key=lambda a: a.get("started_at") or 0, default={})
    for p in audit.get("page_rows") or []:
        if p.get("status") in (None, 200) and p.get("url"):
            out.setdefault(url_key(p["url"]), p["url"])
    try:
        for post in gd("marketing_db")["posts"].find({"published_url": {"$regex": re.escape(domain)}, "live": {"$ne": False}},
                                                    {"published_url": 1}):
            out.setdefault(url_key(post["published_url"]), post["published_url"])
    except Exception:
        pass
    return {k: v for k, v in out.items() if k.startswith(domain)}


def gather(gd: Callable, domain: str, now: datetime) -> Dict[str, Dict[str, Any]]:
    """Raw 28-day numbers per page (url_key). Missing sources leave their fields None."""
    ea = gd(schema.DB)
    since_d = (now - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
    since_t = now - timedelta(days=WINDOW_DAYS)
    pages = {k: {"url": u} for k, u in site_pages(gd, domain).items()}

    def row(u: str) -> Optional[Dict[str, Any]]:
        k = url_key(u)
        if not k.startswith(domain):
            return None
        return pages.setdefault(k, {"url": u})

    have = {"gsc": False, "ga4": False, "tracker": False, "inspect": False}
    for r in ea["gsc_pages_daily"].find({"date": {"$gte": since_d}, "page": {"$regex": re.escape(domain)}},
                                        {"page": 1, "impressions": 1, "clicks": 1, "position": 1}):
        p = row(r["page"])
        if p is None:
            continue
        have["gsc"] = True
        i = float(r.get("impressions") or 0)
        p["impressions"] = p.get("impressions", 0) + i
        p["clicks"] = p.get("clicks", 0) + float(r.get("clicks") or 0)
        p["_pos_x"] = p.get("_pos_x", 0) + float(r.get("position") or 0) * i
    markets: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for r in ea["gsc_queries_daily"].find({"date": {"$gte": since_d}, "page": {"$regex": re.escape(domain)}},
                                          {"page": 1, "country": 1, "impressions": 1, "clicks": 1}):
        p = row(r["page"])
        if p is None:
            continue
        m = market_of(r.get("country"))
        pm = p.setdefault("markets", {}).setdefault(m, {"impressions": 0.0, "clicks": 0.0})
        pm["impressions"] += float(r.get("impressions") or 0)
        pm["clicks"] += float(r.get("clicks") or 0)
        markets[m]["impressions"] += float(r.get("impressions") or 0)
        markets[m]["clicks"] += float(r.get("clicks") or 0)
    for r in ea["ga4_pages_daily"].find({"date": {"$gte": since_d}, "host": {"$regex": re.escape(domain)}}):
        p = row(f"https://{r.get('host')}{r.get('page') or '/'}")
        if p is None:
            continue
        have["ga4"] = True
        p["ga4_engaged"] = p.get("ga4_engaged", 0) + float(r.get("engagedSessions") or 0)
        p["ga4_key_events"] = p.get("ga4_key_events", 0) + float(r.get("keyEvents") or 0)
    tally: Dict[Tuple[str, str], int] = defaultdict(int)   # (path, views|conversions) -> count; a few thousand rows/site
    for r in ea["web_events"].find({"host": domain, "at": {"$gte": since_t}, "type": {"$in": ["page_view", *CONVERSION_EVENTS]}},
                                   {"path": 1, "type": 1}):
        path = r.get("path") or "/"
        if r["type"] != "page_view" and NOT_ENQUIRY_PATH.search(path):
            continue
        tally[(path, "views" if r["type"] == "page_view" else "conversions")] += 1
    for (path, key), n in tally.items():
        p = row(f"https://{domain}{path}")
        if p is None:
            continue
        have["tracker"] = True
        p[key] = p.get(key, 0) + n
    for r in ea["gsc_url_index"].find({"url": {"$regex": re.escape(domain)}}, {"url": 1, "verdict": 1, "coverage": 1}):
        p = row(r["url"])
        if p is not None:
            have["inspect"] = True
            p["index_verdict"] = r.get("verdict")
            p["index_coverage"] = r.get("coverage")
    issues = defaultdict(int)
    for i in ea["seo_issues"].find({"site": domain, "status": "open"}, {"url": 1}):
        issues[url_key(i.get("url") or "")] += 1
    for k, p in pages.items():
        p["issues"] = issues.get(k, 0)
        if p.get("impressions"):
            p["position"] = round(p.pop("_pos_x") / p["impressions"], 1)
        p.pop("_pos_x", None)
    return {"pages": pages, "have": have, "markets": {m: dict(v) for m, v in markets.items()}}


# ---------------------------------------------------------------------------
# Score
# ---------------------------------------------------------------------------

def score_pages(data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    pages, have = data["pages"], data["have"]
    best_impr = max((p.get("impressions") or 0 for p in pages.values()), default=0)
    best_eng = max(((p.get("views") or 0) + (p.get("ga4_engaged") or 0) for p in pages.values()), default=0)
    best_conv = max(((p.get("conversions") or 0) + (p.get("ga4_key_events") or 0) for p in pages.values()), default=0)
    out = {}
    for k, p in pages.items():
        parts: Dict[str, float] = {}
        if have["gsc"]:
            impr = p.get("impressions") or 0
            parts["visibility"] = WEIGHTS["visibility"] * _log_share(impr, best_impr)
            pos = p.get("position")
            parts["ranking"] = WEIGHTS["ranking"] * max(0.0, min(1.0, (50 - pos) / 47)) if pos else 0.0
            if impr >= 20 and pos:
                parts["ctr"] = WEIGHTS["ctr"] * min(1.0, ((p.get("clicks") or 0) / impr) / expected_ctr(pos))
            elif impr:
                parts["ctr"] = 0.0
        if have["tracker"] or have["ga4"]:
            parts["engagement"] = WEIGHTS["engagement"] * _log_share((p.get("views") or 0) + (p.get("ga4_engaged") or 0), best_eng)
            if best_conv:
                parts["conversion"] = WEIGHTS["conversion"] * _log_share(
                    (p.get("conversions") or 0) + (p.get("ga4_key_events") or 0), best_conv)
        health_max = 7 + (8 if have["inspect"] else 0)
        health = max(0, 7 - 2 * p.get("issues", 0))
        if have["inspect"]:
            health += {"PASS": 8, "NEUTRAL": 3}.get(p.get("index_verdict"), 0)
        parts["health"] = WEIGHTS["health"] * health / 15
        possible = sum(WEIGHTS[n] for n in parts if n != "health") + WEIGHTS["health"] * health_max / 15
        score = round(100 * sum(parts.values()) / possible) if possible else 0
        out[k] = {"url": p["url"], "score": score, "parts": {n: round(v, 1) for n, v in parts.items()},
                  "raw": {f: p.get(f) for f in ("impressions", "clicks", "position", "views", "conversions", "ga4_engaged",
                                               "ga4_key_events", "index_verdict", "index_coverage", "issues")},
                  "markets": p.get("markets") or {}}
    return out


# ---------------------------------------------------------------------------
# Index watch
# ---------------------------------------------------------------------------

def new_crawl_pages(ea, domain: str, since: datetime) -> List[tuple]:
    """Pages the latest crawl found that no earlier crawl had (hand-built pages, not just posts)."""
    audits = sorted(ea["seo_audits"].find({"site": domain}, {"page_rows.url": 1, "page_rows.status": 1, "started_at": 1}),
                    key=lambda a: a.get("started_at") or datetime.min, reverse=True)
    if len(audits) < 2 or not audits[0].get("started_at") or audits[0]["started_at"] < since:
        return []      # one crawl only: nothing to compare against, so nothing counts as new
    old = {url_key(p["url"]) for a in audits[1:] for p in a.get("page_rows") or [] if p.get("url")}
    return [(p["url"], audits[0]["started_at"], "new page")
            for p in audits[0].get("page_rows") or []
            if p.get("url") and p.get("status") in (None, 200) and url_key(p["url"]) not in old
            and not p["url"].endswith((".txt", ".xml"))]


def refresh_watch(gd: Callable, domain: str, now: datetime) -> List[Dict[str, Any]]:
    """Pages changed or published in the last WATCH_DAYS days join the watch list (deployed proposals, new posts)."""
    ea = gd(schema.DB)
    col = ea["index_watch"]
    since = now - timedelta(days=WATCH_DAYS)
    added = []
    for p in ea["growth_proposals"].find({"site": domain, "status": "live", "deployed_at": {"$gte": since}}, {"url": 1, "deployed_at": 1, "title": 1}):
        if p.get("url") and not p["url"].endswith((".txt", ".xml")):
            added.append((p["url"], p["deployed_at"], f"changed: {p.get('title') or ''}"[:120]))
    try:
        for post in gd("marketing_db")["posts"].find({"published_url": {"$regex": re.escape(domain)}, "discovered_at": {"$gte": since}},
                                                    {"published_url": 1, "discovered_at": 1, "title": 1}):
            added.append((post["published_url"], post["discovered_at"], f"new post: {post.get('title') or ''}"[:120]))
    except Exception:
        pass
    added += new_crawl_pages(ea, domain, since)
    for url, at, why in added:
        k = url_key(url)
        if not col.find_one({"key": k, "changed_at": {"$gte": at}}):
            col.update_one({"key": k}, {"$set": {"key": k, "url": url, "site": domain, "changed_at": at, "why": why,
                                                 "status": "watching", "renotified_at": None, "notified_at": now}},
                           upsert=True)
    return list(col.find({"site": domain, "status": "watching"}))


def check_watch(gd: Callable, domain: str, now: datetime, *, notify=None) -> Dict[str, int]:
    """Compare the watch list with URL Inspection; re-notify once after RENOTIFY_AFTER_DAYS; flag after WATCH_DAYS."""
    if notify is None:
        from marketing import site_posts
        site = next((s for s in site_posts.SITES if url_key(s["url"]) == domain), {"url": f"https://{domain}"})
        notify = lambda urls: site_posts.notify_search_engines(site, urls)   # noqa: E731
    ea = gd(schema.DB)
    col = ea["index_watch"]
    counts = {"indexed": 0, "watching": 0, "renotified": 0, "not_indexed": 0}
    for w in list(col.find({"site": domain, "status": "watching"})):
        idx = ea["gsc_url_index"].find_one({"url": w["url"]}) or ea["gsc_url_index"].find_one({"url": {"$regex": re.escape(w["key"]) + "/?$"}}) or {}
        inspected_after = idx.get("updated_at") and idx["updated_at"] >= w["changed_at"]
        if idx.get("verdict") == "PASS" and inspected_after:
            col.update_one({"_id": w["_id"]}, {"$set": {"status": "indexed", "indexed_seen_at": now}})
            counts["indexed"] += 1
            continue
        age = (now - w["changed_at"]).days
        if age >= WATCH_DAYS:
            col.update_one({"_id": w["_id"]}, {"$set": {"status": "not_indexed", "flagged_at": now,
                                                        "last_coverage": idx.get("coverage")}})
            counts["not_indexed"] += 1
            continue
        if age >= RENOTIFY_AFTER_DAYS and not w.get("renotified_at"):
            try:
                notify([w["url"]])
            except Exception as e:
                logger.warning("re-notify %s failed: %s", w["url"], e)
            col.update_one({"_id": w["_id"]}, {"$set": {"renotified_at": now}})
            counts["renotified"] += 1
        counts["watching"] += 1
    return counts


def watch_urls(gd: Callable, cap: int = 60) -> List[str]:
    """URLs google_data should inspect today (watch list first)."""
    return [w["url"] for w in gd(schema.DB)["index_watch"].find({"status": "watching"}, {"url": 1}).limit(cap)]


# ---------------------------------------------------------------------------
# Run + read
# ---------------------------------------------------------------------------

def run_site(gd: Callable, domain: str, now: Optional[datetime] = None, *, notify=None) -> Dict[str, Any]:
    now = now or utcnow()
    day = now.strftime("%Y-%m-%d")
    data = gather(gd, domain, now)
    scores = score_pages(data)
    ea = gd(schema.DB)
    for k, s in scores.items():
        ea["content_scores"].update_one({"site": domain, "key": k, "date": day},
                                        {"$set": {**s, "site": domain, "key": k, "date": day, "at": now}}, upsert=True)
    refresh_watch(gd, domain, now)
    watch = check_watch(gd, domain, now, notify=notify)
    avg = round(sum(s["score"] for s in scores.values()) / len(scores), 1) if scores else None
    summary = {"site": domain, "date": day, "pages": len(scores), "avg_score": avg, "sources": data["have"],
               "markets": data["markets"], "index": watch, "at": now}
    ea["content_score_runs"].update_one({"site": domain, "date": day}, {"$set": summary}, upsert=True)
    return {k: v for k, v in summary.items() if k != "at"}


def run_all(gd: Callable, now: Optional[datetime] = None, **kw) -> List[Dict[str, Any]]:
    from marketing import growth
    return [run_site(gd, s["domain"].removeprefix("www."), now, **kw) for s in growth.sites(gd)]


def history(gd: Callable, domain: str, key: str, days: int = 90) -> List[Dict[str, Any]]:
    since = (utcnow() - timedelta(days=days)).strftime("%Y-%m-%d")
    rows = gd(schema.DB)["content_scores"].find({"site": domain, "key": key, "date": {"$gte": since}}, {"date": 1, "score": 1})
    return sorted(({"date": r["date"], "score": r["score"]} for r in rows), key=lambda r: r["date"])


def latest(gd: Callable, domain: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Today's (or the latest) scores with the change against 7 and 28 days earlier."""
    ea = gd(schema.DB)
    runs = list(ea["content_score_runs"].find({"site": domain}))
    if not runs:
        return {"site": domain, "pages": [], "run": None}
    run = max(runs, key=lambda r: r["date"])
    day = datetime.strptime(run["date"], "%Y-%m-%d")

    def on(d: datetime) -> Dict[str, int]:
        return {r["key"]: r["score"] for r in ea["content_scores"].find({"site": domain, "date": d.strftime("%Y-%m-%d")},
                                                                         {"key": 1, "score": 1})}
    w7, w28 = on(day - timedelta(days=7)), on(day - timedelta(days=28))
    watch = {w["key"]: w.get("status") for w in ea["index_watch"].find({"site": domain}, {"key": 1, "status": 1})}
    pages = []
    for r in ea["content_scores"].find({"site": domain, "date": run["date"]}):
        pages.append({"key": r["key"], "url": r["url"], "score": r["score"], "parts": r.get("parts"), "raw": r.get("raw"),
                      "markets": r.get("markets"), "change_7d": r["score"] - w7[r["key"]] if r["key"] in w7 else None,
                      "change_28d": r["score"] - w28[r["key"]] if r["key"] in w28 else None,
                      "index_watch": watch.get(r["key"])})
    pages.sort(key=lambda p: p["score"])
    run = {k: v for k, v in run.items() if k not in ("_id", "at")}
    trend = sorted(({"date": r["date"], "avg_score": r.get("avg_score")} for r in runs), key=lambda r: r["date"])[-90:]
    return {"site": domain, "run": run, "pages": pages, "trend": trend}


def rewrite_candidates(gd: Callable, domain: str, limit: int = 5) -> List[Dict[str, Any]]:
    """For the growth brief: pages people already see in Google (impressions) whose score is weak,
    weakest first, with the market that sees them most and the part of the score that is lowest."""
    data = latest(gd, domain)
    out = []
    for p in data["pages"]:
        raw = p.get("raw") or {}
        if not raw.get("impressions") or p["score"] >= 60:
            continue
        parts = {n: v / WEIGHTS[n] for n, v in (p.get("parts") or {}).items() if n in WEIGHTS}
        weakest = min(parts, key=parts.get) if parts else None
        mk = max((p.get("markets") or {}).items(), key=lambda kv: kv[1].get("impressions", 0), default=(None, {}))[0]
        out.append({"url": p["url"], "score": p["score"], "weakest": weakest, "impressions": int(raw["impressions"]),
                    "position": raw.get("position"), "clicks": int(raw.get("clicks") or 0), "top_market": mk})
        if len(out) >= limit:
            break
    return out
