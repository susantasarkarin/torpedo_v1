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
    def sort(self, key=None, direction=1, *a, **k):
        if key is None:
            return self
        return Cursor(sorted(self, key=lambda d: d.get(key) or "", reverse=direction < 0))

    def limit(self, n):
        return Cursor(self[:n])


def _val(d, expr):
    return d.get(expr[1:]) if isinstance(expr, str) and expr.startswith("$") else expr


def _matches(d, flt):
    ops = {"$gte": lambda v, x: v is not None and v >= x, "$ne": lambda v, x: v != x,
           "$in": lambda v, x: v in x, "$nin": lambda v, x: v not in x}
    for k, cond in flt.items():
        v = d.get(k)
        if isinstance(cond, dict):
            if not all(ops[op](v, x) for op, x in cond.items()):
                return False
        elif v != cond:
            return False
    return True


def _group(docs, spec):
    spec = dict(spec)
    id_expr = spec.pop("_id")
    groups = {}
    for d in docs:
        g = groups.setdefault(_val(d, id_expr), {})
        for name, acc in spec.items():
            (op, arg), = acc.items()
            if op == "$sum":
                g[name] = g.get(name, 0) + _val(d, arg)
            elif op == "$push":
                g.setdefault(name, []).append(_val(d, arg))
            elif op == "$addToSet":
                g.setdefault(name, [])
                if _val(d, arg) not in g[name]:
                    g[name].append(_val(d, arg))
    return [{"_id": k, **g} for k, g in groups.items()]


def _project(d, spec):
    out = {"_id": d.get("_id")}
    for k, v in spec.items():
        if v == 1:
            out[k] = d.get(k)
        elif isinstance(v, dict) and "$size" in v:
            out[k] = len(_val(d, v["$size"]))
    return out


class Col:
    def __init__(self):
        self.docs = []

    def aggregate(self, pipeline):
        docs = list(self.docs)
        for stage in pipeline:
            (op, arg), = stage.items()
            if op == "$match":
                docs = [d for d in docs if _matches(d, arg)]
            elif op == "$group":
                docs = _group(docs, arg)
            elif op == "$project":
                docs = [_project(d, arg) for d in docs]
            elif op == "$sort":
                (k, direction), = arg.items()
                docs = sorted(docs, key=lambda d: d.get(k), reverse=direction < 0)
            elif op == "$limit":
                docs = docs[:arg]
        return Cursor(docs)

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
                for k in update.get("$unset", {}):
                    d.pop(k, None)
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


def _no_ladder(**kw):
    pytest.fail("Claude must not be asked here")


def _approve_exact(gd, pid):
    """Approve for the exact-text publish path (no AI drafting step)."""
    gd("x")["growth_proposals"].update_one({"_id": ObjectId(pid)}, {"$set": {"status": "approved"}})


def _doc(gd, i=0):
    return gd("x")["growth_proposals"].docs[i]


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
    assert growth.decide(gd, pid, "approve", "owner", ladder_run=_no_ladder)["status"] == "approved"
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
    _approve_exact(gd, pid)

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
    _approve_exact(gd, pid)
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
    _approve_exact(gd, pid)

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
    _approve_exact(gd, pid)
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
    _approve_exact(gd, pid)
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
    _approve_exact(gd, pid)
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


def _run_site(gd, monkeypatch, ladder, site_files=None):
    monkeypatch.setattr(growth, "collect", lambda site, gd_, now, http=None: {
        "site": site["domain"], "bu": site.get("bu"), "window": {"start": "a", "end": "b"},
        "gsc": GSC, "tracker": {}, "seo_issues": [], "sources": {}})
    return growth.run_site(SITE, gd, NOW, ladder_run=ladder, robots_txt="",
                           site_files=site_files or {"llms.txt": False, "robots.txt": False})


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


