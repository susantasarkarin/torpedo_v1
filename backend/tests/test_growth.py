"""Growth engine (2026-12-07): rules, grounded Claude proposals, approval, local-only publish."""
import json
import os
import subprocess
from datetime import datetime, timedelta

import pytest
from bson import ObjectId

from marketing import growth

SITE = {"domain": "cogentixresearch.com", "bu": "COGENTIX", "key": "cogentixresearch.com"}
NOW = datetime(2026, 12, 7, 4, 0)


class Cursor(list):
    def sort(self, *a, **k):
        return self

    def limit(self, n):
        return Cursor(self[:n])


class Col:
    def __init__(self):
        self.docs = []

    def find(self, flt=None, projection=None):
        return Cursor(dict(d) for d in self.docs if all(d.get(k) == v for k, v in (flt or {}).items()))

    def find_one(self, flt, projection=None):
        for d in self.docs:
            if all(d.get(k) == v for k, v in flt.items()):
                return dict(d)
        return None

    def insert_one(self, doc):
        doc = dict(doc)
        doc.setdefault("_id", ObjectId())
        self.docs.append(doc)
        return doc

    def update_one(self, flt, update):
        for d in self.docs:
            if all(d.get(k) == v for k, v in flt.items()):
                d.update(update.get("$set", {}))
                for k, v in update.get("$inc", {}).items():
                    d[k] = d.get(k, 0) + v
                return


class DB(dict):
    def __missing__(self, name):
        self[name] = Col()
        return self[name]


@pytest.fixture
def gd():
    db = DB()
    return lambda name: db


def row(page, query, pos, imp, clicks=0):
    return {"page": page, "query": query, "position": pos, "impressions": imp, "clicks": clicks,
            "ctr": clicks / imp if imp else 0}


GSC = [
    row("https://cogentixresearch.com/market-research-india", "market research india", 12.4, 900, 10),   # page 2
    row("https://cogentixresearch.com/market-research-india", "online survey panel india", 14.0, 300, 2),
    row("https://cogentixresearch.com/about", "cogentix research", 1.2, 400, 180),                       # healthy
    row("https://cogentixresearch.com/services", "b2b survey firms", 4.0, 600, 4),                       # low CTR
    row("https://cogentixresearch.com/services", "b2b survey firms", 4.0, 60, 0),
    row("https://cogentixresearch.com/blog/x", "ai market research tools", 35.0, 500, 0),              # query gap
    row("https://cogentixresearch.com/about", "tiny query", 3.0, 5, 0),                                 # noise
]

ROBOTS_BLOCKING_AI_SEARCH = """User-agent: *
Allow: /

User-agent: GPTBot
Disallow: /

User-agent: ClaudeBot
Disallow: /

User-agent: OAI-SearchBot
Disallow: /
"""


# --- rules -------------------------------------------------------------------

def test_page2_and_low_ctr_and_gaps_found():
    gaps = growth.find_gaps({"gsc": GSC, "robots_txt": ""})
    urls = [p["url"] for p in gaps["page2"]]
    assert "https://cogentixresearch.com/market-research-india" in urls
    assert "https://cogentixresearch.com/about" not in urls                      # ranks #1, not page 2
    low = [p["url"] for p in gaps["low_ctr"]]
    assert "https://cogentixresearch.com/services" in low                        # 600 imp, ~0.7% CTR
    assert any(g["query"] == "ai market research tools" for g in gaps["query_gaps"])
    assert not any(g["query"] == "tiny query" for g in gaps["query_gaps"])      # below MIN_IMPRESSIONS


def test_page_position_is_impression_weighted():
    pages = growth._pages([row("p", "a", 2.0, 100), row("p", "b", 10.0, 300)])
    assert pages["p"]["position"] == 8.0 and pages["p"]["impressions"] == 400


def test_ai_crawler_access_reads_groups_and_star_default():
    f = {x["bot"]: x["blocked"] for x in growth.ai_crawler_access(ROBOTS_BLOCKING_AI_SEARCH)}
    assert f["OAI-SearchBot"] and f["GPTBot"] and f["ClaudeBot"]
    assert not f["PerplexityBot"]          # no group of its own and * allows everything
    assert not f["Google-Extended"]


def test_star_disallow_blocks_everyone_without_own_group():
    f = {x["bot"]: x["blocked"] for x in growth.ai_crawler_access("User-agent: *\nDisallow: /\n")}
    assert all(f.values())


