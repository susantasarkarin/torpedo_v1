"""Growth engine for the company websites (2026-12-07): more search traffic and better rankings.

Per site, every day (weekly until 2026-12-19):
  collect()      Search Console (pages x queries), GA4 (landing pages), the first-party tracker
                 and open SEO audit issues -- each source is optional; a missing one is recorded.
  find_gaps()    deterministic rules: pages ranking 8-20, pages with many impressions and few
                 clicks, queries with impressions and no good page, AI crawlers blocked.
  propose()      Claude (platform_core.ladder, task "growth_content") turns a compact brief into
                 content proposals. Every number a proposal cites must appear in the brief;
                 proposals that fail that check are dropped.
  approve()      an owner approves or rejects each proposal in Marketing > Websites.
  publish()      approved file changes are applied to a LOCAL clone of the site repo and committed
                 on a branch. Nothing is pushed or deployed here.
  deploy()       owner-requested per proposal: merge the branch, push to GitHub, run the site's deploy command.

Nothing reaches a live site except through deploy().
"""
import json
import os
import re
import subprocess
import threading
from datetime import timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote, urljoin, urlparse

from marketing import schema
from marketing.schema import utcnow

WINDOW_DAYS = 28
GSC_LAG_DAYS = 2                      # Search Console data is ~2 days behind
MIN_IMPRESSIONS = 50                  # below this a query/page is noise
PAGE2_RANGE = (8.0, 20.0)             # ranks just off page 1: the cheapest gains
LOW_CTR = 0.02                        # shown often, rarely clicked
LOW_CTR_MIN_IMPRESSIONS = 200
TOP_N = 10

ALLOWED_TYPES = {"title", "meta_description", "update_page", "new_article", "internal_link",
                 "cta_text", "schema", "robots_policy", "llms_txt", "sitemap"}
# AI crawlers that power AI search answers (citations). Training-only bots are a separate choice.
AI_SEARCH_BOTS = ["OAI-SearchBot", "ChatGPT-User", "Claude-SearchBot", "Claude-User", "PerplexityBot"]
AI_TRAINING_BOTS = ["GPTBot", "ClaudeBot", "anthropic-ai", "Google-Extended", "CCBot"]
# Referrers that are AI assistants sending people to a site (GA4 sessionSource)
AI_REFERRERS = ("chatgpt.com", "chat.openai.com", "perplexity.ai", "claude.ai", "gemini.google.com",
                "copilot.microsoft.com", "you.com")

SYSTEM = (
    "You are the search-growth analyst for Cogentix Research and its sister sites. Your only objectives: "
    "more organic traffic and better rankings, including visibility in AI search answers. "
    "You receive a JSON brief of measured data for ONE site. Propose at most 6 concrete changes. "
    "Rules: cite only numbers that appear in the brief; never invent statistics, client names or results; "
    "keep the company's plain, partner-style voice; each change must have a clear 'before' and 'after' "
    "(exact text for title/meta/cta; a short outline for new_article/update_page). "
    "When Search Console data is missing, proposals may be based on the tracker pages (what visitors read and convert on), the referrers and Core Web Vitals. "
    "Do not propose creating files that site_files says already exist; propose improving them instead. "
    "page_facts shows what the main pages already have: title, meta description, h2 headings and the links in the page body. "
    "links_not_shown means the page has that many more links than listed. "
    "Never propose adding a link, section, title or description that page_facts shows is already there; "
    "fewer proposals, or none, is the right answer when a page already does its job. "
    "weak_pages are pages Google already shows (impressions) whose content score is low; 'weakest' names the "
    "weakest part (ctr = rewrite title and meta; ranking = rewrite or rearrange the page so it answers the query "
    "better; engagement / conversion = clearer structure and next step). Prefer update_page proposals that rewrite "
    "or rearrange those pages over new pages. markets_28d splits Google impressions by market (india, us, uk, "
    "middle_east, europe); the sites serve all five, so note when a page could serve a weak market better. "
    "Return JSON only, matching the schema."
)

EDIT_SYSTEM = (
    "You edit one website file for Cogentix Research and its sister sites. "
    "You get one approved website change and the full current text of the one file to change. "
    "Return exact replacements: each 'before' must be copied character for character from the file and must "
    "appear exactly once in it (include enough surrounding text to make it unique). 'after' is the full replacement text. "
    "For a new (empty) file, return a single edit with before \"\" and after = the whole file. "
    "Keep the site's existing style, language and markup. "
    "Never invent facts, numbers, client names or claims that are not already on the site. "
    "If the change needs more than this one file, or cannot be done safely, return no edits and explain why in 'note'. "
    "Return JSON only, matching the schema."
)

EDIT_SCHEMA = {
    "type": "object",
    "properties": {
        "edits": {"type": "array", "maxItems": 8, "items": {
            "type": "object",
            "properties": {"before": {"type": "string"}, "after": {"type": "string"}},
            "required": ["before", "after"],
        }},
        "note": {"type": "string"},
    },
    "required": ["edits"],
}

# Site-root text files that may not exist yet: a proposal can create them
EDIT_NEW_FILES = ("llms.txt", "robots.txt", "sitemap.xml")
_FILE_EXT = re.compile(r"\.[A-Za-z]{2,5}$")
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/120.0 Safari/537.36")

SCHEMA = {
    "type": "object",
    "properties": {"proposals": {"type": "array", "maxItems": 6, "items": {
        "type": "object",
        "properties": {
            "type": {"type": "string", "enum": sorted(ALLOWED_TYPES)},
            "url": {"type": "string"},
            "title": {"type": "string"},
            "before": {"type": "string"},
            "after": {"type": "string"},
            "evidence": {"type": "array", "items": {"type": "string"}},
            "rationale": {"type": "string"},
            "metric": {"type": "string"},
        },
        "required": ["type", "title", "after", "evidence", "rationale", "metric"],
    }}},
    "required": ["proposals"],
}


def _db(gd: Callable):
    return gd(schema.DB)


def _host(url: str) -> str:
    return (urlparse(url or "").hostname or "").removeprefix("www.")


def registered_domain(domain: str) -> str:
    parts = domain.split(".")
    return ".".join(parts[-2:]) if len(parts) > 2 else domain


def sites(gd: Optional[Callable] = None) -> List[Dict[str, Any]]:
    """The company sites the tracker already knows (web config, falling back to its defaults)."""
    try:
        from platform_core import config_store
        cfg = config_store.get("web") or {}
    except Exception:
        cfg = {}
    if not cfg.get("sites"):
        from web_tracking import rules as web_rules
        cfg = web_rules.DEFAULTS
    return [{"domain": s["domain"], "bu": s.get("bu"), "key": s["domain"]} for s in cfg.get("sites") or []]