def test_deploys_run_one_at_a_time_and_release_the_lock_on_failure(gd, tmp_path, monkeypatch):
    pid, repo = _committed(gd, tmp_path, monkeypatch)
    held = []
    _, runner = _fake_git(repo, fail_on=lambda cmd: cmd[0] == "bash")

    def watching(cmd, **kw):
        held.append(growth._DEPLOY_LOCK.locked())
        return runner(cmd, **kw)

    assert growth.deploy(gd, pid, "owner", runner=watching)["status"] == "deploy_failed"
    assert held and all(held)                      # every git and deploy step ran under the lock
    assert not growth._DEPLOY_LOCK.locked()        # and a failure does not block the next deploy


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


# --- first-party tracker and Core Web Vitals (no Google data) ----------------------

def _ev(db, type_, path, visitor, at=NOW - timedelta(days=3), referrer="", host=SITE["domain"]):
    db["web_events"].insert_one({"type": type_, "path": path, "visitor_id": visitor, "at": at,
                                 "referrer": referrer, "host": host})


def _tracker_db(gd):
    db = gd("x")
    for v in ("v1", "v2", "v1"):
        _ev(db, "page_view", "/pricing", v)
    _ev(db, "page_view", "/pricing", "v2", referrer="https://www.google.com/search?q=panel")
    _ev(db, "page_view", "/pricing", "v3", referrer="https://cogentixresearch.com/about")       # same site
    _ev(db, "page_view", "/pricing", "v3", referrer="https://chatgpt.com/c/abc")
    _ev(db, "page_view", "/blog/x", "v4")
    _ev(db, "form_submit", "/pricing", "v1")
    _ev(db, "conversion", "/blog/x", "v4")
    _ev(db, "form_submit", "/pricing", "v9", at=NOW - timedelta(days=40))                     # outside window
    _ev(db, "page_view", "/other", "v9", host="other.example")                                 # other site
    return db


def test_collect_builds_tracker_pages_and_referrers(gd):
    _tracker_db(gd)
    out = growth.collect(SITE, gd, NOW, http=None)
    pages = {p["path"]: p for p in out["tracker_pages"]}
    assert out["tracker_pages"][0]["path"] == "/pricing"                       # top by views
    assert pages["/pricing"] == {"path": "/pricing", "views": 6, "visitors": 3, "conversions": 1}
    assert pages["/blog/x"] == {"path": "/blog/x", "views": 1, "visitors": 1, "conversions": 1}
    assert "/other" not in pages
    refs = {r["host"]: r["views"] for r in out["tracker_referrers"]}
    assert refs == {"google.com": 1, "chatgpt.com": 1}                        # same-site skipped
    assert out["sources"]["tracker"].startswith("ok:")


def test_brief_includes_tracker_and_counts_ai_referrer_views(gd):
    _tracker_db(gd)
    data = growth.collect(SITE, gd, NOW, http=None)
    data["tracker_referrers"] = [{"host": "google.com", "views": 40}, {"host": "chatgpt.com", "views": 12},
                                 {"host": "perplexity.ai", "views": 3}]
    b = growth.brief(SITE, data, growth.find_gaps({"gsc": [], "robots_txt": ""}))
    assert b["tracker_top_pages"][0]["path"] == "/pricing"
    assert b["tracker_referrers"][1] == {"host": "chatgpt.com", "views": 12}
    assert b["ai_referrer_views"] == 15
    assert b["core_web_vitals"] == []


def test_tracker_errors_leave_empty_lists(gd):
    class Broken(Col):
        def aggregate(self, pipeline):
            raise RuntimeError("db down")
    db = gd("x")
    db["web_events"] = Broken()
    out = growth.collect(SITE, gd, NOW, http=None)
    assert out["tracker_pages"] == [] and out["tracker_referrers"] == []


def _work_brief(views):
    gaps = growth.find_gaps({"gsc": [], "robots_txt": ""})
    data = {"window": {"start": "a", "end": "b"}, "gsc": [], "tracker": {"page_view": views},
            "tracker_pages": [{"path": "/", "views": views, "visitors": 1, "conversions": 0}],
            "seo_issues": [], "sources": {}}
    return growth.brief(SITE, data, gaps)