def test_rule_proposal_for_blocked_search_bots_only():
    gaps = growth.find_gaps({"gsc": [], "robots_txt": ROBOTS_BLOCKING_AI_SEARCH})
    props = growth.rule_proposals(SITE, gaps)
    assert len(props) == 1 and props[0]["type"] == "robots_policy"
    assert "OAI-SearchBot" in props[0]["after"] and "GPTBot" not in props[0]["after"]
    assert growth.rule_proposals(SITE, growth.find_gaps({"gsc": [], "robots_txt": "User-agent: *\nAllow: /\n"})) == []


# --- Claude proposals: grounded or dropped -------------------------------------

def _brief():
    gaps = growth.find_gaps({"gsc": GSC, "robots_txt": ""})
    return growth.brief(SITE, {"window": {"start": "a", "end": "b"}, "gsc": GSC, "tracker": {"page_view": 206},
                               "seo_issues": [{"code": "title_length", "count": 50}], "sources": {}}, gaps)


def _page2_numbers():
    p = _brief()["page2"][0]
    return p["position"], p["impressions"]


def test_numbers_must_be_in_brief():
    b = json.dumps(_brief(), default=str)
    pos, imp = _page2_numbers()
    good = {"evidence": [f"market research india ranks {pos} with {imp} impressions"], "metric": "clicks"}
    bad = {"evidence": ["market research india ranks 9.9"], "metric": "clicks"}
    assert growth.numbers_grounded(good, b)
    assert not growth.numbers_grounded(bad, b)


def test_propose_keeps_grounded_and_drops_invented():
    def fake_ladder(**kw):
        assert kw["task"] == "growth_content" and kw["tiers"] == ["sonnet"]
        assert len(kw["body"]) <= growth.MAX_BRIEF_CHARS
        return {"status": "ok", "data": {"proposals": [
            {"type": "title", "url": "https://cogentixresearch.com/market-research-india", "title": "Title fix",
             "after": "Market research in India | Cogentix",
             "evidence": [f"ranks {_page2_numbers()[0]} on {_page2_numbers()[1]} impressions"],
             "rationale": "page 2", "metric": "clicks"},
            {"type": "title", "url": "https://cogentixresearch.com/x", "title": "Invented",
             "after": "x", "evidence": ["ranks 2.1"], "rationale": "r", "metric": "m"},
            {"type": "update_page", "url": "https://evil.example.com/", "title": "Off-site", "after": "y",
             "evidence": [f"ranks {_page2_numbers()[0]}"], "rationale": "r", "metric": "m"},
        ]}}
    res = growth.propose(SITE, _brief(), ladder_run=fake_ladder)
    assert res["status"] == "ok"
    assert [p["title"] for p in res["proposals"]] == ["Title fix"]
    reasons = {d["title"]: d["reason"] for d in res["dropped"]}
    assert reasons["Invented"] == "number not in brief"
    assert reasons["Off-site"] == "url is not on this site"


def test_propose_skips_claude_when_nothing_to_do():
    called = []
    res = growth.propose(SITE, {"page2": [], "low_ctr": [], "query_gaps": [], "seo_issues": []},
                         ladder_run=lambda **kw: called.append(kw))
    assert res["status"] == "nothing_to_do" and not called


def test_brief_is_trimmed_to_fit_the_ladder_limit():
    big = {"page2": [{"url": f"https://cogentixresearch.com/p{i}", "x": "y" * 300} for i in range(60)],
           "low_ctr": [], "query_gaps": []}
    fitted = growth.fit_brief(big)
    assert len(json.dumps(fitted, default=str)) <= growth.MAX_BRIEF_CHARS
    assert len(fitted["page2"]) < 60


def test_failed_ladder_stores_nothing():
    res = growth.propose(SITE, _brief(), ladder_run=lambda **kw: {"status": "failed", "data": None})
    assert res == {"status": "failed", "proposals": [], "dropped": []}


# --- store, approve, reject ----------------------------------------------------

def test_store_is_idempotent_for_the_same_open_proposal(gd):
    item = {"type": "title", "url": "https://cogentixresearch.com/a", "title": "T", "after": "A",
            "evidence": [], "rationale": "r", "metric": "m", "source": "claude"}
    assert growth.store(gd, SITE, "run1", [item]) == 1
    assert growth.store(gd, SITE, "run2", [item]) == 0


