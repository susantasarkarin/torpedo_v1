"""Demand finder: speciality guard, coverage, knowledge-base depth, humanness, draft checks, run."""
from datetime import datetime, timedelta

from marketing import demand as D
from tests._fakemongo import FakeDB

NOW = datetime(2026, 12, 19, 5, 0)
SITE = {"domain": "cogentixresearch.com", "bu": "COGENTIX", "key": "cogentixresearch.com"}


def world():
    d = {"email_automation": FakeDB(), "marketing_db": FakeDB()}
    return d, (lambda n: d[n])


def gsc(ea, q, impr, bu="COGENTIX", days=4):
    for i in range(1, days + 1):
        ea["gsc_queries_daily"].insert_one({"bu": bu, "query": q, "page": "https://cogentixresearch.com/",
                                            "date": (NOW - timedelta(days=i)).strftime("%Y-%m-%d"), "impressions": impr})


def passages(n, sim=0.75, text="Mystery shopping in Pune used 40 visits across 8 stores over 10 days."):
    return [{"id": f"c{i}", "doc_id": f"d{i}", "source": "document", "doc_type": "report", "text": text, "sim": sim}
            for i in range(n)]


def test_speciality_guard():
    assert D.on_vocab("mystery shopping cost india", "COGENTIX")[0]
    ok, why = D.on_vocab("cogentix research salary", "COGENTIX")
    assert not ok and "salary" in why
    ok, why = D.on_vocab("best pizza in bangalore", "COGENTIX")
    assert not ok and "speciality" in why
    assert not D.on_vocab("survey panel login", "SFW")[0]


def test_strong_passages_cosine_and_lexical_fallback():
    assert len(D.strong_passages("mystery shopping", passages(5, sim=0.75))) == 5
    assert D.strong_passages("mystery shopping", passages(5, sim=0.6)) == []
    # high cosine but none of the topic's words (bge-small rates unrelated text ~0.74): not strong
    assert D.strong_passages("football world cup", passages(5, sim=0.74)) == []
    hosp = [{"text": "Patient journeys in hospitals across Delhi", "sim": 0.8}]
    assert D.strong_passages("bim for hospitals", hosp) == []
    assert len(D.strong_passages("bim for hospitals", [{"text": "BIM model for two hospitals", "sim": 0.8}])) == 1
    no_sim = [{"text": "Mystery shopping programme for a retailer"}, {"text": "Brand tracking waves"}]
    assert len(D.strong_passages("mystery shopping", no_sim)) == 1


def test_covered():
    titles = ["Mystery Shopping Services in India | Cogentix Research"]
    assert D.covered("mystery shopping india", titles)
    assert D.covered("conjoint analysis sample size", titles) is None


def test_humanness_penalises_ai_habits():
    ai = ("In today's fast-paced landscape, brands must leverage seamless insights. "
          "Research helps brands grow and thrive in markets. Research helps teams plan and act on data. "
          "Research helps leaders decide and invest with care. Research helps agencies deliver value daily. "
          "Research helps everyone — truly — unlock potential. In conclusion, research matters.")
    human = ("We ran 40 mystery shops in Pune last March. Eight stores. Two of them failed the greeting check on "
             "every visit, which surprised the client because their own audit had scored them highest. "
             "Shoppers went in pairs on weekends, when staffing was thinnest, and recorded wait times on a "
             "stopwatch rather than guessing. The fix was a rota change, not training.")
    a, h = D.humanness(ai), D.humanness(human)
    assert h["score"] > a["score"]
    assert a["score"] < D.HUMAN_MIN_SCORE and any("stock phrases" in p for p in a["problems"])
    assert h["score"] >= D.HUMAN_MIN_SCORE


def test_check_draft():
    src = passages(3)
    src[0]["counterparty"] = "Acme Foods"
    good = {"title": "What 40 mystery shops in Pune taught us", "body_markdown": GOOD_BODY}
    assert D.check_draft(good, src, "COGENTIX") == []
    bad = {"title": "x", "body_markdown": "Acme Foods saw 73 visits [9]."}
    probs = " | ".join(D.check_draft(bad, src, "COGENTIX"))
    assert "do not exist" in probs and "73" in probs and "Acme Foods" in probs


def fake_ladder(answers):
    calls = []

    def run(**kw):
        calls.append(kw)
        return {"status": "ok", "data": answers[min(len(calls) - 1, len(answers) - 1)]}
    run.calls = calls
    return run