def test_has_work_on_tracker_views_without_google_or_seo():
    assert growth._has_work(_work_brief(60))
    assert not growth._has_work(_work_brief(10))


def test_has_work_on_core_web_vitals():
    b = _work_brief(0)
    assert not growth._has_work(b)
    assert growth._has_work({**b, "core_web_vitals": [{"url": "https://cogentixresearch.com/", "strategy": "mobile"}]})


def test_cwv_keeps_latest_per_url_and_strategy(gd):
    db = gd("x")
    db["cwv_results"].insert_one({"url": "https://cogentixresearch.com/", "strategy": "mobile", "site": SITE["domain"],
                                  "date": "2026-12-01", "lcp": 3100, "source": "pagespeed", "bu": "COGENTIX"})
    db["cwv_results"].insert_one({"url": "https://cogentixresearch.com/", "strategy": "mobile", "site": SITE["domain"],
                                  "date": "2026-12-05", "lcp": 2400, "source": "pagespeed", "bu": "COGENTIX"})
    db["cwv_results"].insert_one({"url": "https://cogentixresearch.com/", "strategy": "desktop", "site": SITE["domain"],
                                  "date": "2026-12-02", "lcp": 1200, "source": "pagespeed", "bu": "COGENTIX"})
    db["cwv_results"].insert_one({"url": "https://other.example/", "strategy": "mobile", "site": "other.example",
                                  "date": "2026-12-06", "lcp": 900, "source": "pagespeed"})
    out = growth.collect(SITE, gd, NOW, http=None)
    rows = {(r["url"], r["strategy"]): r for r in out["cwv"]}
    assert len(out["cwv"]) == 2
    assert rows[("https://cogentixresearch.com/", "mobile")] == {
        "url": "https://cogentixresearch.com/", "strategy": "mobile", "site": SITE["domain"],
        "date": "2026-12-05", "lcp": 2400}
    assert rows[("https://cogentixresearch.com/", "desktop")]["lcp"] == 1200
    assert out["sources"]["cwv"] == "ok: 2"


def test_cwv_none_yet(gd):
    out = growth.collect(SITE, gd, NOW, http=None)
    assert out["cwv"] == [] and out["sources"]["cwv"] == "none yet"


# --- site files: llms.txt, robots.txt, sitemap.xml -----------------------------------------

def test_candidate_files_allows_site_root_text_files(tmp_path):
    (tmp_path / "sitemap.xml").write_text("<urlset/>", encoding="utf-8")
    repo = str(tmp_path)
    assert growth.candidate_files(repo, "https://s.com/sitemap.xml") == ["sitemap.xml"]
    assert growth.candidate_files(repo, "https://s.com/llms.txt") == ["llms.txt"]        # new file allowed
    assert growth.candidate_files(repo, "https://s.com/robots.txt") == ["robots.txt"]    # new file allowed
    assert growth.candidate_files(repo, "https://s.com/../llms.txt") == []
    assert growth.candidate_files(repo, "https://s.com/%2e%2e/llms.txt") == []
    assert growth.candidate_files(repo, "https://s.com/logo.png") == []                  # other assets: only if present


def test_brief_carries_site_files_and_the_queued_brief_has_them(gd, monkeypatch):
    b = growth.brief(SITE, {"gsc": [], "sources": {}, "site_files": {"llms.txt": True, "robots.txt": False}},
                     growth.find_gaps({"gsc": []}))
    assert b["site_files"] == {"llms.txt": True, "robots.txt": False}
    _run_site(gd, monkeypatch, lambda **kw: dict(WAITING), site_files={"llms.txt": True, "robots.txt": True})
    assert json.loads(gd("x")["growth_runs"].docs[0]["brief_json"])["site_files"] == {"llms.txt": True,
                                                                                    "robots.txt": True}


# --- AI drafts the exact edit after approval (second Claude step) ----------------------------