def test_approve_then_cannot_decide_twice(gd):
    growth.store(gd, SITE, "run1", [{"type": "title", "url": "https://cogentixresearch.com/a", "title": "T",
                                     "after": "A", "evidence": [], "rationale": "r", "metric": "m"}])
    pid = str(next(iter(gd("x")["growth_proposals"].docs))["_id"])
    assert growth.decide(gd, pid, "approve", "owner") == {"status": "approved"}
    with pytest.raises(ValueError):
        growth.decide(gd, pid, "reject", "owner")


# --- publish: local clone only, no push ----------------------------------------

def test_apply_file_change_needs_exactly_one_match(tmp_path):
    f = tmp_path / "index.html"
    f.write_text("<title>Old</title>\n<title>Old</title>", encoding="utf-8")
    with pytest.raises(ValueError):
        growth.apply_file_change(str(f), "<title>Old</title>", "<title>New</title>")
    f.write_text("<title>Old</title>", encoding="utf-8")
    growth.apply_file_change(str(f), "<title>Old</title>", "<title>New</title>")
    assert f.read_text(encoding="utf-8") == "<title>New</title>"


def test_repo_dir_keys_on_full_host_without_www(monkeypatch):
    monkeypatch.setenv("GROWTH_REPO_BUSINESS_SURVEYFIELDWORK_COM", "/srv/a")
    monkeypatch.setenv("GROWTH_REPO_BIMWAVESOLUTIONS_COM", "/srv/b")
    monkeypatch.delenv("GROWTH_REPO_SURVEYFIELDWORK_COM", raising=False)
    assert growth.repo_dir("business.surveyfieldwork.com") == "/srv/a"
    assert growth.repo_dir("www.bimwavesolutions.com") == "/srv/b"
    assert growth.repo_dir("surveyfieldwork.com") is None


def test_resolve_file_maps_page_urls_to_files(tmp_path):
    (tmp_path / "index.html").write_text("home", encoding="utf-8")
    (tmp_path / "about.html").write_text("about", encoding="utf-8")
    (tmp_path / "blog").mkdir()
    (tmp_path / "blog" / "x.html").write_text("post", encoding="utf-8")
    (tmp_path / "docs" / "y").mkdir(parents=True)
    (tmp_path / "docs" / "y" / "index.html").write_text("docs", encoding="utf-8")
    (tmp_path / "team").mkdir()
    (tmp_path / "team" / "index.html").write_text("team", encoding="utf-8")
    repo = str(tmp_path)
    assert growth.resolve_file(repo, "https://s.com") == "index.html"
    assert growth.resolve_file(repo, "https://s.com/") == "index.html"
    assert growth.resolve_file(repo, "https://s.com/about") == "about.html"
    assert growth.resolve_file(repo, "https://s.com/about.html") == "about.html"
    assert growth.resolve_file(repo, "https://s.com/blog/x") == "blog/x.html"
    assert growth.resolve_file(repo, "https://s.com/docs/y") == "docs/y/index.html"
    assert growth.resolve_file(repo, "https://s.com/team/") == "team/index.html"
    assert growth.resolve_file(repo, "https://s.com/missing") is None


def test_resolve_file_rejects_parent_directory_paths(tmp_path):
    (tmp_path / "site").mkdir()
    (tmp_path / "outside.html").write_text("outside", encoding="utf-8")
    repo = str(tmp_path / "site")
    assert growth.resolve_file(repo, "https://s.com/../outside") is None
    assert growth.resolve_file(repo, "https://s.com/%2e%2e/outside") is None


def test_publish_resolves_file_from_url_and_commits(gd, tmp_path, monkeypatch):
    repo = tmp_path / "site"
    (repo / "blog").mkdir(parents=True)
    (repo / "blog" / "x.html").write_text("<title>Old</title>", encoding="utf-8")
    monkeypatch.setenv("GROWTH_REPO_COGENTIXRESEARCH_COM", str(repo))
    growth.store(gd, SITE, "run1", [{"type": "title", "url": "https://cogentixresearch.com/blog/x",
                                     "title": "Post title", "before": "<title>Old</title>",
                                     "after": "<title>New</title>", "evidence": [], "rationale": "r", "metric": "m"}])
    pid = str(next(iter(gd("x")["growth_proposals"].docs))["_id"])
    growth.decide(gd, pid, "approve", "owner")

    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)

    res = growth.publish(gd, pid, runner=runner)
    branch = res["branch"]
    assert res["status"] == "committed" and branch.startswith("growth/")
    g = ["git", "-C", str(repo)]
    assert calls == [g + ["checkout", "main"], g + ["checkout", "-B", branch],
                     g + ["commit", "-am", "content(title): Post title"], g + ["checkout", "main"]]
    doc = gd("x")["growth_proposals"].docs[0]
    assert doc["status"] == "committed" and doc["file"] == "blog/x.html"
    assert (repo / "blog" / "x.html").read_text(encoding="utf-8") == "<title>New</title>"