GOOD_BODY = ("We ran 40 visits across 8 stores in Pune and finished in 10 days [1].\n\n"
             "## How were the visits run?\n\nShoppers went on weekends, when staffing in Pune was thinnest, and timed every wait [1].\n\n"
             "## What did the visits find?\n\nTwo stores failed the greeting check on each visit [3]. The fix was a rota change [2].\n\n"
             "## Frequently asked questions\n\n### How many visits?\n\n40 visits [1].\n\n"
             "### How long did fieldwork take?\n\n10 days [2].\n\n### How many stores?\n\n8 stores [1].")


def test_run_site_ranks_filters_drafts_and_stores():
    d, gd = world()
    ea = d["email_automation"]
    gsc(ea, "mystery shopping cost india", 50)        # 200 impressions: in speciality, not covered
    gsc(ea, "cogentix research salary", 500)          # off-topic
    gsc(ea, "brand tracking study", 40)               # covered by a page below
    gsc(ea, "conjoint analysis healthcare", 40)       # no material in the knowledge base
    ea["seo_audits"].insert_one({"site": SITE["domain"], "started_at": NOW,
                                 "page_rows": [{"url": "https://cogentixresearch.com/brand-tracking.html",
                                                "title": "Brand tracking study design", "h1": ["Brand tracking"]}]})
    ea["content_gaps"].insert_one({"bu": "COGENTIX", "kind": "client_question", "status": "open",
                                   "topic": "How long does mystery shopping fieldwork take?"})

    def search(q, k=12, source=None):
        if source == "email":
            return []
        return passages(6) if "mystery" in q else passages(1)

    ladder = fake_ladder([{"title": "What 40 mystery shops in Pune taught us", "slug": "mystery-shopping-pune",
                           "meta_description": "m" * 130, "body_markdown": GOOD_BODY}])
    rep = D.run_site(gd, SITE, NOW, search=search, ladder_run=ladder, drafts=1)
    reasons = {x["topic"]: x["reason"] for x in ea["demand_runs"].docs[0]["dropped"]}
    assert "salary" in reasons["cogentix research salary"]
    assert "already covered" in reasons["brand tracking study"]
    assert "strong passages" in reasons["conjoint analysis healthcare"]
    assert rep["kept"] == 2 and len(rep["drafted"]) == 1
    assert ladder.calls[0]["task"] == "demand_article" and ladder.calls[0]["tiers"][0] == "haiku"
    prop = ea["growth_proposals"].docs[0]
    assert prop["type"] == "new_article" and prop["source"] == "demand" and prop["status"] == "proposed"
    assert prop["url"] == "https://cogentixresearch.com/blog/mystery-shopping-pune.html"
    assert "[1]" in prop["after"]
    # the drafted topic is not drafted again tomorrow
    rep2 = D.run_site(gd, SITE, NOW + timedelta(days=1), search=search, ladder_run=ladder, drafts=1)
    assert [x["topic"] for x in rep2["drafted"]] != [x["topic"] for x in rep["drafted"]]


def test_flagged_after_failed_rewrite_and_kb_down():
    d, gd = world()
    gsc(d["email_automation"], "mystery shopping cost india", 50)
    bad = {"title": "Unlock seamless mystery shopping", "slug": "x", "meta_description": "m",
           "body_markdown": "In today's fast-paced landscape, leverage robust insights [1]."}
    ladder = fake_ladder([bad, bad])
    rep = D.run_site(gd, SITE, NOW, search=lambda q, k=12, source=None: [] if source else passages(6), ladder_run=ladder)
    assert len(ladder.calls) == 2 and "REWRITE" in ladder.calls[1]["body"]
    assert rep["drafted"][0]["flagged"]
    assert any(e.startswith("NEEDS EDITING") for e in d["email_automation"]["growth_proposals"].docs[0]["evidence"])

    d, gd = world()
    gsc(d["email_automation"], "mystery shopping cost india", 50)

    def down(q, k=12, source=None):
        raise ConnectionError("kb-search down")
    rep = D.run_site(gd, SITE, NOW, search=down, ladder_run=fake_ladder([bad]))
    assert rep["kb_down"] and rep["kept"] == 0 and rep["drafted"] == []


def test_word_endings_and_member_site():
    assert D.on_vocab("concept testing", "COGENTIX")[0]
    assert D.on_vocab("how to redeem points for gift cards", "SFW", "surveyfieldwork.com")[0]
    assert not D.on_vocab("data processing", "SFW", "surveyfieldwork.com")[0]
    assert D.on_vocab("data processing", "SFW", "business.surveyfieldwork.com")[0]
    d, gd = world()
    d["email_automation"]["content_gaps"].insert_one({"bu": "SFW", "kind": "service_without_page", "status": "open",
                                                      "topic": "data processing"})
    assert D.candidates(gd, "SFW", NOW, domain="surveyfieldwork.com") == []
    assert [c["topic"] for c in D.candidates(gd, "SFW", NOW, domain="business.surveyfieldwork.com")] == ["data processing"]