def _stored(gd, tmp_path, monkeypatch, url="https://cogentixresearch.com/about", text="<p>Old line</p>",
            rel="about.html"):
    """One Claude proposal for a page; the clone holds `text` in `rel` (text None = no file). Not approved yet."""
    repo = tmp_path / "site"
    repo.mkdir(exist_ok=True)
    if text is not None:
        (repo / rel).write_text(text, encoding="utf-8")
    monkeypatch.setenv("GROWTH_REPO_COGENTIXRESEARCH_COM", str(repo))
    growth.store(gd, SITE, "run1", [{"type": "title", "url": url, "title": "About title", "after": "New copy",
                                     "evidence": [], "rationale": "r", "metric": "m"}])
    return str(gd("x")["growth_proposals"].docs[-1]["_id"])


def _queue(answers):
    """A fake Claude queue: each call pops the next answer and records the body it was sent."""
    bodies = []

    def run(**kw):
        assert kw["task"] == "growth_edit" and kw["tiers"] == ["sonnet"] and kw["system"] == growth.EDIT_SYSTEM
        bodies.append(kw["body"])
        return dict(answers.pop(0))
    return run, bodies


OK_ABOUT = {"status": "ok", "data": {"edits": [{"before": "<p>Old line</p>", "after": "<p>New line</p>"}],
                                     "note": ""}}


def test_draft_edit_waits_then_drafts_with_the_identical_body(gd, tmp_path, monkeypatch):
    pid = _stored(gd, tmp_path, monkeypatch)
    _approve_exact(gd, pid)
    run, bodies = _queue([dict(WAITING), OK_ABOUT])
    assert growth.draft_edit(gd, pid, ladder_run=run) == {"status": "drafting"}
    doc = _doc(gd)
    assert doc["status"] == "drafting" and doc["file"] == "about.html" and doc["edit_body"] == bodies[0]
    assert json.loads(bodies[0])["file_text"] == "<p>Old line</p>"
    assert growth.draft_edit(gd, pid, ladder_run=run) == {"status": "drafted", "edits": 1}
    assert bodies[1] == bodies[0]                                                  # byte-identical request
    doc = _doc(gd)
    assert doc["status"] == "drafted" and "edit_body" not in doc
    assert doc["edits"] == [{"before": "<p>Old line</p>", "after": "<p>New line</p>"}]


def test_draft_edit_invalid_before_is_manual(gd, tmp_path, monkeypatch):
    pid = _stored(gd, tmp_path, monkeypatch)
    _approve_exact(gd, pid)
    run, _ = _queue([{"status": "ok", "data": {"edits": [{"before": "<p>Not in file</p>", "after": "x"}]}}])
    res = growth.draft_edit(gd, pid, ladder_run=run)
    assert res["status"] == "manual" and "occurs 0 times" in res["reason"]
    assert _doc(gd)["status"] == "manual" and "edit_body" not in _doc(gd)


def test_draft_edit_no_edits_keeps_the_note_as_reason(gd, tmp_path, monkeypatch):
    pid = _stored(gd, tmp_path, monkeypatch)
    _approve_exact(gd, pid)
    run, _ = _queue([{"status": "ok", "data": {"edits": [], "note": "The change needs the blog index too."}}])
    assert growth.draft_edit(gd, pid, ladder_run=run) == {"status": "manual",
                                                          "reason": "The change needs the blog index too."}
    assert _doc(gd)["reason"] == "The change needs the blog index too."


def test_draft_edit_new_file_takes_one_whole_file_edit(gd, tmp_path, monkeypatch):
    pid = _stored(gd, tmp_path, monkeypatch, url="https://cogentixresearch.com/llms.txt", text=None)
    _approve_exact(gd, pid)
    run, bodies = _queue([{"status": "ok", "data": {"edits": [{"before": "", "after": "# Cogentix Research\n"}]}},
                          {"status": "ok", "data": {"edits": [{"before": "", "after": "a"}, {"before": "", "after": "b"}]}}])
    assert growth.draft_edit(gd, pid, ladder_run=run) == {"status": "drafted", "edits": 1}
    assert json.loads(bodies[0])["file_text"] == "" and _doc(gd)["file"] == "llms.txt"
    pid2 = _stored(gd, tmp_path, monkeypatch, url="https://cogentixresearch.com/robots.txt", text=None)
    _approve_exact(gd, pid2)
    assert growth.draft_edit(gd, pid2, ladder_run=run)["status"] == "manual"