def test_publish_url_without_a_file_is_manual(gd, tmp_path, monkeypatch):
    repo = tmp_path / "site"
    repo.mkdir()
    monkeypatch.setenv("GROWTH_REPO_COGENTIXRESEARCH_COM", str(repo))
    growth.store(gd, SITE, "run1", [{"type": "title", "url": "https://cogentixresearch.com/nope",
                                     "title": "T", "before": "a", "after": "b", "evidence": [], "rationale": "r",
                                     "metric": "m"}])
    pid = str(next(iter(gd("x")["growth_proposals"].docs))["_id"])
    growth.decide(gd, pid, "approve", "owner")
    res = growth.publish(gd, pid, runner=lambda cmd, **kw: pytest.fail("git must not run"))
    assert res == {"status": "manual", "reason": "the 'before' text was not found exactly once in any file for "
                                                 "https://cogentixresearch.com/nope"}


def test_publish_commits_on_branch_and_never_pushes(gd, tmp_path, monkeypatch):
    repo = tmp_path / "site"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    (repo / "index.html").write_text("<title>Old</title>", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True)
    monkeypatch.setenv("GROWTH_REPO_COGENTIXRESEARCH_COM", str(repo))

    growth.store(gd, SITE, "run1", [{"type": "title", "url": "https://cogentixresearch.com/", "title": "Home title",
                                     "before": "<title>Old</title>", "after": "<title>New</title>",
                                     "file": "index.html", "evidence": [], "rationale": "r", "metric": "m"}])
    pid = str(next(iter(gd("x")["growth_proposals"].docs))["_id"])
    growth.decide(gd, pid, "approve", "owner")

    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return subprocess.run(cmd, **kw)

    res = growth.publish(gd, pid, runner=runner)
    assert res["status"] == "committed" and res["branch"].startswith("growth/")
    assert all("push" not in c for c in calls)
    log = subprocess.run(["git", "-C", str(repo), "log", res["branch"], "--oneline", "-1"],
                         capture_output=True, text=True).stdout
    assert "content(title)" in log
    shown = subprocess.run(["git", "-C", str(repo), "show", f"{res['branch']}:index.html"],
                           capture_output=True, text=True).stdout
    assert shown == "<title>New</title>"
    assert (repo / "index.html").read_text(encoding="utf-8") == "<title>Old</title>"   # back on main


REACT_URL = "https://surveyfieldwork.com/en-in/blog/how-to-redeem-survey-points"


def _react_site(tmp_path):
    repo = tmp_path / "web"
    (repo / "blog-posts").mkdir(parents=True)
    (repo / "src" / "constants").mkdir(parents=True)
    (repo / "blog-posts" / "how-to-redeem-survey-points.md").write_text("# Redeem\n\nBody text.", encoding="utf-8")
    (repo / "src" / "constants" / "seo.js").write_text("title: 'How to redeem survey points | Surveyfieldwork'",
                                                       encoding="utf-8")
    return str(repo)


def test_candidate_files_static_site_only_lists_html(tmp_path):
    (tmp_path / "about.html").write_text("about", encoding="utf-8")
    assert growth.candidate_files(str(tmp_path), "https://s.com/about") == ["about.html"]
    assert growth.candidate_files(str(tmp_path), "https://s.com/missing") == []


def test_candidate_files_react_layout_adds_blog_post_and_seo(tmp_path):
    repo = _react_site(tmp_path)
    assert growth.candidate_files(repo, REACT_URL) == ["blog-posts/how-to-redeem-survey-points.md",
                                                       "src/constants/seo.js"]
    assert growth.resolve_file(repo, REACT_URL) == "blog-posts/how-to-redeem-survey-points.md"


def test_candidate_files_rejects_parent_directory_paths(tmp_path):
    _react_site(tmp_path)
    assert growth.candidate_files(str(tmp_path / "web"), "https://s.com/../web/src/constants/seo") == []


