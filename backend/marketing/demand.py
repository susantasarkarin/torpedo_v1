"""Demand finder (owner, 2026-12-19): topics people ask about that the site has not written about yet,
inside the company's speciality, drafted from the company's own knowledge base so the text is original.

Daily, per site, after the Search Console / GA4 import and the growth run:

  candidates()   demand signals: Search Console queries with impressions (own data) and the open content
                 gaps seo_plan found (client questions, queries ranking with an unrelated page, services
                 without a page). Google Keyword Planner volumes are added when Google Ads is connected.
  in_speciality  a topic is kept only when (a) it uses the BU's own vocabulary and none of the off-topic
                 words, and (b) the knowledge base holds at least MIN_PASSAGES strong passages on it.
                 No material in our own documents -> nothing to write -> dropped. That keeps every piece on
                 our speciality AND original by construction.
  covered()      topics the site already answers (page titles / H1 / URL, blog posts) are skipped.
  rank           demand x knowledge-base depth; the top DRAFTS_PER_SITE become drafts each day.
  draft()        Claude Haiku (ladder task "demand_article") writes ONLY from the numbered passages and
                 cites a passage for every factual sentence. Code then checks: citations exist, every
                 number is in a passage, no client / counterparty names, content.check_claims, and the
                 humanness score (below). One rewrite with the problems listed; still failing -> kept but
                 flagged for the owner.
  store          a growth proposal of type new_article (source "demand") -> Marketing > Websites, where the
                 owner approves it. Nothing is published or deployed from here.

    python -m marketing.demand            # dry run: print the ranked topics, draft nothing
"""
import json
import logging
import os
import re
import statistics
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from marketing import schema
from marketing.schema import utcnow

logger = logging.getLogger(__name__)

WINDOW_DAYS = 28
MIN_IMPRESSIONS = 30            # a query below this over 28 days is noise
MIN_PASSAGES = 3                # strong knowledge-base passages needed before we write about a topic
SIM_FLOOR = 0.70                # cosine floor for a "strong" passage (kb-search returns `sim` for vector hits).
                                # bge-small scores unrelated text high (0.74 for "football world cup", 2026-12-19),
                                # so cosine alone is not enough: the passage must also use the topic's words
SIM_LEXICAL_FLOOR = 0.4         # with `sim`: share of the topic's content words the passage must also contain
LEXICAL_FLOOR = 0.6             # without `sim`: share of the topic's content words a passage must contain
KB_K = 12
DRAFTS_PER_SITE = 2
THIN_SOURCES_DAYS = 60       # a topic the writer refused for thin sources is asked again after this
CLIENT_MAIL_WEIGHT = 15        # per client mail thread on the topic (mail pool in the knowledge base)
CLIENT_QUESTION_WEIGHT = 60     # one client question ~ 60 search impressions: a buyer asked it in writing
HUMAN_MIN_SCORE = 70

# The BU's own vocabulary: a topic must use at least one of these (speciality guard, step a)
VOCAB = {
    "COGENTIX": ["market research", "research", "consumer", "insight", "survey", "panel", "sample", "sampling",
                 "respondent", "questionnaire", "fieldwork", "cati", "capi", "cawi", "qualitative", "quantitative",
                 "focus group", "idi", "interview", "brand", "tracking", "concept test", "pricing", "conjoint",
                 "maxdiff", "segmentation", "nps", "customer satisfaction", "cx", "ux research", "mystery shopping",
                 "usage and attitude", "u&a", "shopper", "esg", "fmcg", "healthcare research", "b2b", "esomar",
                 "data quality", "fraud", "incidence", "margin of error", "nccs", "sec", "tier 2", "rural"],
    "SFW": ["survey", "panel", "sample", "respondent", "fieldwork", "cati", "capi", "cawi", "online panel",
            "b2b sample", "healthcare panel", "survey programming", "face to face", "data processing", "incidence",
            "quota", "screener", "paid survey", "survey site", "reward", "points", "gift card", "redeem", "opinion"],
    "BIM": ["bim", "revit", "scan to bim", "point cloud", "mep", "clash detection", "cad", "lod", "4d", "5d",
            "family creation", "coordination", "navisworks", "as-built"],
}
# Sites whose readers differ from their BU's buyers. surveyfieldwork.com (apex) is the member panel: it writes
# for people who take surveys, never about B2B services (those belong on business.surveyfieldwork.com).
SITE_VOCAB = {
    "surveyfieldwork.com": ["paid survey", "online survey", "survey site", "survey app", "survey panel", "panel",
                            "reward", "points", "gift card", "redeem", "redemption", "paypal", "amazon voucher",
                            "earn", "opinion", "screen out", "screened out", "quota full", "survey", "profile"],
}
MEMBER_SITES = {"surveyfieldwork.com"}
# Off-topic signals: a topic containing any of these is never written about, whatever its demand
OFF_TOPIC = ["login", "log in", "sign in", "password", "salary", "salaries", "job", "jobs", "vacancy", "career",
             "internship", "glassdoor", "review of", "scam", "legit", "customer care number", "phone number",
             "address", "near me", "crypto", "loan", "casino", "betting", "free money", "hack", "apk", "torrent"]