def test_approve_starts_drafting(gd, tmp_path, monkeypatch):
    pid = _stored(gd, tmp_path, monkeypatch)
    run, bodies = _queue([dict(WAITING)])
    res = growth.decide(gd, pid, "approve", "owner", ladder_run=run)
    assert res["status"] == "approved" and res["draft"] == {"status": "drafting"}
    assert _doc(gd)["status"] == "drafting" and len(bodies) == 1


def test_pickup_finishes_a_drafting_proposal(gd, tmp_path, monkeypatch):
    pid = _stored(gd, tmp_path, monkeypatch)
    waiting, _ = _queue([dict(WAITING)])
    growth.decide(gd, pid, "approve", "owner", ladder_run=waiting)
    answered, bodies = _queue([OK_ABOUT])
    out = growth.pickup_queued(gd, NOW + timedelta(hours=1), ladder_run=answered)
    assert out == [{"proposal": pid, "status": "drafted"}]
    assert _doc(gd)["status"] == "drafted" and json.loads(bodies[0])["file"] == "about.html"


def _set_drafted(gd, pid, rel, edits):
    gd("x")["growth_proposals"].update_one({"_id": ObjectId(pid)},
                                          {"$set": {"status": "drafted", "file": rel, "edits": edits}})


def test_publish_drafted_applies_every_edit_in_order(gd, tmp_path, monkeypatch):
    repo = tmp_path / "site"
    repo.mkdir()
    (repo / "index.html").write_text("<h1>Old</h1>\n<p>Old line</p>", encoding="utf-8")
    monkeypatch.setenv("GROWTH_REPO_COGENTIXRESEARCH_COM", str(repo))
    growth.store(gd, SITE, "run1", [{"type": "title", "url": "https://cogentixresearch.com/", "title": "Home title",
                                     "after": "x", "evidence": [], "rationale": "r", "metric": "m"}])
    pid = str(_doc(gd)["_id"])
    _set_drafted(gd, pid, "index.html", [{"before": "<h1>Old</h1>", "after": "<h1>New</h1>"},
                                         {"before": "<p>Old line</p>", "after": "<p>New line</p>"}])
    calls = []
    res = growth.publish(gd, pid, runner=lambda cmd, **kw: calls.append(cmd))
    g = ["git", "-C", str(repo)]
    assert res["status"] == "committed"
    assert (repo / "index.html").read_text(encoding="utf-8") == "<h1>New</h1>\n<p>New line</p>"
    assert calls[2:4] == [g + ["add", "--", "index.html"], g + ["commit", "-m", "content(title): Home title"]]
    assert _doc(gd)["status"] == "committed"


def test_publish_drafted_creates_a_new_llms_txt(gd, tmp_path, monkeypatch):
    repo = tmp_path / "site"
    repo.mkdir()
    monkeypatch.setenv("GROWTH_REPO_COGENTIXRESEARCH_COM", str(repo))
    growth.store(gd, SITE, "run1", [{"type": "llms_txt", "url": "https://cogentixresearch.com/llms.txt",
                                     "title": "Add llms.txt", "after": "x", "evidence": [], "rationale": "r",
                                     "metric": "m"}])
    pid = str(_doc(gd)["_id"])
    _set_drafted(gd, pid, "llms.txt", [{"before": "", "after": "# Cogentix Research\n\n> Market research partner.\n"}])
    calls = []
    res = growth.publish(gd, pid, runner=lambda cmd, **kw: calls.append(cmd))
    assert res["status"] == "committed"
    assert (repo / "llms.txt").read_text(encoding="utf-8") == "# Cogentix Research\n\n> Market research partner.\n"
    assert ["git", "-C", str(repo), "add", "--", "llms.txt"] in calls