def test_find_target_picks_seo_when_title_text_only_lives_there(tmp_path):
    repo = _react_site(tmp_path)
    before = "How to redeem survey points | Surveyfieldwork"
    assert growth.find_target(repo, REACT_URL, before) == "src/constants/seo.js"
    assert growth.find_target(repo, REACT_URL, "text that is nowhere") is None
    assert growth.find_target(repo, REACT_URL, "") is None


def test_find_target_skips_a_file_where_before_is_not_unique(tmp_path):
    repo = _react_site(tmp_path)
    (tmp_path / "web" / "blog-posts" / "how-to-redeem-survey-points.md").write_text("dup dup", encoding="utf-8")
    assert growth.find_target(repo, REACT_URL, "dup") is None


def test_publish_finds_target_without_a_file_field(gd, tmp_path, monkeypatch):
    repo = _react_site(tmp_path)
    monkeypatch.setenv("GROWTH_REPO_SURVEYFIELDWORK_COM", repo)
    growth.store(gd, {"domain": "surveyfieldwork.com", "bu": "BUSINESS", "key": "surveyfieldwork.com"},
                 "run1", [{"type": "title", "url": REACT_URL, "title": "Title fix",
                           "before": "How to redeem survey points | Surveyfieldwork",
                           "after": "Redeem survey points | Surveyfieldwork", "evidence": [], "rationale": "r",
                           "metric": "m"}])
    pid = str(next(iter(gd("x")["growth_proposals"].docs))["_id"])
    growth.decide(gd, pid, "approve", "owner")
    calls = []
    res = growth.publish(gd, pid, runner=lambda cmd, **kw: calls.append(cmd))
    assert res["status"] == "committed"
    assert gd("x")["growth_proposals"].docs[0]["file"] == "src/constants/seo.js"
    assert "Redeem survey points" in (tmp_path / "web" / "src" / "constants" / "seo.js").read_text(encoding="utf-8")


def test_publish_manual_when_before_matches_nowhere(gd, tmp_path, monkeypatch):
    repo = _react_site(tmp_path)
    monkeypatch.setenv("GROWTH_REPO_SURVEYFIELDWORK_COM", repo)
    growth.store(gd, {"domain": "surveyfieldwork.com", "bu": "BUSINESS", "key": "surveyfieldwork.com"},
                 "run1", [{"type": "title", "url": REACT_URL, "title": "T", "before": "nowhere to be found",
                           "after": "b", "evidence": [], "rationale": "r", "metric": "m"}])
    pid = str(next(iter(gd("x")["growth_proposals"].docs))["_id"])
    growth.decide(gd, pid, "approve", "owner")
    res = growth.publish(gd, pid, runner=lambda cmd, **kw: pytest.fail("git must not run"))
    assert res == {"status": "manual", "reason": "the 'before' text was not found exactly once in any file for "
                                                 + REACT_URL}


def test_publish_refuses_unapproved(gd):
    growth.store(gd, SITE, "run1", [{"type": "title", "url": "https://cogentixresearch.com/", "title": "T",
                                     "before": "a", "after": "b", "file": "index.html", "evidence": [],
                                     "rationale": "r", "metric": "m"}])
    pid = str(next(iter(gd("x")["growth_proposals"].docs))["_id"])
    with pytest.raises(ValueError):
        growth.publish(gd, pid)


def test_publish_without_before_is_manual(gd):
    growth.store(gd, SITE, "run1", [{"type": "new_article", "url": "https://cogentixresearch.com/blog/new",
                                     "title": "New article", "after": "outline", "evidence": [], "rationale": "r",
                                     "metric": "m"}])
    pid = str(next(iter(gd("x")["growth_proposals"].docs))["_id"])
    growth.decide(gd, pid, "approve", "owner")
    assert growth.publish(gd, pid)["status"] == "manual"


def test_ai_assistant_referrals_counted_separately():
    data = {"gsc": [], "ga4": [
        {"sessionDefaultChannelGroup": "Referral", "sessionSource": "chatgpt.com", "sessions": 12.0},
        {"sessionDefaultChannelGroup": "Referral", "sessionSource": "perplexity.ai", "sessions": 3.0},
        {"sessionDefaultChannelGroup": "Organic Search", "sessionSource": "google", "sessions": 40.0}],
        "tracker": {}, "seo_issues": [], "sources": {}}
    b = growth.brief(SITE, data, growth.find_gaps(data))
    assert b["ai_assistant_sessions"] == 15
    assert growth.brief(SITE, {"gsc": [], "sources": {}}, growth.find_gaps({"gsc": []}))["ai_assistant_sessions"] is None