STOP = set("a an the of for to in on and or with by is are be how what why when which who best top vs versus "
           "your our my do does can i we you it its this that from at as india uk us usa services service "
           "company companies agency agencies guide 2024 2025 2026 2027".split())

# Owner, 2026-12-17: GfK / client reports, data and case studies are NOT published or presented as Cogentix work
# (ownership unconfirmed); method know-how may be rewritten in our own words. So passages from the GfK share drive
# are "method reference only": no numbers, results, brands or project details from them. Commercial documents are
# never used at all.
METHOD_ONLY_PREFIXES = ("01. gfk share drive",)
EXCLUDED_DOC_TYPES = {"costing", "invoice_finance", "contract"}
GENERIC_PROJECTS = {"proposal", "proposals", "training", "ad hoc", "meeting docs", "data", "reports", "studies",
                    "03. studies", "misc", "general", "templates", "template", "new folder"}


def method_only(p: Dict[str, Any]) -> bool:
    rel = str(p.get("source_rel") or "").replace("/", "\\").lower().lstrip("\\")
    return rel.startswith(METHOD_ONLY_PREFIXES)


def usable(passages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [p for p in passages if p.get("doc_type") not in EXCLUDED_DOC_TYPES]


# Humanness: phrases and habits that make text read as machine-written (from the site review, 2026-12-19)
STOCK_PHRASES = [
    "in today's", "fast-paced", "ever-evolving", "ever-changing", "rapidly evolving", "landscape", "delve",
    "unlock", "unleash", "leverage", "seamless", "seamlessly", "robust", "cutting-edge", "state-of-the-art",
    "game-changer", "game changer", "empower", "elevate", "harness", "navigate the", "tapestry", "realm",
    "pivotal", "paramount", "furthermore", "moreover", "in conclusion", "in summary", "it's important to note",
    "it is important to note", "it's worth noting", "whether you're", "look no further", "dive into",
    "deep dive", "at the end of the day", "plays a crucial role", "crucial role", "vital role", "a testament to",
    "holistic", "synergy", "actionable insights", "data-driven decisions", "stay ahead", "ensure that",
    "embark", "journey", "transformative", "revolutionize", "streamline", "best-in-class", "world-class",
    "premier", "unparalleled", "comprehensive guide", "the power of", "not only", "rest assured",
]
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")
_TRIAD = re.compile(r"\b[\w'-]+(?: [\w'-]+)?, [\w'-]+(?: [\w'-]+)?,? and [\w'-]+", re.I)
_NUM = re.compile(r"\d+(?:[.,]\d+)?")
_CITE = re.compile(r"\[(\d+)\]")


# ---------------------------------------------------------------------------
# Knowledge base (sync; Torpedo's kb client is async for the API routes)
# ---------------------------------------------------------------------------

def kb_search(q: str, k: int = KB_K, source: Optional[str] = None) -> List[Dict[str, Any]]:
    """Vector search on kb-search (source: None | "document" | "email"). Raises when the service is down."""
    import httpx
    base = (os.getenv("KB_SEARCH_URL") or "http://127.0.0.1:8765").rstrip("/")
    params = {"q": q, "k": k, "mode": "vector", **({"source": source} if source else {})}
    r = httpx.get(f"{base}/search", params=params, timeout=30)
    r.raise_for_status()
    data = r.json()
    return list(data.get("results") or []) if isinstance(data, dict) else []


def _words(text: str) -> List[str]:
    return [w for w in re.findall(r"[a-z0-9&']+", (text or "").lower()) if w not in STOP and len(w) > 1]


def strong_passages(topic: str, passages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Passages that are really about the topic: cosine >= SIM_FLOOR when kb-search gives it,
    otherwise most of the topic's content words appear in the passage."""
    words = set(_words(topic))
    out = []
    for p in usable(passages):
        sim = p.get("sim")
        have = set(_words(p.get("text") or ""))
        share = len(words & have) / len(words) if words else 0.0
        if sim is not None:   # and at least 2 of its words ("bim for hospitals" needs both, not just "hospitals")
            ok = float(sim) >= SIM_FLOOR and share >= SIM_LEXICAL_FLOOR and len(words & have) >= min(2, len(words))
        else:
            ok = share >= LEXICAL_FLOOR
        if ok:
            out.append(p)
    return out


def vocab_for(bu: str, domain: Optional[str] = None) -> List[str]:
    return SITE_VOCAB.get((domain or "").removeprefix("www.")) or VOCAB.get(bu, [])


def on_vocab(topic: str, bu: str, domain: Optional[str] = None) -> Tuple[bool, str]:
    t = " " + re.sub(r"\s+", " ", (topic or "").lower()) + " "
    for w in OFF_TOPIC:
        if re.search(r"\b" + re.escape(w) + r"\b", t):
            return False, f"off-topic word '{w}'"
    # word endings count: "concept test" matches "concept testing", "panel" matches "panels"
    if not any(re.search(r"\b" + re.escape(v) + r"(?:s|es|ing|ed)?\b", t) for v in vocab_for(bu, domain)):
        return False, "outside the company's speciality (none of its vocabulary)"
    return True, ""


# ---------------------------------------------------------------------------
# 1. Candidates
# ---------------------------------------------------------------------------

def _norm(topic: str) -> str:
    return " ".join(sorted(set(_words(topic))))


def candidates(gd: Callable, bu: str, now: Optional[datetime] = None, *, domain: Optional[str] = None,
               search: Optional[Callable] = None) -> List[Dict[str, Any]]:
    """domain: the site the topics are for. A member site gets no B2B service gaps.
    search: kb search; when given, client mail in the knowledge base adds demand for the BU's service topics."""
    member = (domain or "").removeprefix("www.") in MEMBER_SITES
    now = now or utcnow()
    ea = gd(schema.DB)
    since = (now - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
    agg: Dict[str, Dict[str, Any]] = {}

    def add(topic: str, kind: str, demand: float, evidence: str):
        topic = re.sub(r"\s+", " ", (topic or "").strip(" ?.")).strip()
        key = _norm(topic)
        if not key or len(topic) < 6:
            return
        a = agg.setdefault(key, {"topic": topic, "demand": 0.0, "kinds": set(), "evidence": []})
        a["demand"] += demand
        a["kinds"].add(kind)
        if len(a["evidence"]) < 4:
            a["evidence"].append(evidence)

    impr: Dict[str, float] = {}
    for r in ea["gsc_queries_daily"].find({"bu": bu, "date": {"$gte": since}}, {"query": 1, "impressions": 1}):
        impr[r["query"].lower()] = impr.get(r["query"].lower(), 0.0) + float(r.get("impressions") or 0)
    for q, n in impr.items():
        if n >= MIN_IMPRESSIONS:
            add(q, "search_query", n, f"{int(n)} Google impressions in {WINDOW_DAYS} days for '{q}'")
    for g in ea["content_gaps"].find({"bu": bu, "status": "open"}):
        kind = g.get("kind")
        if kind == "client_question":
            add(g["topic"], kind, CLIENT_QUESTION_WEIGHT, "asked by a client in writing (anonymised)")
        elif kind == "query_without_matching_page":
            add(g["topic"], kind, float(g.get("impressions") or 0), f"{int(g.get('impressions') or 0)} impressions, ranking with an unrelated page")
        elif kind == "service_without_page" and not member:
            add(g["topic"], kind, CLIENT_QUESTION_WEIGHT, "a service we sell with no page of its own")
    for k in ea["keyword_volumes"].find({"bu": bu}):   # filled by a Keyword Planner import when Google Ads is connected
        add(k["keyword"], "keyword_planner", float(k.get("avg_monthly_searches") or 0) / 4,
            f"{int(k.get('avg_monthly_searches') or 0)} Google searches a month (Keyword Planner)")
    if search is not None and not member:
        from marketing.seo_plan import SEED_KEYWORDS, SERVICES
        asked = set()
        for topic in dict.fromkeys(list(SERVICES.get(bu, [])) + list(SEED_KEYWORDS.get(bu, []))):
            if _norm(topic) in asked:   # "mystery shopping" and "mystery shopping india" are one topic
                continue
            asked.add(_norm(topic))
            try:
                mails = strong_passages(topic, search(topic, KB_K, "email"))
            except Exception:
                break   # knowledge base down: rank_site records it on the first topic search
            threads = len({m.get("doc_id") for m in mails})
            if threads:
                add(topic, "client_mail", threads * CLIENT_MAIL_WEIGHT,
                    f"{threads} client mail threads in our mail pool discuss '{topic}'")
    return [{**a, "kinds": sorted(a["kinds"])} for a in agg.values()]


# ---------------------------------------------------------------------------
# 2. Already covered?
# ---------------------------------------------------------------------------

def site_titles(gd: Callable, site: Dict[str, Any]) -> List[str]:
    ea = gd(schema.DB)
    out: List[str] = []
    audit = ea["seo_audits"].find_one({"site": site["domain"]}, sort=[("started_at", -1)]) or {}
    for p in audit.get("page_rows") or []:
        h1 = p.get("h1") or []
        out.append(" ".join([str(p.get("title") or ""), " ".join(h1) if isinstance(h1, list) else str(h1),
                             re.sub(r"[-_/.]", " ", str(p.get("url") or ""))]))
    try:
        dom = re.escape(site["domain"].removeprefix("www."))
        for post in gd("marketing_db")["posts"].find({"published_url": {"$regex": dom}}, {"title": 1, "published_url": 1}):
            out.append(f"{post.get('title') or ''} {re.sub(r'[-_/.]', ' ', post.get('published_url') or '')}")
    except Exception:
        pass
    for d in ea["growth_proposals"].find({"site": site["domain"], "source": "demand",
                                          "status": {"$in": ["proposed", "approved", "drafting", "published", "deployed"]}}):
        out.append(str(d.get("title") or ""))
    return out


def covered(topic: str, titles: List[str]) -> Optional[str]:
    """The page title that already answers the topic, or None. A page covers it when it holds
    at least 80% of the topic's content words."""
    words = set(_words(topic))
    if not words:
        return None
    for t in titles:
        have = set(_words(t))
        if len(words & have) / len(words) >= 0.8:
            return t.strip()[:120]
    return None


# ---------------------------------------------------------------------------
# 3. Humanness
# ---------------------------------------------------------------------------

def humanness(text: str) -> Dict[str, Any]:
    """Score 0-100 (higher = reads more like a person wrote it) with the reasons it lost points."""
    body = re.sub(r"\[(\d+)\]", "", text or "")
    low = body.lower()
    words = re.findall(r"[A-Za-z0-9'’-]+", body)
    n_words = max(len(words), 1)
    sentences = [s for s in _SENT.split(re.sub(r"\s+", " ", re.sub(r"^#+ .*$", "", body, flags=re.M))) if len(s.split()) >= 3]
    problems: List[str] = []
    score = 100.0

    stock = sorted({p for p in STOCK_PHRASES if p in low})
    if stock:
        score -= min(30, 6 * len(stock))
        problems.append("stock phrases: " + ", ".join(stock[:8]))
    dashes = body.count("—") + body.count(" -- ")
    per_k = dashes * 1000 / n_words
    if per_k > 3:
        score -= min(12, 3 * (per_k - 3))
        problems.append(f"{dashes} em dashes ({per_k:.1f} per 1,000 words; keep under 3)")
    triads = len(_TRIAD.findall(body))
    if sentences and triads / len(sentences) > 0.15:
        score -= min(12, 40 * (triads / len(sentences) - 0.15))
        problems.append(f"{triads} 'x, y and z' lists in {len(sentences)} sentences")
    if len(sentences) >= 6:
        lens = [len(s.split()) for s in sentences]
        cv = statistics.pstdev(lens) / (statistics.mean(lens) or 1)
        if cv < 0.35:
            score -= min(15, 50 * (0.35 - cv))
            problems.append(f"sentences all about the same length (variation {cv:.2f}; aim above 0.35)")
        openers = [s.split()[0].lower() for s in sentences]
        top = max(set(openers), key=openers.count)
        if openers.count(top) / len(openers) > 0.2 and openers.count(top) >= 3:
            score -= 6
            problems.append(f"{openers.count(top)} sentences start with '{top}'")
    bullets = len(re.findall(r"^\s*[-*•] ", text or "", flags=re.M))
    paras = max(len([p for p in re.split(r"\n\s*\n", text or "") if p.strip()]), 1)
    if bullets > 2.5 * paras:
        score -= 8
        problems.append(f"{bullets} bullet points for {paras} paragraphs: more prose, fewer lists")
    if re.search(r"\b(in conclusion|to sum up|in summary|overall,)", low):
        score -= 5
        problems.append("a summary ending ('In conclusion' / 'Overall')")
    if sentences:
        specific = sum(1 for s in sentences if _NUM.search(s) or re.search(r"(?<!^)\b[A-Z][a-z]{2,}", s[1:]))
        share = specific / len(sentences)
        if share < 0.3:
            score -= min(15, 50 * (0.3 - share))
            problems.append(f"only {share:.0%} of sentences carry a specific (number, place, named method)")
    return {"score": max(0, round(score)), "problems": problems, "words": n_words}


# ---------------------------------------------------------------------------
# 4. Draft
# ---------------------------------------------------------------------------

BRAND = {"SFW": "Survey Fieldwork", "COGENTIX": "Cogentix Research", "BIM": "BIM Wave Solutions"}

SYSTEM = (
    "You write one blog article for {brand}'s website. Readers: {reader}. "
    "Write ONLY from the numbered sources: the company's notes, documents and anonymised client mail. Every "
    "factual sentence ends with the number of the source it comes from, like [3]. Sources marked METHOD REFERENCE "
    "come from past work for other organisations: explain the method they describe in your own words, but never "
    "use their numbers, results, brands, product names or project details, and never present them as our project. "
    "Never add a fact, number, client, place or claim that is not in a source; if the sources do not cover a "
    "point, leave the point out. Never name a client, a person, or any company from the sources: write "
    "'a beverage brand', 'a UK agency' instead. "
    "Voice: an experienced researcher explaining how the work is really done, to a colleague. Plain words. "
    "Concrete details from the sources (how many interviews, which cities, how long fieldwork took, what went "
    "wrong and how it was fixed) beat general statements. Vary sentence length; some short. Prose, not lists, "
    "except where a real sequence of steps needs one. No headings that only say 'Introduction' or 'Conclusion', "
    "no summary paragraph at the end. "
    "Never use: {banned}. No em dashes. Avoid 'x, y and z' lists of three. "
    "Structure (AI search engines and Google quote the passage that answers a question directly): open with a "
    "2-3 sentence paragraph (under 60 words) that answers the topic outright. Then 2-4 H2 headings, each phrased "
    "as a question a buyer would ask (ending in '?'), with the answer in the first sentence under it and the detail "
    "after. Finish with '## Frequently asked questions' and three short questions as H3, each answered in one or "
    "two cited sentences. "
    "Title under 60 characters, meta description 120-155 characters, body 700-1,200 words in Markdown. "
    "Return JSON only, matching the schema."
)
READER = {"COGENTIX": "research buyers at brands and agencies", "SFW": "research agencies buying sample and fieldwork, "
          "or survey panel members, whichever the topic is about", "BIM": "architects, contractors and MEP engineers"}
DRAFT_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "meta_description": {"type": "string"},
        "slug": {"type": "string"},
        "body_markdown": {"type": "string"},
    },
    "required": ["title", "meta_description", "slug", "body_markdown"],
}


def _anon(text: str) -> str:
    from marketing.seo_plan import anonymise
    return anonymise(text)


def sources_block(passages: List[Dict[str, Any]]) -> str:
    out = []
    for i, p in enumerate(passages, 1):
        kind = "client mail (anonymised)" if p.get("source") == "email" else (p.get("doc_type") or "document")
        if method_only(p):
            kind = "METHOD REFERENCE: method only, no numbers, results, brands or project details"
        out.append(f"[{i}] ({kind}{', ' + str(p['year']) if p.get('year') else ''})\n{_anon(str(p.get('text') or ''))[:1800]}")
    return "\n\n---\n\n".join(out)


def check_draft(d: Dict[str, Any], passages: List[Dict[str, Any]], bu: str) -> List[str]:
    """Problems a draft must not have. Empty list = acceptable."""
    body = str(d.get("body_markdown") or "")
    probs: List[str] = []
    cites = [int(n) for n in _CITE.findall(body)]
    if not cites:
        probs.append("no source citations")
    bad = sorted({n for n in cites if n < 1 or n > len(passages)})
    if bad:
        probs.append(f"cites sources that do not exist: {bad}")
    src_text = " ".join(str(p.get("text") or "") for p in passages if not method_only(p))   # numbers: own material only
    src_nums = set(_NUM.findall(src_text.replace(",", "")))
    invented = sorted({n for n in _NUM.findall(re.sub(r"\[\d+\]", "", body).replace(",", ""))
                       if n not in src_nums and not (len(n) == 4 and n.startswith("20"))})
    if invented:
        probs.append(f"numbers not in any source: {invented[:8]}")
    names = {str(p.get(k)).strip() for p in passages for k in ("counterparty", "project") if p.get(k)}
    names = {n for n in names if n.lower() not in GENERIC_PROJECTS}
    leaked = sorted(n for n in names if len(n) > 3 and re.search(r"\b" + re.escape(n) + r"\b", body, re.I))
    if leaked:
        probs.append(f"names a client or project from the sources: {leaked[:5]}")
    try:
        from marketing import content
        probs += content.check_claims(body, bu)
    except Exception:
        logger.debug("check_claims unavailable", exc_info=True)
    if len(str(d.get("title") or "")) > 60:
        probs.append("title longer than 60 characters")
    probs += structure_problems(body)
    return probs


def structure_problems(body: str) -> List[str]:
    """Answer-first structure: a short opening answer, question headings, an FAQ."""
    out: List[str] = []
    paras = [p.strip() for p in re.split(r"\n\s*\n", body or "") if p.strip()]
    first = next((p for p in paras if not p.startswith("#")), "")
    if len(first.split()) > 70:
        out.append(f"opening paragraph has {len(first.split())} words: answer the topic in under 60")
    h2 = re.findall(r"^##\s+(.+)$", body or "", flags=re.M)
    questions = [h for h in h2 if h.strip().endswith("?")]
    if len(questions) < 2:
        out.append("use at least 2 H2 headings phrased as buyer questions (ending in '?')")
    if not re.search(r"^##\s+Frequently asked questions", body or "", flags=re.M | re.I) or \
            len(re.findall(r"^###\s+.+\?\s*$", body or "", flags=re.M)) < 3:
        out.append("end with '## Frequently asked questions' and three H3 questions")
    return out


def draft(topic: Dict[str, Any], passages: List[Dict[str, Any]], bu: str, *, ladder_run=None) -> Dict[str, Any]:
    """{status, draft, problems, human}. status: ok | flagged (kept, problems listed) | failed."""
    if ladder_run is None:
        from platform_core import ladder
        ladder_run = ladder.run
    try:
        from marketing import content
        voice = (content.BRAND_VOICE_DRAFTS.get(bu) or {})
    except Exception:
        voice = {}
    banned = ", ".join(STOCK_PHRASES[:40] + list(voice.get("banned_claims") or []))
    system = SYSTEM.format(brand=BRAND.get(bu, bu), reader=READER.get(bu, "buyers"), banned=banned)
    body = f"Topic people are asking about: {topic['topic']}\n\nSOURCES\n\n{sources_block(passages)}"
    result, problems, human = None, [], {"score": 0, "problems": []}
    for attempt in range(2):
        res = ladder_run(task="demand_article", system=system, body=body, schema=DRAFT_SCHEMA, tiers=["haiku", "sonnet"],
                         ref={"collection": "marketing.demand_topics", "id": topic["topic"][:80]}, bu=bu,
                         code_check=lambda data, _clean=None: [] if data and data.get("body_markdown") else ["empty answer"])
        if res.get("status") != "ok" or not res.get("data"):
            return {"status": res.get("status") or "failed", "draft": result, "problems": problems, "human": human,
                    "skipped_by_claude": res.get("skipped_by_claude")}
        result = res["data"]
        problems = check_draft(result, passages, bu)
        human = humanness(result.get("body_markdown") or "")
        if not problems and human["score"] >= HUMAN_MIN_SCORE:
            return {"status": "ok", "draft": result, "problems": [], "human": human}
        body = (f"Topic people are asking about: {topic['topic']}\n\nSOURCES\n\n{sources_block(passages)}\n\n"
                f"YOUR PREVIOUS DRAFT\n\n{result.get('body_markdown')}\n\nREWRITE IT. Fix every problem:\n- "
                + "\n- ".join(problems + human["problems"]))
    return {"status": "flagged", "draft": result, "problems": problems, "human": human}


# ---------------------------------------------------------------------------
# 5. Run
# ---------------------------------------------------------------------------

def rank_site(gd: Callable, site: Dict[str, Any], now: Optional[datetime] = None, *, search=kb_search) -> Dict[str, Any]:
    """Ranked, filtered topics for one site (no drafting). Every dropped topic carries its reason."""
    bu = site.get("bu")
    titles = site_titles(gd, site)
    kept, dropped, kb_down = [], [], False
    for c in sorted(candidates(gd, bu, now, domain=site["domain"], search=search), key=lambda c: -c["demand"]):
        ok, why = on_vocab(c["topic"], bu, site["domain"])
        if not ok:
            dropped.append({"topic": c["topic"], "reason": why})
            continue
        page = covered(c["topic"], titles)
        if page:
            dropped.append({"topic": c["topic"], "reason": f"already covered by: {page}"})
            continue
        if kb_down:
            dropped.append({"topic": c["topic"], "reason": "knowledge base unavailable"})
            continue
        words = set(_words(c["topic"]))
        twin = next((k for k in kept if words <= set(_words(k["topic"])) or set(_words(k["topic"])) <= words), None)
        if twin:   # "customer satisfaction" vs "customer satisfaction survey india": one article, more demand
            twin["demand"] += c["demand"]
            twin["score"] = round(twin["demand"] * twin["depth"], 1)
            twin["evidence"] = (twin["evidence"] + c["evidence"])[:6]
            dropped.append({"topic": c["topic"], "reason": f"same topic as '{twin['topic']}' (demand added there)"})
            continue
        try:
            strong = strong_passages(c["topic"], search(c["topic"]))
        except Exception as e:
            logger.warning("kb-search failed: %s", type(e).__name__)
            kb_down = True
            dropped.append({"topic": c["topic"], "reason": "knowledge base unavailable"})
            continue
        if len(strong) < MIN_PASSAGES:
            dropped.append({"topic": c["topic"], "reason": f"only {len(strong)} strong passages in our own documents (need {MIN_PASSAGES})"})
            continue
        depth = min(len(strong), 10) / 10
        kept.append({**c, "passages": strong[:10], "depth": depth, "score": round(c["demand"] * depth, 1)})
    kept.sort(key=lambda c: -c["score"])
    return {"site": site["domain"], "bu": bu, "kept": kept, "dropped": dropped, "kb_down": kb_down}


def run_site(gd: Callable, site: Dict[str, Any], now: Optional[datetime] = None, *, search=kb_search,
             ladder_run=None, drafts: int = DRAFTS_PER_SITE) -> Dict[str, Any]:
    now = now or utcnow()
    ranked = rank_site(gd, site, now, search=search)
    ea = gd(schema.DB)
    col = ea["demand_topics"]
    for c in ranked["kept"]:
        col.update_one({"site": site["domain"], "key": _norm(c["topic"])},
                       {"$set": {"topic": c["topic"], "bu": site.get("bu"), "demand": c["demand"], "kinds": c["kinds"],
                                 "evidence": c["evidence"], "depth": c["depth"], "score": c["score"],
                                 "passage_ids": [p.get("id") for p in c["passages"]], "seen_at": now},
                        "$setOnInsert": {"status": "open", "created_at": now}}, upsert=True)
    # topics parked for thin sources come back after THIN_SOURCES_DAYS (the knowledge base grows)
    col.update_many({"site": site["domain"], "status": "thin_sources", "thin_until": {"$lt": now}},
                    {"$set": {"status": "open"}})
    made = []
    for c in ranked["kept"]:
        if len(made) >= drafts:
            break
        doc = col.find_one({"site": site["domain"], "key": _norm(c["topic"])}) or {}
        if doc.get("status") != "open":
            continue
        res = draft(c, c["passages"], site.get("bu"), ladder_run=ladder_run)
        if not res.get("draft"):
            upd = {"last_attempt": now, "last_status": res["status"]}
            if res.get("skipped_by_claude"):   # the writer said the sources can't carry an article: stop asking daily
                upd.update(status="thin_sources", thin_reason=res["skipped_by_claude"],
                           thin_until=now + timedelta(days=THIN_SOURCES_DAYS))
            col.update_one({"_id": doc.get("_id")}, {"$set": upd})
            continue
        d = res["draft"]
        from marketing import growth
        flagged = res["status"] != "ok"
        evidence = list(c["evidence"]) + [f"{len(c['passages'])} passages from our own documents",
                                         f"humanness {res['human']['score']}/100"]
        if flagged:
            evidence += ["NEEDS EDITING: " + p for p in (res["problems"] + res["human"]["problems"])]
        growth.store(gd, site, now.strftime("%Y%m%d%H%M%S") + "-demand-" + site["domain"], [{
            "type": "new_article", "url": f"https://{site['domain']}/blog/{re.sub(r'[^a-z0-9-]', '', str(d.get('slug') or '').lower())}.html",
            "title": d["title"], "before": "",
            "after": f"Meta description: {d['meta_description']}\n\n{d['body_markdown']}",
            "evidence": evidence, "rationale": f"People ask about '{c['topic']}' and the site has no page on it. "
                                               "Written only from our own documents; citations [n] map to the sources list.",
            "metric": "Search Console impressions and clicks for the topic, 28 days after publishing",
            "source": "demand"}])
        col.update_one({"_id": doc.get("_id")}, {"$set": {"status": "drafted", "drafted_at": now, "flagged": flagged,
                                                          "human_score": res["human"]["score"]}})
        made.append({"topic": c["topic"], "title": d["title"], "flagged": flagged, "human": res["human"]["score"]})
    ea["demand_runs"].insert_one({"site": site["domain"], "bu": site.get("bu"), "at": now, "kept": len(ranked["kept"]),
                                  "dropped": ranked["dropped"][:200], "kb_down": ranked["kb_down"], "drafted": made})
    return {"site": site["domain"], "kept": len(ranked["kept"]), "dropped": len(ranked["dropped"]),
            "kb_down": ranked["kb_down"], "drafted": made}


def run_all(gd: Callable, now: Optional[datetime] = None, **kw) -> List[Dict[str, Any]]:
    from marketing import growth
    return [run_site(gd, s, now, **kw) for s in growth.sites(gd) if s.get("bu") in VOCAB]


if __name__ == "__main__":
    from database import get_database
    from marketing import growth
    for s in growth.sites(get_database):
        if s.get("bu") not in VOCAB:
            continue
        r = rank_site(get_database, s)
        print(f"\n== {r['site']} ({r['bu']}): {len(r['kept'])} topics kept, {len(r['dropped'])} dropped"
              + ("  [knowledge base unavailable]" if r["kb_down"] else ""))
        for c in r["kept"][:15]:
            print(f"  {c['score']:>8}  {c['topic']}  ({', '.join(c['kinds'])}; {len(c['passages'])} passages)")
        for d in r["dropped"][:10]:
            print(f"     drop  {d['topic']}: {d['reason']}")