def test_failed_drafted_publish_removes_the_new_file(gd, tmp_path, monkeypatch):
    repo = tmp_path / "site"
    repo.mkdir()
    monkeypatch.setenv("GROWTH_REPO_COGENTIXRESEARCH_COM", str(repo))
    growth.store(gd, SITE, "run1", [{"type": "llms_txt", "url": "https://cogentixresearch.com/llms.txt",
                                     "title": "Add llms.txt", "after": "x", "evidence": [], "rationale": "r",
                                     "metric": "m"}])
    pid = str(_doc(gd)["_id"])
    _set_drafted(gd, pid, "llms.txt", [{"before": "", "after": "# Cogentix\n"}])

    def boom(cmd, **kw):
        if "commit" in cmd:
            raise subprocess.CalledProcessError(1, cmd)
    with pytest.raises(subprocess.CalledProcessError):
        growth.publish(gd, pid, runner=boom)
    assert not (repo / "llms.txt").exists()                  # a retry starts clean
    assert _doc(gd)["status"] == "drafted"


# --- the review must describe the site as it is today ----------------------------------

def test_fixed_audit_issues_are_not_reported_as_open(gd):
    col = gd("x")["seo_issues"]
    for code, status in (("orphan_page", "fixed"), ("canonical_missing", "fixed"), ("title_length", "open")):
        col.insert_one({"site": SITE["domain"], "code": code, "status": status, "url": "https://cogentixresearch.com/a.html"})
    assert [i["code"] for i in growth.collect(SITE, gd, NOW)["seo_issues"]] == ["title_length"]


@pytest.mark.parametrize("status,expected", [(200, True), (404, False), (403, None), (None, None)])
def test_a_blocked_check_is_unknown_not_missing(monkeypatch, status, expected):
    monkeypatch.setattr(growth, "_fetch_status", lambda url: status)
    assert growth._file_exists("https://cogentixresearch.com/robots.txt") is expected


def test_blocked_robots_check_is_left_out_of_the_brief(gd, monkeypatch):
    bodies = []
    monkeypatch.setattr(growth, "collect", lambda site, gd_, now, http=None: {
        "site": site["domain"], "bu": site.get("bu"), "window": {"start": "a", "end": "b"},
        "gsc": GSC, "tracker": {}, "seo_issues": [], "sources": {}})
    monkeypatch.setattr(growth, "_fetch_robots", lambda domain: "")
    monkeypatch.setattr(growth, "_fetch_status", lambda url: 403 if url.endswith("robots.txt") else 200)
    growth.run_site(SITE, gd, NOW, ladder_run=lambda **kw: (bodies.append(kw["body"]), dict(WAITING))[1])
    assert json.loads(bodies[0])["site_files"] == {"llms.txt": True}


# --- the review reads what each page already has ----------------------------------------------

PAGE = """<html><head><title>Home | Cogentix</title><meta name="description" content="What we do."></head><body>
<header><a href="/careers.html">Careers</a></header><main><h2>Our services</h2><a href="services.html">Services</a>
<a href="https://www.cogentixresearch.com/contact.html#form">Contact</a><a href="https://other.com/x">Out</a>
<a href="mailto:a@b.com">Mail</a></main></body></html>"""


def test_page_facts_list_body_links_headings_and_meta():
    assert growth.page_facts("/", PAGE, SITE["domain"]) == {
        "path": "/", "title": "Home | Cogentix", "meta": "What we do.", "h2": ["Our services"],
        "links": ["/contact.html", "/services.html"]}


def test_page_facts_say_when_the_link_list_is_cut():
    html = "<main>" + "".join(f'<a href="/p{i}.html">x</a>' for i in range(30)) + "</main>"
    f = growth.page_facts("/", html, SITE["domain"])
    assert len(f["links"]) == 25 and f["links_not_shown"] == 5