# --- Claude Code queue: a run waits, then picks up the answer for the same brief ----------

WAITING = {"status": "failed", "data": None, "problems": ["waiting for the Claude Code queue"], "tier": None}


def _run_site(gd, monkeypatch, ladder):
    monkeypatch.setattr(growth, "collect", lambda site, gd_, now, http=None: {
        "site": site["domain"], "bu": site.get("bu"), "window": {"start": "a", "end": "b"},
        "gsc": GSC, "tracker": {}, "seo_issues": [], "sources": {}})
    return growth.run_site(SITE, gd, NOW, ladder_run=ladder, robots_txt="")


def test_run_site_waiting_on_queue_keeps_the_brief(gd, monkeypatch):
    bodies = []

    def waiting(**kw):
        bodies.append(kw["body"])
        return dict(WAITING)

    res = _run_site(gd, monkeypatch, waiting)
    run = gd("x")["growth_runs"].docs[0]
    assert res["claude"] == "failed"
    assert run["awaiting_claude"] is True and run["brief_json"] == bodies[0] and run["bu"] == "COGENTIX"


def test_pickup_stores_the_queued_answer_for_the_same_brief(gd, monkeypatch):
    bodies = []

    def waiting(**kw):
        bodies.append(kw["body"])
        return dict(WAITING)

    _run_site(gd, monkeypatch, waiting)
    pos, imp = _page2_numbers()
    answer = {"proposals": [{"type": "title", "url": "https://cogentixresearch.com/market-research-india",
                             "title": "Title fix", "after": "Market research in India | Cogentix",
                             "evidence": [f"ranks {pos} on {imp} impressions"], "rationale": "page 2",
                             "metric": "clicks"}]}
    picked = []

    def queued(**kw):
        picked.append(kw["body"])
        return {"status": "ok", "data": answer}

    out = growth.pickup_queued(gd, NOW + timedelta(hours=1), ladder_run=queued)
    assert picked == bodies                                   # byte-identical to the first run's body
    assert len(out) == 1 and out[0]["claude"] == "ok" and out[0]["stored"] == 1
    run = gd("x")["growth_runs"].docs[0]
    assert run["awaiting_claude"] is False and run["claude"] == "ok" and run["stored"] == 1
    props = gd("x")["growth_proposals"].docs
    assert [p["title"] for p in props] == ["Title fix"] and props[0]["run_id"] == run["run_id"]


def test_pickup_leaves_run_awaiting_while_queue_is_empty(gd, monkeypatch):
    _run_site(gd, monkeypatch, lambda **kw: dict(WAITING))
    out = growth.pickup_queued(gd, NOW + timedelta(hours=1), ladder_run=lambda **kw: dict(WAITING))
    assert out == []
    run = gd("x")["growth_runs"].docs[0]
    assert run["awaiting_claude"] is True and run["claude"] == "failed"


def test_run_older_than_14_days_expires(gd):
    gd("x")["growth_runs"].insert_one({"run_id": "old", "site": SITE["domain"], "bu": "COGENTIX",
                                       "at": NOW - timedelta(days=15), "brief_json": "{}",
                                       "awaiting_claude": True, "claude": "failed"})
    called = []
    out = growth.pickup_queued(gd, NOW, ladder_run=lambda **kw: called.append(kw))
    assert called == []
    assert out == [{"run_id": "old", "site": SITE["domain"], "claude": "expired", "stored": 0}]
    run = gd("x")["growth_runs"].docs[0]
    assert run["awaiting_claude"] is False and run["claude"] == "expired"


# --- deploy live: merge, push, then the site's deploy command -----------------------

def _committed(gd, tmp_path, monkeypatch, deploy=True):
    repo = tmp_path / "site"
    repo.mkdir()
    monkeypatch.setenv("GROWTH_REPO_COGENTIXRESEARCH_COM", str(repo))
    monkeypatch.delenv("GROWTH_BASE_BRANCH", raising=False)
    if deploy:
        monkeypatch.setenv("GROWTH_DEPLOY_COGENTIXRESEARCH_COM", "npm run deploy")
    else:
        monkeypatch.delenv("GROWTH_DEPLOY_COGENTIXRESEARCH_COM", raising=False)
    growth.store(gd, SITE, "run1", [{"type": "title", "url": "https://cogentixresearch.com/", "title": "Home title",
                                     "before": "a", "after": "b", "file": "index.html", "evidence": [],
                                     "rationale": "r", "metric": "m"}])
    col = gd("x")["growth_proposals"]
    doc = col.docs[0]
    col.update_one({"_id": doc["_id"]}, {"$set": {"status": "committed", "branch": "growth/abc12345"}})
    return str(doc["_id"]), repo