# ---------------------------------------------------------------------------
# 1. Collect
# ---------------------------------------------------------------------------

def _window(now) -> Tuple[str, str]:
    end = (now - timedelta(days=GSC_LAG_DAYS)).date()
    start = end - timedelta(days=WINDOW_DAYS - 1)
    return start.isoformat(), end.isoformat()


def collect(site: Dict[str, Any], gd: Callable, now, http=None, settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Everything known about one site. Each source records its own status.
    http / settings may be passed in (tests); otherwise the service account from Integrations is used."""
    start, end = _window(now)
    out: Dict[str, Any] = {"site": site["domain"], "bu": site.get("bu"), "window": {"start": start, "end": end},
                           "sources": {}}
    settings = settings or {}
    if http is None:
        try:
            from marketing import google_data
            http, settings = google_data.session_from_credentials(gd)
        except Exception as e:
            out["sources"]["google"] = f"not connected: {str(e)[:120]}"
            http = None

    if http is not None:
        try:
            from marketing import google_data
            prop = f"sc-domain:{registered_domain(site['domain'])}"
            rows = google_data.gsc_rows(http, prop, start, end, ["page", "query"])
            out["gsc"] = [r for r in rows if _host(r.get("page")) == site["domain"] or
                          _host(r.get("page")).endswith("." + registered_domain(site["domain"]))]
            out["sources"]["search_console"] = f"ok: {len(out['gsc'])} page-query rows"
        except Exception as e:
            out["sources"]["search_console"] = f"error: {str(e)[:120]}"
        try:
            from marketing import google_data
            props = (settings.get("ga4_property_ids") or {}).get(site.get("bu")) or []
            if isinstance(props, str):
                props = [props]
            ga = []
            for p in props:
                ga += google_data.ga4_rows(http, str(p), start, end)
            out["ga4"] = ga
            out["sources"]["ga4"] = f"ok: {len(ga)} rows from {len(props)} propert(y/ies)" if props else \
                "no GA4 property id for this business unit"
        except Exception as e:
            out["sources"]["ga4"] = f"error: {str(e)[:120]}"
    else:
        out["sources"].setdefault("search_console", "skipped")
        out["sources"].setdefault("ga4", "skipped")

    # First-party tracker (read-only): what visitors did on the site
    try:
        ev = _db(gd)["web_events"]
        since = now - timedelta(days=WINDOW_DAYS)
        pipeline = [{"$match": {"host": site["domain"], "at": {"$gte": since}}},
                    {"$group": {"_id": "$type", "n": {"$sum": 1}}}]
        out["tracker"] = {r["_id"]: r["n"] for r in ev.aggregate(pipeline)}
        out["sources"]["tracker"] = f"ok: {sum(out['tracker'].values())} events"
    except Exception as e:
        out["tracker"] = {}
        out["sources"]["tracker"] = f"error: {str(e)[:120]}"

    # First-party tracker: which pages visitors read and convert on, and where they came from
    try:
        ev = _db(gd)["web_events"]
        since = now - timedelta(days=WINDOW_DAYS)
        pages = list(ev.aggregate([
            {"$match": {"host": site["domain"], "type": "page_view", "at": {"$gte": since}}},
            {"$group": {"_id": "$path", "views": {"$sum": 1}, "visitors": {"$addToSet": "$visitor_id"}}},
            {"$project": {"views": 1, "visitors": {"$size": "$visitors"}}},
            {"$sort": {"views": -1}}, {"$limit": 25}]))
        conv = {r["_id"]: r["n"] for r in ev.aggregate([
            {"$match": {"host": site["domain"], "type": {"$in": ["form_submit", "conversion"]},
                        "at": {"$gte": since}}},
            {"$group": {"_id": "$path", "n": {"$sum": 1}}}])}
        out["tracker_pages"] = [{"path": r["_id"], "views": r["views"], "visitors": r["visitors"],
                                 "conversions": conv.get(r["_id"], 0)} for r in pages]
        refs = ev.aggregate([
            {"$match": {"host": site["domain"], "type": "page_view", "at": {"$gte": since},
                        "referrer": {"$nin": ["", None]}}},
            {"$group": {"_id": "$referrer", "views": {"$sum": 1}}}])
        by_host: Dict[str, int] = {}
        for r in refs:
            h = _host(r["_id"])
            if not h or h == site["domain"] or h.endswith("." + registered_domain(site["domain"])):
                continue
            by_host[h] = by_host.get(h, 0) + r["views"]
        out["tracker_referrers"] = [{"host": h, "views": n} for h, n in
                                    sorted(by_host.items(), key=lambda x: -x[1])[:15]]
    except Exception as e:
        out["tracker_pages"] = []
        out["tracker_referrers"] = []

    # Open SEO audit issues for this site
    try:
        pipeline = [{"$match": {"site": site["domain"], "status": "open"}},
                    {"$group": {"_id": "$code", "n": {"$sum": 1}, "examples": {"$push": "$url"}}},
                    {"$sort": {"n": -1}}, {"$limit": 15}]
        out["seo_issues"] = [{"code": r["_id"], "count": r["n"], "examples": [u for u in r["examples"][:3] if u]}
                             for r in _db(gd)["seo_issues"].aggregate(pipeline)]
        out["sources"]["seo_audit"] = f"ok: {len(out['seo_issues'])} issue types"
    except Exception as e:
        out["seo_issues"] = []
        out["sources"]["seo_audit"] = f"error: {str(e)[:120]}"

    # Core Web Vitals: the latest PageSpeed run per page and strategy
    try:
        latest, seen = [], set()
        for d in _db(gd)["cwv_results"].find({"site": site["domain"]}).sort("date", -1):
            key = (d.get("url"), d.get("strategy"))
            if key in seen:
                continue
            seen.add(key)
            latest.append({k: v for k, v in d.items() if k not in ("_id", "bu", "source", "created_at", "updated_at")})
        out["cwv"] = latest
        out["sources"]["cwv"] = f"ok: {len(latest)}" if latest else "none yet"
    except Exception as e:
        out["cwv"] = []
        out["sources"]["cwv"] = f"error: {str(e)[:120]}"
    return out


# ---------------------------------------------------------------------------
# 2. Rules: find the gaps (no AI here)
# ---------------------------------------------------------------------------

def _pages(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, float]]:
    agg: Dict[str, Dict[str, float]] = {}
    for r in rows:
        a = agg.setdefault(r["page"], {"clicks": 0.0, "impressions": 0.0, "pos_w": 0.0})
        a["clicks"] += r.get("clicks", 0)
        a["impressions"] += r.get("impressions", 0)
        a["pos_w"] += (r.get("position", 0) or 0) * r.get("impressions", 0)
    for a in agg.values():
        a["position"] = round(a.pop("pos_w") / a["impressions"], 1) if a["impressions"] else 0.0
        a["ctr"] = round(a["clicks"] / a["impressions"], 4) if a["impressions"] else 0.0
    return agg


def find_gaps(data: Dict[str, Any]) -> Dict[str, Any]:
    rows = data.get("gsc") or []
    pages = _pages(rows)
    page2, low_ctr = [], []
    for url, a in pages.items():
        if a["impressions"] < MIN_IMPRESSIONS:
            continue
        if PAGE2_RANGE[0] <= a["position"] <= PAGE2_RANGE[1]:
            page2.append({"url": url, **{k: a[k] for k in ("impressions", "clicks", "position", "ctr")}})
        if a["position"] <= 10 and a["impressions"] >= LOW_CTR_MIN_IMPRESSIONS and a["ctr"] < LOW_CTR:
            low_ctr.append({"url": url, **{k: a[k] for k in ("impressions", "clicks", "position", "ctr")}})

    # Queries with real demand whose best page ranks poorly or nowhere: candidates for new content
    best: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        q = r["query"]
        if q not in best or r.get("impressions", 0) > best[q].get("impressions", 0):
            best[q] = r
    totals_by_query: Dict[str, float] = {}
    for r in rows:
        totals_by_query[r["query"]] = totals_by_query.get(r["query"], 0) + r.get("impressions", 0)
    gaps = []
    for q, imp in totals_by_query.items():
        if imp < MIN_IMPRESSIONS:
            continue
        b = best[q]
        if (b.get("position") or 0) > PAGE2_RANGE[1]:
            gaps.append({"query": q, "impressions": imp, "best_page": b["page"],
                         "best_position": round(b.get("position") or 0, 1)})

    ai_access = ai_crawler_access(data.get("robots_txt") or "")
    return {
        "page2": sorted(page2, key=lambda x: -x["impressions"])[:TOP_N],
        "low_ctr": sorted(low_ctr, key=lambda x: -x["impressions"])[:TOP_N],
        "query_gaps": sorted(gaps, key=lambda x: -x["impressions"])[:TOP_N],
        "ai_access": ai_access,
        "totals": {
            "impressions": round(sum(a["impressions"] for a in pages.values())),
            "clicks": round(sum(a["clicks"] for a in pages.values())),
            "pages_seen": len(pages),
        },
    }


def ai_crawler_access(robots_txt: str) -> List[Dict[str, Any]]:
    """Which AI crawlers a robots.txt blocks from the whole site (Disallow: / under their name or *)."""
    groups: Dict[str, List[str]] = {}
    current: List[str] = []
    expecting_agents = True
    for raw in robots_txt.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field, value = [p.strip() for p in line.split(":", 1)]
        field = field.lower()
        if field == "user-agent":
            if not expecting_agents:
                current = []
            current.append(value)
            expecting_agents = True
            groups.setdefault(value, [])
        elif field in ("disallow", "allow"):
            expecting_agents = False
            for agent in current:
                groups.setdefault(agent, []).append(f"{field}:{value}")
    findings = []
    for bot in AI_SEARCH_BOTS + AI_TRAINING_BOTS:
        rules = groups.get(bot)
        if rules is None:
            rules = groups.get("*", [])
        blocked = any(r == "disallow:/" for r in rules)
        findings.append({"bot": bot, "kind": "search" if bot in AI_SEARCH_BOTS else "training", "blocked": blocked})
    return findings


def rule_proposals(site: Dict[str, Any], gaps: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Proposals that need no AI: AI search crawlers blocked by robots.txt."""
    blocked_search = [f["bot"] for f in gaps["ai_access"] if f["kind"] == "search" and f["blocked"]]
    out = []
    if blocked_search:
        out.append({
            "type": "robots_policy", "url": f"https://{site['domain']}/robots.txt",
            "title": f"Allow AI search crawlers on {site['domain']}",
            "before": "User-agent: " + ", ".join(blocked_search) + "\nDisallow: /",
            "after": "User-agent: " + ", ".join(blocked_search) + "\nAllow: /",
            "evidence": [f"{len(blocked_search)} AI search crawlers blocked: {', '.join(blocked_search)}"],
            "rationale": "AI search answers cite pages it can read. Training crawlers are a separate decision "
                         "and are not changed by this proposal.",
            "metric": "AI referral sessions and citations, 28 days after publishing",
            "source": "rule",
        })
    return out


# ---------------------------------------------------------------------------
# 3. Brief + Claude proposals
# ---------------------------------------------------------------------------

def brief(site: Dict[str, Any], data: Dict[str, Any], gaps: Dict[str, Any]) -> Dict[str, Any]:
    ga = {}
    ai_sessions = 0
    for r in data.get("ga4") or []:
        key = r.get("sessionDefaultChannelGroup") or "unknown"
        ga[key] = ga.get(key, 0) + r.get("sessions", 0)
        if any(d in (r.get("sessionSource") or "").lower() for d in AI_REFERRERS):
            ai_sessions += r.get("sessions", 0)
    referrers = data.get("tracker_referrers") or []
    ai_views = sum(r.get("views", 0) for r in referrers if any(d in r.get("host", "") for d in AI_REFERRERS))
    return {
        "site": site["domain"], "bu": site.get("bu"), "window": data.get("window"),
        "search": gaps["totals"], "page2": gaps["page2"], "low_ctr": gaps["low_ctr"],
        "query_gaps": gaps["query_gaps"], "tracker_events_28d": data.get("tracker") or {},
        "tracker_top_pages": data.get("tracker_pages") or [], "tracker_referrers": referrers,
        "ai_referrer_views": ai_views,
        "core_web_vitals": data.get("cwv") or [],
        "ga4_sessions_by_channel": {k: round(v) for k, v in ga.items()} or None,
        "ai_assistant_sessions": round(ai_sessions) if data.get("ga4") is not None else None,
        "seo_issues": data.get("seo_issues") or [],
        "ai_crawler_access": gaps["ai_access"],
        "site_files": data.get("site_files") or {},
        "page_facts": data.get("page_facts") or [],
        "weak_pages": data.get("weak_pages") or [],
        "markets_28d": data.get("markets") or {},
        "sources_status": data.get("sources") or {},
    }


_NUM = re.compile(r"\d+(?:\.\d+)?")


def numbers_grounded(proposal: Dict[str, Any], brief_text: str) -> bool:
    """Every number in the evidence and metric must appear in the brief (no invented statistics)."""
    text = " ".join(proposal.get("evidence") or []) + " " + str(proposal.get("metric") or "")
    for n in _NUM.findall(text):
        if n not in brief_text:
            return False
    return True


_PATH = re.compile(r"(?<![\w./])/[\w\-/.]*[\w/]")


def _already_linked(p: Dict[str, Any], domain: str, brief_text: str) -> bool:
    """True when an internal_link proposal only names pages its own page already links to."""
    if p.get("type") != "internal_link":
        return False
    path = urlparse(p.get("url") or "").path or "/"
    facts = next((f for f in json.loads(brief_text).get("page_facts") or [] if f["path"] == path), None)
    text = re.sub(r"https?://(?:www\.)?" + re.escape(domain), "", p.get("after") or "")
    targets = set(_PATH.findall(text)) - {path}
    return bool(facts and targets and targets <= set(facts["links"]))


def _valid(p: Dict[str, Any], domain: str, brief_text: str) -> Tuple[bool, str]:
    if p.get("type") not in ALLOWED_TYPES:
        return False, "type"
    url = p.get("url") or ""
    if url and not (_host(url) == domain or _host(url).endswith("." + registered_domain(domain))):
        return False, "url is not on this site"
    if not (p.get("after") or "").strip():
        return False, "no after text"
    if not numbers_grounded(p, brief_text):
        return False, "number not in brief"
    if _already_linked(p, domain, brief_text):
        return False, "the page already has this link"
    return True, ""


# ---------------------------------------------------------------------------
# Facts check (owner, 2026-12-19): all 38 rejected proposals of 13-14 Dec asked for something the site
# already had (sitemap complete, meta present, canonical set, robots.txt exists...). Every proposal is now
# checked against the latest crawl and the open SEO issues, and against what the owner rejected before.
# ---------------------------------------------------------------------------

REJECT_MEMORY_DAYS = 90
_ISSUE_FOR = {   # proposal wording -> the crawl issue that must be open for the proposal to make sense
    "sitemap": ("sitemap_incomplete", "sitemap_missing", "robots_no_sitemap"),
    "orphan": ("orphan_page",), "broken": ("broken_page",), "canonical": ("canonical_missing", "canonical_other",
                                                                           "index_html_duplicate"),
    "javascript": ("js_only_content",), "static html": ("js_only_content",), "alt text": ("img_alt_missing",),
    "lazy": ("img_no_lazy",), "viewport": ("viewport_missing",), "noindex": ("noindex",), "redirect": ("internal_redirect",),
}


def _url_key(u: str) -> str:
    p = urlparse(u or "")
    path = re.sub(r"/index\.html?$", "/", p.path or "/")
    return (p.hostname or "").removeprefix("www.") + (path.rstrip("/") or "/")


def facts_context(gd: Callable, site: Dict[str, Any], site_files: Optional[Dict[str, bool]] = None,
                  now=None) -> Dict[str, Any]:
    now = now or utcnow()
    ea = _db(gd)
    audits = list(ea["seo_audits"].find({"site": site["domain"]}, {"page_rows": 1, "started_at": 1}))
    audit = max(audits, key=lambda a: a.get("started_at") or 0, default={})   # a few rows per site
    issues: Dict[str, set] = {}
    for i in ea["seo_issues"].find({"site": site["domain"], "status": "open"}, {"code": 1, "url": 1}):
        issues.setdefault(i["code"], set()).add(_url_key(i.get("url") or ""))
    rejected = [(r.get("type"), _url_key(r.get("url") or ""), r.get("reject_reason") or r.get("reason") or "rejected")
                for r in ea["growth_proposals"].find({"site": site["domain"], "status": "rejected",
                                                      "updated_at": {"$gte": now - timedelta(days=REJECT_MEMORY_DAYS)}})]
    return {"pages": {_url_key(p.get("url")): p for p in audit.get("page_rows") or []}, "has_audit": bool(audit),
            "issues": issues, "files": site_files or {}, "rejected": rejected}


def contradicted(p: Dict[str, Any], ctx: Dict[str, Any]) -> Optional[str]:
    """Why the site already does what the proposal asks, or None. Only facts from the crawl are used:
    with no crawl on file nothing is dropped."""
    t, key = p.get("type"), _url_key(p.get("url") or "")
    text = " ".join(str(p.get(k) or "") for k in ("title", "after", "rationale")).lower()
    for rt, ru, why in ctx.get("rejected") or []:
        if rt == t and ru == key and key:
            return f"rejected before for this page: {why}"[:200]
    if t in ("llms_txt", "robots_policy"):
        name = "llms.txt" if t == "llms_txt" else "robots.txt"
        ttl = str(p.get("title") or "").lower()
        # "Create robots.txt" / "Add an llms.txt" when the file is there (an edit of an existing file is fine)
        if ctx["files"].get(name) and re.search(r"\b(create|add|publish)\b[^.]*\b(an? )?" + re.escape(name.split(".")[0]), ttl):
            return f"{name} already exists"
    if not ctx.get("has_audit"):
        return None
    issues, page = ctx["issues"], ctx["pages"].get(key)
    if t == "sitemap" and not any(issues.get(c) for c in _ISSUE_FOR["sitemap"]):
        return "the latest crawl found every page in the sitemap"
    for word, codes in _ISSUE_FOR.items():
        if word != "sitemap" and word in text and t in ("update_page", "internal_link", "schema") \
                and not any(issues.get(c) for c in codes):
            return f"the latest crawl found no '{word}' problem on this site"
    if page:
        def open_on(*codes):
            return any(key in issues.get(c, set()) for c in codes)
        meta = str(page.get("meta_description") or "")
        if t == "meta_description" and 70 <= len(meta) <= 160 and not open_on("meta_missing", "meta_length"):
            return f"the page already has a {len(meta)}-character meta description"
        title = str(page.get("title") or "")
        if t == "title" and 30 <= len(title) <= 60 and not open_on("title_missing", "title_length"):
            return f"the title is already {len(title)} characters"
        if t == "schema":
            have = {s.lower() for s in page.get("schema_types") or []}
            named = {w.lower() for w in re.findall(r"\b([A-Z][A-Za-z]+)\b", str(p.get("title") or "") + " " + str(p.get("after") or ""))}
            if have and named and named & have and not open_on("schema_org_missing", "schema_service_missing"):
                return "the page already has that schema: " + ", ".join(sorted(named & have))
    return None


def drop_contradicted(proposals: List[Dict[str, Any]], ctx: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    kept, dropped = [], []
    for p in proposals:
        why = contradicted(p, ctx)
        if why:
            dropped.append({"title": p.get("title"), "reason": why})
        else:
            kept.append(p)
    return kept, dropped


MAX_BRIEF_CHARS = 5500               # the ladder cuts input at ~6000 characters; never send a cut brief


def fit_brief(b: Dict[str, Any]) -> Dict[str, Any]:
    """Shrink the longest lists until the brief fits, so Claude never reads a truncated one."""
    b = dict(b)
    while len(json.dumps(b, default=str)) > MAX_BRIEF_CHARS:
        lists = [k for k, v in b.items() if isinstance(v, list) and v]
        if not lists:
            break
        longest = max(lists, key=lambda k: len(json.dumps(b[k], default=str)))
        b[longest] = b[longest][:-1]
    return b


def brief_json(b: Dict[str, Any]) -> str:
    """The exact text Claude receives for a brief. The ladder keys its queued answers on this text."""
    return json.dumps(fit_brief(b), default=str, sort_keys=True)


def _has_work(b: Dict[str, Any]) -> bool:
    tracker_views = sum(p.get("views", 0) for p in b.get("tracker_top_pages") or [])
    return bool(b.get("page2") or b.get("low_ctr") or b.get("query_gaps") or b.get("seo_issues") or b.get("weak_pages")
                or tracker_views >= 50 or b.get("core_web_vitals"))


def propose(site: Dict[str, Any], b: Optional[Dict[str, Any]], *, brief_text: Optional[str] = None,
            ladder_run=None) -> Dict[str, Any]:
    """Ask Claude for proposals. Returns {"status", "proposals", "dropped"}.
    brief_text: an already-built brief_json() string, sent as-is (b is then not needed)."""
    if ladder_run is None:
        from platform_core import ladder
        ladder_run = ladder.run
    if brief_text is None:
        if not _has_work(b):
            return {"status": "nothing_to_do", "proposals": [], "dropped": []}
        brief_text = brief_json(b)
    elif not _has_work(json.loads(brief_text)):
        return {"status": "nothing_to_do", "proposals": [], "dropped": []}
    res = ladder_run(task="growth_content", system=SYSTEM, body=brief_text, schema=SCHEMA,
                     tiers=["sonnet"], ref={"collection": "marketing.growth_proposals", "id": site["domain"]},
                     bu=site.get("bu"), code_check=lambda data, _clean=None: [] if data else ["empty answer"])
    if res.get("status") != "ok":
        return {"status": res.get("status") or "failed", "proposals": [], "dropped": []}
    kept, dropped = [], []
    for p in (res.get("data") or {}).get("proposals") or []:
        ok, why = _valid(p, site["domain"], brief_text)
        (kept if ok else dropped).append({**p, "source": "claude"} if ok else {"title": p.get("title"), "reason": why})
    return {"status": "ok", "proposals": kept, "dropped": dropped}


# ---------------------------------------------------------------------------
# 4. Store, run, approve
# ---------------------------------------------------------------------------

def store(gd: Callable, site: Dict[str, Any], run_id: str, items: List[Dict[str, Any]]) -> int:
    col = _db(gd)["growth_proposals"]
    n = 0
    for p in items:
        doc = {k: p.get(k) for k in ("type", "url", "title", "before", "after", "evidence", "rationale", "metric", "source")}
        doc.update(site=site["domain"], bu=site.get("bu"), run_id=run_id, status="proposed",
                   file=p.get("file"), created_at=utcnow(), updated_at=utcnow())
        # the same change proposed again in the next run is not stored twice
        key = {"site": site["domain"], "type": doc["type"], "url": doc["url"], "title": doc["title"]}
        if col.find_one({**key, "status": "proposed"}):
            continue
        col.insert_one({**key, **doc})
        n += 1
    return n


def run_site(site: Dict[str, Any], gd: Callable, now=None, *, http=None, ladder_run=None,
             robots_txt: Optional[str] = None, site_files: Optional[Dict[str, bool]] = None) -> Dict[str, Any]:
    now = now or utcnow()
    run_id = now.strftime("%Y%m%d%H%M%S") + "-" + site["domain"]
    data = collect(site, gd, now, http=http)
    if robots_txt is None:
        robots_txt = _fetch_robots(site["domain"])
    data["robots_txt"] = robots_txt
    if site_files is None:
        # None = the check itself failed: say nothing rather than report a missing file
        found = {"llms.txt": _file_exists(f"https://{site['domain']}/llms.txt"),
                 "robots.txt": True if robots_txt else _file_exists(f"https://{site['domain']}/robots.txt")}
        site_files = {name: ok for name, ok in found.items() if ok is not None}
    data["site_files"] = site_files
    data["page_facts"] = collect_page_facts(site["domain"], data)
    try:   # content scores (content_score.run, 08:30 IST): weak pages people already see in Google, and the market split
        from marketing import content_score
        dom = site["domain"].removeprefix("www.")
        data["weak_pages"] = content_score.rewrite_candidates(gd, dom)
        data["markets"] = (content_score.latest(gd, dom).get("run") or {}).get("markets") or {}
    except Exception:
        data["weak_pages"], data["markets"] = [], {}
    gaps = find_gaps(data)
    b = brief(site, data, gaps)
    rules = rule_proposals(site, gaps)
    ai = propose(site, b, ladder_run=ladder_run)
    ai["proposals"], wrong = drop_contradicted(ai["proposals"], facts_context(gd, site, site_files, now))
    ai["dropped"] = ai["dropped"] + wrong
    stored = store(gd, site, run_id, rules + ai["proposals"])
    # Claude has not answered yet (queue-only): keep the exact brief so pickup_queued can ask again later
    waiting = ai["status"] not in ("ok", "nothing_to_do")
    queue = {"brief_json": brief_json(b), "awaiting_claude": True} if waiting else {"awaiting_claude": False}
    _db(gd)["growth_runs"].insert_one({"run_id": run_id, "site": site["domain"], "bu": site.get("bu"), "at": now,
                                       "sources": data["sources"], "totals": gaps["totals"], "claude": ai["status"],
                                       "dropped": ai["dropped"], "stored": stored, **queue})
    return {"site": site["domain"], "run_id": run_id, "sources": data["sources"], "claude": ai["status"],
            "stored": stored, "dropped": len(ai["dropped"])}


def run_all(gd: Callable, now=None, **kw) -> List[Dict[str, Any]]:
    return [run_site(s, gd, now, **kw) for s in sites(gd)]


def pickup_queued(gd: Callable, now=None, *, ladder_run=None, max_age_days: int = 14) -> List[Dict[str, Any]]:
    """Ask again for runs still waiting on the Claude Code queue, with the same brief text.
    Runs older than max_age_days expire. Returns one summary per run that changed."""
    now = now or utcnow()
    col = _db(gd)["growth_runs"]
    out: List[Dict[str, Any]] = []
    for run in col.find({"awaiting_claude": True}):
        if run.get("at") and run["at"] < now - timedelta(days=max_age_days):
            col.update_one({"_id": run["_id"]}, {"$set": {"awaiting_claude": False, "claude": "expired"}})
            out.append({"run_id": run["run_id"], "site": run["site"], "claude": "expired", "stored": 0})
            continue
        site = {"domain": run["site"], "bu": run.get("bu"), "key": run["site"]}
        res = propose(site, None, brief_text=run["brief_json"], ladder_run=ladder_run)
        if res["status"] != "ok":
            continue
        res["proposals"], wrong = drop_contradicted(res["proposals"], facts_context(gd, site, None, now))
        res["dropped"] = res["dropped"] + wrong
        n = store(gd, site, run["run_id"], res["proposals"])
        col.update_one({"_id": run["_id"]}, {"$set": {"awaiting_claude": False, "claude": "ok",
                                                      "dropped": res["dropped"], "picked_up_at": now},
                                             "$inc": {"stored": n}})
        out.append({"run_id": run["run_id"], "site": run["site"], "claude": "ok", "stored": n,
                    "dropped": len(res["dropped"])})
    for doc in list(_db(gd)["growth_proposals"].find({"status": "drafting"})):
        pid = str(doc["_id"])
        try:
            res = draft_edit(gd, pid, ladder_run=ladder_run)
        except Exception:
            continue
        if res["status"] != "drafting":
            out.append({"proposal": pid, "status": res["status"]})
    return out


def _fetch_text(url: str, limit: int = 200_000) -> str:
    import urllib.request
    try:
        # Cloudflare answers 403 to Python's own User-Agent
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.read(limit).decode("utf-8", "replace")
    except Exception:
        return ""


def _fetch_robots(domain: str) -> str:
    return _fetch_text(f"https://{domain}/robots.txt")


MAX_PAGE_FACTS = 6


def page_facts(path: str, html: str, domain: str) -> Dict[str, Any]:
    """What a page already has, short enough for the brief. Menu and footer links are left out."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    meta = soup.find("meta", attrs={"name": "description"})
    body = soup.main or soup.body or soup
    links = set()
    for a in body.find_all("a", href=True):
        u = urlparse(urljoin(f"https://{domain}{path}", a["href"].strip()))
        if u.scheme in ("http", "https") and _host(u.geturl()) == domain and u.path not in ("", path) \
                and not u.path.startswith("/cdn-cgi/"):
            links.add(u.path)
    links = sorted(links)
    cut = {"links_not_shown": len(links) - 25} if len(links) > 25 else {}
    return {"path": path, "title": soup.title.get_text(strip=True) if soup.title else "",
            "meta": (meta.get("content") or "").strip() if meta else "",
            "h2": [h.get_text(" ", strip=True)[:60] for h in body.find_all("h2")][:12], "links": links[:25], **cut}


def collect_page_facts(domain: str, data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Facts for the most-viewed pages. A page that could not be read is left out, never reported as empty."""
    out = []
    tracked = [p for p in data.get("tracker_pages") or [] if p["path"].startswith("/")]
    for p in tracked[:MAX_PAGE_FACTS]:
        html = _fetch_text(f"https://{domain}{p['path']}", 1_000_000)
        if html:
            out.append(page_facts(p["path"], html, domain))
    return out


def _fetch_status(url: str) -> Optional[int]:
    """HTTP status of a site file (browser-like User-Agent), or None when the request fails."""
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": BROWSER_UA}), timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return None


def _file_exists(url: str) -> Optional[bool]:
    """True / False only when the server says so; None when it blocked us or did not answer."""
    status = _fetch_status(url)
    return True if status == 200 else False if status in (404, 410) else None


def decide(gd: Callable, proposal_id: str, action: str, user: str, *, ladder_run=None) -> Dict[str, Any]:
    from bson import ObjectId
    if action not in ("approve", "reject") or not ObjectId.is_valid(proposal_id):
        raise ValueError("approve | reject")
    col = _db(gd)["growth_proposals"]
    doc = col.find_one({"_id": ObjectId(proposal_id)})
    if not doc:
        raise LookupError("not found")
    if doc["status"] != "proposed":
        raise ValueError(f"already {doc['status']}")
    status = "approved" if action == "approve" else "rejected"
    col.update_one({"_id": doc["_id"]}, {"$set": {"status": status, "decided_by": user, "decided_at": utcnow(),
                                                  "updated_at": utcnow()}})
    out: Dict[str, Any] = {"status": status}
    if action == "approve":
        try:   # a drafting problem never undoes the approval
            out["draft"] = draft_edit(gd, proposal_id, ladder_run=ladder_run)
        except Exception as e:
            out["draft"] = {"status": "approved", "reason": f"drafting failed: {str(e)[:120]}"}
    return out


# ---------------------------------------------------------------------------
# 5. Publish to a LOCAL clone (never pushes, never deploys)
# ---------------------------------------------------------------------------

def _env_key(domain: str) -> str:
    return re.sub(r"[^A-Z0-9]", "_", (domain or "").removeprefix("www.").upper())


def repo_dir(domain: str) -> Optional[str]:
    """Folder inside a git repo for this site, from GROWTH_REPO_<full host without www.>."""
    return os.getenv(f"GROWTH_REPO_{_env_key(domain)}") or None


def deploy_cmd(domain: str) -> Optional[str]:
    """Shell command that publishes the site after the push, from GROWTH_DEPLOY_<same key as repo_dir>."""
    return os.getenv(f"GROWTH_DEPLOY_{_env_key(domain)}") or None


def candidate_files(repo: str, url: str) -> List[str]:
    """Files (relative to `repo`) that may hold a page's text, most likely first, existing ones only.
    Static sites: the html file for the URL. React sites: blog-posts/<slug>.md and src/constants/seo.js.
    Never resolves outside `repo`."""
    path = unquote(urlparse(url or "").path or "/")
    if ".." in path:
        return []
    rel = path.strip("/")
    if rel and not rel.lower().endswith(".html") and _FILE_EXT.search(rel.rsplit("/", 1)[-1]):
        # a text or asset file (sitemap.xml, llms.txt, ...): the path as-is; the site-root text files may be new
        if rel in EDIT_NEW_FILES or os.path.isfile(os.path.join(repo, rel)):
            return [rel]
        return []
    if not rel:
        html = ["index.html"]
    elif path.endswith("/"):
        html = [f"{rel}/index.html"]
    elif rel.endswith(".html"):
        html = [rel]
    else:
        html = [f"{rel}.html", f"{rel}/index.html"]
    cands = list(html)
    slug = rel.rsplit("/", 1)[-1]
    if slug.endswith(".html"):
        slug = slug[:-5]
    if slug:
        cands.append(f"blog-posts/{slug}.md")
    cands.append("src/constants/seo.js")
    return [c for c in cands if os.path.isfile(os.path.join(repo, c))]


def resolve_file(repo: str, url: str) -> Optional[str]:
    """The first candidate file for a page URL, or None. Never resolves outside `repo`."""
    cands = candidate_files(repo, url)
    return cands[0] if cands else None


def find_target(repo: str, url: str, before: str) -> Optional[str]:
    """The first candidate file whose text contains `before` exactly once, or None."""
    if not before:
        return None
    for c in candidate_files(repo, url):
        if not os.path.isfile(os.path.join(repo, c)):   # a new site-root file has no text to search
            continue
        with open(os.path.join(repo, c), encoding="utf-8") as f:
            if f.read().count(before) == 1:
                return c
    return None


def apply_file_change(path: str, before: str, after: str) -> None:
    """Replace exactly one occurrence of `before` with `after` in the file."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if before == "" or text.count(before) != 1:
        raise ValueError(f"'before' must match exactly once in {os.path.basename(path)} (found {text.count(before)})")
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text.replace(before, after, 1))


def edit_body(doc: Dict[str, Any], rel: str, text: str) -> str:
    """The exact text Claude receives for an edit draft. Deterministic: the queue keys its answers on it."""
    change = {k: doc.get(k) for k in ("type", "url", "title", "before", "after", "rationale")}
    return json.dumps({"change": change, "file": rel, "file_text": text[:60000]}, sort_keys=True,
                      ensure_ascii=False)


def _set_manual(col, doc: Dict[str, Any], reason: str) -> Dict[str, Any]:
    col.update_one({"_id": doc["_id"]}, {"$set": {"status": "manual", "reason": reason, "updated_at": utcnow()},
                                         "$unset": {"edit_body": ""}})
    return {"status": "manual", "reason": reason}


def _edit_problem(edits: List[Dict[str, Any]], text: str, rel: str) -> str:
    """'' when the edits apply in order to the current file text, else the reason they do not."""
    if len(edits) > 8:
        return "too many edits"
    for e in edits:
        if not isinstance(e, dict) or not isinstance(e.get("before"), str) or not isinstance(e.get("after"), str):
            return "malformed edit"
    if text == "":
        if len(edits) == 1 and edits[0]["before"] == "":
            return ""
        return "a new file needs exactly one edit with an empty 'before'"
    current = text
    for i, e in enumerate(edits, 1):
        if e["before"] == "":
            return f"edit {i}: an empty 'before' is only allowed for a new file"
        n = current.count(e["before"])
        if n != 1:
            return f"edit {i}: 'before' occurs {n} times in {rel}, needs exactly 1"
        current = current.replace(e["before"], e["after"], 1)
    return ""


def draft_edit(gd: Callable, proposal_id: str, *, ladder_run=None) -> Dict[str, Any]:
    """Second Claude step after approval: Claude sees the real file and returns exact replacements.
    Queue-only like propose(): a waiting answer leaves the proposal 'drafting' with its exact request stored,
    and the identical request is asked again by pickup_queued."""
    from bson import ObjectId
    col = _db(gd)["growth_proposals"]
    doc = col.find_one({"_id": ObjectId(proposal_id)})
    if not doc or doc["status"] not in ("approved", "drafting"):
        raise ValueError("only approved proposals can be drafted")
    repo = repo_dir(doc["site"])
    if not repo:
        return {"status": "approved", "reason": f"no local clone configured for {doc['site']}"}
    cands = candidate_files(repo, doc.get("url") or "")
    if not cands:
        return _set_manual(col, doc, f"no file found for {doc.get('url')}")
    rel = cands[0]
    text = ""
    if os.path.isfile(os.path.join(repo, rel)):
        with open(os.path.join(repo, rel), encoding="utf-8") as f:
            text = f.read()
    body = doc.get("edit_body") or edit_body(doc, rel, text)
    if ladder_run is None:
        from platform_core import ladder
        ladder_run = ladder.run
    res = ladder_run(task="growth_edit", system=EDIT_SYSTEM, body=body, schema=EDIT_SCHEMA, tiers=["sonnet"],
                     ref={"collection": "marketing.growth_proposals", "id": str(doc["_id"])}, bu=doc.get("bu"),
                     code_check=lambda data, _clean=None: [] if data is not None else ["empty answer"])
    if res.get("status") != "ok":
        col.update_one({"_id": doc["_id"]}, {"$set": {"status": "drafting", "edit_body": body, "file": rel,
                                                      "updated_at": utcnow()}})
        return {"status": "drafting"}
    data = res.get("data") or {}
    note = str(data.get("note") or "")
    edits = data.get("edits") or []
    if not edits:
        return _set_manual(col, doc, note or "no safe edit found for this file")
    problem = _edit_problem(edits, text, rel)
    if problem:
        return _set_manual(col, doc, problem)
    edits = [{"before": e["before"], "after": e["after"]} for e in edits]
    col.update_one({"_id": doc["_id"]}, {"$set": {"status": "drafted", "edits": edits, "file": rel, "note": note,
                                                  "updated_at": utcnow()}, "$unset": {"edit_body": ""}})
    return {"status": "drafted", "edits": len(edits)}


def apply_edits(path: str, edits: List[Dict[str, Any]]) -> None:
    """Apply the edits in order. An empty 'before' writes the whole file (a new file, or an empty one)."""
    for e in edits:
        if e["before"] == "":
            current = ""
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    current = f.read()
            if current:
                raise ValueError(f"an empty 'before' needs an empty or missing file ({os.path.basename(path)})")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(e["after"])
        else:
            apply_file_change(path, e["before"], e["after"])


def publish(gd: Callable, proposal_id: str, *, runner=subprocess.run) -> Dict[str, Any]:
    """Apply an approved (exact text) or drafted (AI edits) change to the local clone and commit it on a branch.
    No push, no deploy."""
    from bson import ObjectId
    col = _db(gd)["growth_proposals"]
    doc = col.find_one({"_id": ObjectId(proposal_id)})
    if not doc or doc["status"] not in ("approved", "drafted"):
        raise ValueError("only approved or drafted proposals can be published")
    drafted = doc["status"] == "drafted"
    if not drafted and not doc.get("before"):
        col.update_one({"_id": doc["_id"]}, {"$set": {"status": "manual", "updated_at": utcnow()}})
        return {"status": "manual", "reason": "no file mapped: a developer applies this change"}
    repo = repo_dir(doc["site"])
    if not repo:
        return {"status": doc["status"], "reason": f"no local clone configured for {doc['site']}"}
    rel = doc.get("file")
    if rel:
        if ".." in rel or os.path.isabs(rel):
            rel = None
    elif not drafted:
        rel = find_target(repo, doc.get("url") or "", doc["before"])
    if not rel:
        col.update_one({"_id": doc["_id"]}, {"$set": {"status": "manual", "updated_at": utcnow()}})
        return {"status": "manual",
                "reason": f"no safe file for {doc.get('url')}" if drafted else
                          f"the 'before' text was not found exactly once in any file for {doc.get('url')}"}
    base = os.getenv("GROWTH_BASE_BRANCH") or "main"
    branch = f"growth/{str(doc['_id'])[-8:]}"
    msg = f"content({doc['type']}): {doc['title'][:60]}"
    git = ["git", "-C", repo]
    path = os.path.join(repo, rel)
    existed = os.path.exists(path)
    runner(git + ["checkout", base], check=True, capture_output=True)
    runner(git + ["checkout", "-B", branch], check=True, capture_output=True)
    try:
        if drafted:
            apply_edits(path, doc["edits"])
            runner(git + ["add", "--", rel], check=True, capture_output=True)   # a new file is not picked up by -am
            runner(git + ["commit", "-m", msg], check=True, capture_output=True)
        else:
            apply_file_change(path, doc["before"], doc["after"])
            runner(git + ["commit", "-am", msg], check=True, capture_output=True)
    except Exception:
        runner(git + ["reset", "--hard"], check=False, capture_output=True)   # drop a half-applied change
        if drafted and not existed and os.path.exists(path):
            os.remove(path)                                                  # reset does not remove an untracked new file
        raise
    finally:
        runner(git + ["checkout", base], check=True, capture_output=True)   # next publish starts clean
    col.update_one({"_id": doc["_id"]}, {"$set": {"status": "committed", "branch": branch, "file": rel,
                                                  "updated_at": utcnow()}})
    return {"status": "committed", "branch": branch}


# ---------------------------------------------------------------------------
# 6. Deploy live (owner approves each one): merge, push, then the site's deploy command
# ---------------------------------------------------------------------------

DEPLOY_TIMEOUT = 1200                 # seconds for the site's deploy command
DEPLOY_LOG_KEEP = 8000                # characters of command output kept on the proposal


def _stdout(res) -> str:
    return getattr(res, "stdout", None) or ""


def _output(res) -> str:
    return "".join(str(s) for s in (getattr(res, "stdout", None), getattr(res, "stderr", None)) if s)


def _run(runner, cmd: List[str], log: List[str], check: bool = True, **kw):
    res = runner(cmd, check=check, capture_output=True, text=True, **kw)
    log.append(f"$ {' '.join(cmd)}\n{_output(res)}".rstrip())
    return res


# a failed deploy can be retried: merge and push are no-ops when already done
DEPLOYABLE = ("committed", "deploy_failed")
# one at a time: three parallel builds exhausted the Panel VM (2026-12-11), and deploys share the git clones
_DEPLOY_LOCK = threading.Lock()


def deploy(gd: Callable, proposal_id: str, user: str, *, runner=subprocess.run) -> Dict[str, Any]:
    """Merge the committed branch into the base branch, push it to GitHub, then run the site's deploy command.
    The push comes before the deploy command, so what is live always matches GitHub."""
    from bson import ObjectId
    col = _db(gd)["growth_proposals"]
    doc = col.find_one({"_id": ObjectId(proposal_id)})
    if not doc or doc["status"] not in DEPLOYABLE:
        raise ValueError("only committed proposals can be deployed")
    cmd = deploy_cmd(doc["site"])
    if not cmd:
        return {"status": "committed", "reason": f"no deploy configured for {doc['site']}"}
    repo = repo_dir(doc["site"])
    if not repo:
        return {"status": "committed", "reason": f"no local clone configured for {doc['site']}"}
    base = os.getenv("GROWTH_BASE_BRANCH") or "main"
    branch = doc["branch"]
    msg = f"Merge {branch}: {doc['title'][:60]}"
    claimed = col.update_one({"_id": doc["_id"], "status": doc["status"]},   # a second click finds it already deploying
                             {"$set": {"status": "deploying", "deploy_requested_by": user,
                                       "deploy_started_at": utcnow(), "updated_at": utcnow()}})
    if getattr(claimed, "modified_count", 1) == 0:
        raise ValueError("a deploy of this proposal is already running")
    log: List[str] = []
    git: List[str] = []
    merged = pushed = False
    _DEPLOY_LOCK.acquire()
    try:
        root = _stdout(_run(runner, ["git", "-C", repo, "rev-parse", "--show-toplevel"], log)).strip() or repo
        git = ["git", "-C", root]
        _run(runner, git + ["checkout", base], log)
        _run(runner, git + ["pull", "--ff-only", "origin", base], log)
        _run(runner, git + ["merge", "--no-ff", "-m", msg, branch], log)
        merged = True
        _run(runner, git + ["push", "origin", base], log)
        pushed = True
        _run(runner, ["bash", "-lc", cmd], log, cwd=root, timeout=DEPLOY_TIMEOUT)
        result: Dict[str, Any] = {"status": "live"}
        update = {"status": "live", "deployed_at": utcnow()}
        url = doc.get("url") or ""
        if url.startswith("http") and not url.endswith((".txt", ".xml")):
            try:   # step 3 of the content loop: tell Google (sitemap resubmit) and Bing/ChatGPT (IndexNow) now
                from marketing import site_posts
                host = (urlparse(url).hostname or "").removeprefix("www.")
                site = next((x for x in site_posts.SITES if (urlparse(x["url"]).hostname or "").removeprefix("www.") == host),
                            {"url": f"https://{host}"})
                update["notified"] = site_posts.notify_search_engines(site, [url])
                log.append(f"search engines told: {update['notified']}")
            except Exception as e:
                log.append(f"search engine notify failed: {e}")
    except Exception as e:                     # CalledProcessError, TimeoutExpired, OSError and anything else
        log.append(f"ERROR: {e}\n{_output(e)}".rstrip())
        if git and merged and not pushed:
            _run(runner, git + ["reset", "--hard", f"origin/{base}"], log, check=False)   # drop the unpushed merge
        result = {"status": "deploy_failed", "error": str(e)}
        update = {"status": "deploy_failed"}
    finally:
        try:
            if git:
                _run(runner, git + ["checkout", base], log, check=False)   # leave the clone on the base branch
        finally:
            _DEPLOY_LOCK.release()
    col.update_one({"_id": doc["_id"]}, {"$set": {**update, "deploy_log": "\n".join(log)[-DEPLOY_LOG_KEEP:],
                                                  "updated_at": utcnow()}})
    return result