def test_client_mail_in_the_mail_pool_adds_demand():
    d, gd = world()
    seen = []

    def search(q, k=12, source=None):
        seen.append(source)
        if source == "email" and "mystery" in q:
            return [dict(p, doc_id=f"t{i}", source="email") for i, p in enumerate(passages(4))]
        return []
    cands = {c["topic"]: c for c in D.candidates(gd, "COGENTIX", NOW, domain="cogentixresearch.com", search=search)}
    assert "email" in seen
    m = cands["mystery shopping"]
    assert m["kinds"] == ["client_mail"] and m["demand"] == 4 * D.CLIENT_MAIL_WEIGHT
    # the member site never reads client mail
    seen.clear()
    assert D.candidates(gd, "SFW", NOW, domain="surveyfieldwork.com", search=search) == [] and seen == []


def test_near_duplicate_topics_merge():
    d, gd = world()
    gsc(d["email_automation"], "customer satisfaction survey", 50)
    gsc(d["email_automation"], "customer satisfaction survey cost", 20)
    r = D.rank_site(gd, SITE, NOW, search=lambda q, k=12, source=None: [] if source else passages(6, text="customer satisfaction survey cost"))
    assert [c["topic"] for c in r["kept"]] == ["customer satisfaction survey"]
    assert r["kept"][0]["demand"] == 280


def test_gfk_material_is_method_only_and_commercial_docs_unused():
    gfk = {"source": "document", "doc_type": "report", "sim": 0.8, "project": "GODREJ",
           "source_rel": "01. GFK Share Drive\\share drive\\Shweta Team\\GODREJ\\Track.docx",
           "text": "Brand tracking for GODREJ used 1,200 interviews per wave in 8 cities."}
    own = {"source": "email", "doc_type": "email_thread", "sim": 0.8, "text": "We ran brand tracking with 300 interviews."}
    cost = {"source": "document", "doc_type": "costing", "sim": 0.9, "text": "Brand tracking cost sheet 4.50 per complete."}
    assert D.method_only(gfk) and not D.method_only(own)
    assert len(D.strong_passages("brand tracking", [gfk, own, cost])) == 2      # the costing sheet is never used
    assert "METHOD REFERENCE" in D.sources_block([gfk, own]).split("---")[0]
    probs = " | ".join(D.check_draft({"title": "t", "body_markdown": "Waves had 1,200 interviews [1]. We used 300 [2]."},
                                     [gfk, own], "COGENTIX"))
    assert "1200" in probs and "300" not in probs                                # GfK numbers may not be used
    assert "GODREJ" in " | ".join(D.check_draft({"title": "t", "body_markdown": "Godrej tracked its brand [1]."}, [gfk, own], "COGENTIX"))
    generic = dict(own, project="Training")
    assert not [p for p in D.check_draft({"title": "t", "body_markdown": "Training matters for 300 interviews [1]."},
                                         [generic], "COGENTIX") if "names a client" in p]


def test_answer_first_structure_is_required():
    assert D.structure_problems(GOOD_BODY) == []
    probs = " | ".join(D.structure_problems("## Introduction\n\n" + "word " * 90 + "[1]"))
    assert "opening paragraph" in probs and "buyer questions" in probs and "Frequently asked" in probs


def test_topic_the_writer_refused_is_parked_then_comes_back():
    d, gd = world()
    ea = d["email_automation"]
    gsc(ea, "mystery shopping cost india", 50)
    calls = []

    def refused(**kw):
        calls.append(kw)
        return {"status": "failed", "data": None, "skipped_by_claude": "sources too thin for 700 words"}

    search = lambda q, k=12, source=None: [] if source else passages(6)   # noqa: E731
    D.run_site(gd, SITE, NOW, search=search, ladder_run=refused, drafts=1)
    topic = ea["demand_topics"].find_one({"key": D._norm("mystery shopping cost india")})
    assert topic["status"] == "thin_sources" and "thin" in topic["thin_reason"]
    D.run_site(gd, SITE, NOW + timedelta(days=1), search=search, ladder_run=refused, drafts=1)
    assert len(calls) == 1                              # not asked again the next day
    D.run_site(gd, SITE, NOW + timedelta(days=D.THIN_SOURCES_DAYS + 1), search=search, ladder_run=refused, drafts=1)
    topic = ea["demand_topics"].find_one({"key": D._norm("mystery shopping cost india")})
    assert topic["status"] == "open"                    # back in play once the parking period is over