def _fake_git(repo, fail_on=None):
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        if fail_on and fail_on(cmd):
            raise subprocess.CalledProcessError(1, cmd, output="", stderr="boom")
        if "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{repo}\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")
    return calls, runner


def test_deploy_runs_exact_git_sequence_then_deploy_command(gd, tmp_path, monkeypatch):
    pid, repo = _committed(gd, tmp_path, monkeypatch)
    calls, runner = _fake_git(repo)
    res = growth.deploy(gd, pid, "owner", runner=runner)
    g = ["git", "-C", str(repo)]
    assert res == {"status": "live"}
    assert calls == [
        g + ["rev-parse", "--show-toplevel"],
        g + ["checkout", "main"],
        g + ["pull", "--ff-only", "origin", "main"],
        g + ["merge", "--no-ff", "-m", "Merge growth/abc12345: Home title", "growth/abc12345"],
        g + ["push", "origin", "main"],
        ["bash", "-lc", "npm run deploy"],
        g + ["checkout", "main"],
    ]
    doc = gd("x")["growth_proposals"].docs[0]
    assert doc["status"] == "live" and doc["deploy_requested_by"] == "owner"
    assert doc["deployed_at"] and "ok" in doc["deploy_log"]


def test_deploy_push_failure_resets_and_never_runs_the_command(gd, tmp_path, monkeypatch):
    pid, repo = _committed(gd, tmp_path, monkeypatch)
    calls, runner = _fake_git(repo, fail_on=lambda cmd: "push" in cmd)
    res = growth.deploy(gd, pid, "owner", runner=runner)
    g = ["git", "-C", str(repo)]
    assert res["status"] == "deploy_failed" and "exit status 1" in res["error"]
    assert g + ["reset", "--hard", "origin/main"] in calls
    assert not any(c[0] == "bash" for c in calls)
    assert calls[-1] == g + ["checkout", "main"]
    doc = gd("x")["growth_proposals"].docs[0]
    assert doc["status"] == "deploy_failed" and "boom" in doc["deploy_log"]


def test_deploy_command_failure_after_push_keeps_the_push(gd, tmp_path, monkeypatch):
    pid, repo = _committed(gd, tmp_path, monkeypatch)
    calls, runner = _fake_git(repo, fail_on=lambda cmd: cmd[0] == "bash")
    res = growth.deploy(gd, pid, "owner", runner=runner)
    g = ["git", "-C", str(repo)]
    assert res["status"] == "deploy_failed"
    assert g + ["push", "origin", "main"] in calls
    assert not any("reset" in c for c in calls)
    assert gd("x")["growth_proposals"].docs[0]["status"] == "deploy_failed"


def test_deploy_refuses_a_proposal_that_is_not_committed(gd, tmp_path, monkeypatch):
    growth.store(gd, SITE, "run1", [{"type": "title", "url": "https://cogentixresearch.com/", "title": "T",
                                     "before": "a", "after": "b", "file": "index.html", "evidence": [],
                                     "rationale": "r", "metric": "m"}])
    pid = str(gd("x")["growth_proposals"].docs[0]["_id"])
    monkeypatch.setenv("GROWTH_DEPLOY_COGENTIXRESEARCH_COM", "npm run deploy")
    with pytest.raises(ValueError):
        growth.deploy(gd, pid, "owner", runner=lambda cmd, **kw: pytest.fail("git must not run"))


def test_deploy_without_deploy_command_stays_committed(gd, tmp_path, monkeypatch):
    pid, repo = _committed(gd, tmp_path, monkeypatch, deploy=False)
    calls = []
    res = growth.deploy(gd, pid, "owner", runner=lambda cmd, **kw: calls.append(cmd))
    assert res == {"status": "committed", "reason": "no deploy configured for cogentixresearch.com"}
    assert calls == []
    assert gd("x")["growth_proposals"].docs[0]["status"] == "committed"