def test_unreadable_pages_are_left_out_of_the_facts(monkeypatch):
    monkeypatch.setattr(growth, "_fetch_text", lambda url, limit=0: PAGE if url.endswith(".com/") else "")
    data = {"tracker_pages": [{"path": "/"}, {"path": "/blocked.html"}, {"path": "@evil.com/"}]}
    assert [f["path"] for f in growth.collect_page_facts(SITE["domain"], data)] == ["/"]


def test_link_the_page_already_has_is_dropped():
    text = json.dumps({"page_facts": [growth.page_facts("/", PAGE, SITE["domain"])]})
    p = {"type": "internal_link", "url": "https://cogentixresearch.com/", "title": "t",
         "after": "Add a link 'Contact' to /contact.html."}
    assert growth._valid(p, SITE["domain"], text) == (False, "the page already has this link")
    assert growth._valid({**p, "after": "Link to /contact.html and /panel.html."}, SITE["domain"], text)[0]
    assert growth._valid({**p, "url": "https://cogentixresearch.com/about.html"}, SITE["domain"], text)[0]


def test_brief_sent_to_claude_has_the_page_facts(gd, monkeypatch):
    bodies = []
    monkeypatch.setattr(growth, "_fetch_text", lambda url, limit=0: PAGE)
    monkeypatch.setattr(growth, "collect", lambda site, gd_, now, http=None: {
        "site": site["domain"], "bu": site.get("bu"), "window": {"start": "a", "end": "b"}, "gsc": GSC, "tracker": {},
        "tracker_pages": [{"path": "/", "views": 9, "visitors": 2}], "seo_issues": [], "sources": {}})
    growth.run_site(SITE, gd, NOW, robots_txt="", site_files={},
                    ladder_run=lambda **kw: (bodies.append(kw["body"]), dict(WAITING))[1])
    assert json.loads(bodies[0])["page_facts"][0]["links"] == ["/contact.html", "/services.html"]


def test_contradicted_proposals_are_dropped():
    from marketing import growth as G
    ctx = {"has_audit": True, "files": {"robots.txt": True, "llms.txt": True}, "rejected": [],
           "issues": {"meta_missing": {"x.com/blog"}},
           "pages": {"x.com/about": {"title": "About Cogentix Research | Market research", "meta_description": "m" * 120,
                                     "schema_types": ["Organization", "Service"]},
                     "x.com/blog": {"title": "Blog", "meta_description": ""}}}
    assert "sitemap" in G.contradicted({"type": "sitemap", "url": "https://x.com/sitemap.xml", "title": "Complete the sitemap"}, ctx)
    assert "exists" in G.contradicted({"type": "robots_policy", "url": "https://x.com/robots.txt", "title": "Create robots.txt"}, ctx)
    assert "meta description" in G.contradicted({"type": "meta_description", "url": "https://x.com/about", "title": "Add a meta"}, ctx)
    assert "characters" in G.contradicted({"type": "title", "url": "https://www.x.com/about/", "title": "Shorten title"}, ctx)
    assert "canonical" in G.contradicted({"type": "update_page", "url": "https://x.com/about", "title": "Add canonical tags"}, ctx)
    assert "Service".lower() in G.contradicted({"type": "schema", "url": "https://x.com/about", "title": "Add Service schema"}, ctx).lower()
    # real problems stay: the blog page has an open meta_missing issue
    assert G.contradicted({"type": "meta_description", "url": "https://x.com/blog", "title": "Add a meta"}, ctx) is None
    assert G.contradicted({"type": "new_article", "url": "https://x.com/blog/new.html", "title": "New guide"}, ctx) is None
    # a page the owner rejected before is not proposed again
    ctx["rejected"] = [("update_page", "x.com/contact", "the contact page already says what to include")]
    assert "rejected before" in G.contradicted({"type": "update_page", "url": "https://x.com/contact/", "title": "Clearer lead-in"}, ctx)
    # no crawl on file: nothing is dropped on crawl grounds
    assert G.contradicted({"type": "sitemap", "url": "https://x.com/sitemap.xml", "title": "x"},
                          {"has_audit": False, "files": {}, "rejected": [], "issues": {}, "pages": {}}) is None
