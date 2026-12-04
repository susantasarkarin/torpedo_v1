"""Knowledge Base router (/api/kb): kb-search proxy, ask/draft grounding, docx export."""

import io

import httpx
import pytest
from docx import Document
from fastapi import FastAPI
from fastapi.testclient import TestClient

from knowledge_base import client as kb_client
from knowledge_base import docx_export
from knowledge_base import jobs as kb_jobs
from routers import knowledge_base as kbr
from tests._fakemongo import FakeDB

RESULTS = [
    {"id": "c1", "doc_id": "d1", "source": "document", "doc_type": "proposal",
     "project": "P1", "year": 2015, "title": "Retail U&A proposal", "counterparty": None,
     "party": None, "heading_path": ["Sample design"], "md_path": "a.md",
     "source_rel": "Proposals/a.docx", "has_table": True,
     "text": "| Market | n |\n|---|---|\n| UK | 500 |", "score": 0.9},
    {"id": "c2", "doc_id": "d2", "source": "document", "doc_type": "costing",
     "project": "P1", "year": 2015, "title": "Retail costing", "counterparty": None,
     "party": None, "heading_path": "Costs", "md_path": "b.md",
     "source_rel": "Costings/b.xlsx", "has_table": False, "text": "CPI GBP 4.50", "score": 0.7},
]


def _fake_kb_service(calls):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if path == "/health":
            return httpx.Response(200, json={"ok": True, "vectors": 1234})
        if path == "/stats":
            return httpx.Response(200, json={"documents": 10, "emails": 5, "chunks": 99, "embedded": 99})
        if path == "/facets":
            return httpx.Response(200, json={"doc_type": [{"value": "proposal", "count": 3}],
                                             "source": [], "year": [], "project": []})
        if path == "/search":
            return httpx.Response(200, json={"results": RESULTS})
        if path == "/document/d1":
            return httpx.Response(200, json={"_id": "d1", "title": "Retail U&A proposal", "markdown": "# x"})
        if path.startswith("/document/"):
            return httpx.Response(404, json={"detail": "not found"})
        return httpx.Response(500)
    return handler


@pytest.fixture
def calls(monkeypatch):
    seen = []
    real = httpx.AsyncClient

    def factory(*a, **kw):
        kw["transport"] = httpx.MockTransport(_fake_kb_service(seen))
        return real(*a, **kw)
    monkeypatch.setattr(kb_client.httpx, "AsyncClient", factory)
    return seen


class FakeLadder:
    """Stands in for platform_core.ladder's queue API (escalate_json, _queue_key,
    _queued_answer, _gov_db) over an in-memory ai_governance DB."""

    def __init__(self, answer_now=False):
        self.gov = FakeDB()
        self.answer_now = answer_now
        self.calls = []

    def _queue_key(self, task, system, user, schema):
        import hashlib, json
        return hashlib.sha256(json.dumps([task, system, user, schema], sort_keys=True).encode()).hexdigest()

    def escalate_json(self, *, task, system, user, schema, check, max_tokens=None, **kw):
        self.calls.append({"task": task, "system": system, "user": user, "schema": schema})
        if self.answer_now:
            return {"markdown": "Sample of 500 in the UK [1]."}, "haiku", [{"tier": "haiku", "status": "ok"}]
        self.gov["ai_queue"].update_one(
            {"_id": self._queue_key(task, system, user, schema)},
            {"$setOnInsert": {"task": task, "system": system, "user": user, "schema": schema,
                              "status": "pending"}}, upsert=True)
        return None, None, [{"tier": "claude_code", "status": "queued"}]

    def _queued_answer(self, db, task, system, user, schema, check):
        doc = db["ai_queue"].find_one({"_id": self._queue_key(task, system, user, schema),
                                       "status": {"$in": ["answered", "used"]}})
        if not doc or check(doc.get("answer")):
            return None
        db["ai_queue"].update_one({"_id": doc["_id"]}, {"$set": {"status": "used"}})
        return doc["answer"]

    def _gov_db(self):
        return self.gov

    def cfg(self):
        return {"models": {"haiku": {"model": "claude-haiku-test"}}}


def _install_ladder(monkeypatch, fake):
    from platform_core import ladder
    for name in ("escalate_json", "_queue_key", "_queued_answer", "_gov_db", "cfg"):
        monkeypatch.setattr(ladder, name, getattr(fake, name), raising=False)
    jobs_col = FakeDB()["knowledge_base_jobs"]
    monkeypatch.setattr(kb_jobs, "_col", lambda: jobs_col)
    return fake


@pytest.fixture
def ai(monkeypatch):
    return _install_ladder(monkeypatch, FakeLadder())


@pytest.fixture
def ai_now(monkeypatch):
    return _install_ladder(monkeypatch, FakeLadder(answer_now=True))


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(kbr.router)
    app.dependency_overrides[kbr.require_read] = lambda: "tester"
    return TestClient(app)


def test_every_route_requires_login():
    for route in kbr.router.routes:
        deps = [d.call for d in route.dependant.dependencies]
        assert kbr.require_read in deps, route.path


def test_health_with_stats(client, calls):
    r = client.get("/api/kb/health")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "vectors": 1234,
                        "stats": {"documents": 10, "emails": 5, "chunks": 99, "embedded": 99}}


def test_service_down_returns_503(client, monkeypatch):
    monkeypatch.setenv("KB_SEARCH_URL", "http://127.0.0.1:1")
    r = client.get("/api/kb/search", params={"q": "retail"})
    assert r.status_code == 503
    assert r.json() == {"detail": "Knowledge base service unavailable"}
    h = client.get("/api/kb/health")
    assert h.status_code == 200 and h.json()["ok"] is False


def test_search_proxies_params_and_caps_k(client, calls):
    r = client.get("/api/kb/search", params={"q": "retail", "k": 99, "doc_type": "proposal,costing",
                                             "source": "document", "year_from": 2014})
    assert r.status_code == 200
    body = r.json()
    assert len(body["results"]) == 2 and isinstance(body["took_ms"], int)
    params = calls[-1].url.params
    assert params["k"] == "30"
    assert params["doc_type"] == "proposal,costing"
    assert params["mode"] == "hybrid"
    assert "project" not in params  # empty filters are not forwarded


def test_facets_and_document_404(client, calls):
    assert client.get("/api/kb/facets").json()["doc_type"][0]["value"] == "proposal"
    assert client.get("/api/kb/document/d1").json()["_id"] == "d1"
    assert client.get("/api/kb/document/missing").status_code == 404


def test_ask_queues_job_then_worker_answer_completes_it(client, calls, ai):
    r = client.post("/api/kb/ask", json={"question": "What sample did we use for retail?",
                                        "filters": {"doc_type": ["proposal"], "year_from": 2014},
                                        "k": 12})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "queued" and body["job_id"] and body["queued_at"]
    assert [c["n"] for c in body["citations"]] == [1, 2]
    assert body["citations"][0]["heading_path"] == "Sample design"
    assert body["citations"][1]["source_rel"] == "Costings/b.xlsx"
    assert calls[-1].url.params["doc_type"] == "proposal"

    # the queued prompt is self-contained: full numbered sources + grounding rules + schema
    sent = ai.calls[0]
    assert sent["task"] == "kb_ask"
    assert "[1] Retail U&A proposal" in sent["user"] and "| UK | 500 |" in sent["user"]
    assert "[2] Retail costing" in sent["user"]
    assert "ONLY" in sent["system"] and '"markdown"' in sent["system"]
    assert sent["schema"]["required"] == ["markdown"]

    job_id = body["job_id"]
    assert client.get(f"/api/kb/jobs/{job_id}").json()["status"] == "queued"

    # the Claude Code worker answers through /api/ai-queue/answer
    ai.gov["ai_queue"].update_one({}, {"$set": {"status": "answered",
                                                 "answer": {"markdown": "n=500 in the UK [1]."}}})
    job = client.get(f"/api/kb/jobs/{job_id}").json()
    assert job["status"] == "done"
    assert job["result_markdown"] == "n=500 in the UK [1]."
    assert job["model"] == "claude_code" and job["answered_at"]
    assert job["question_or_brief"] == "What sample did we use for retail?"
    assert len(job["citations"]) == 2

    listed = client.get("/api/kb/jobs", params={"limit": 5}).json()["jobs"]
    assert [j["job_id"] for j in listed] == [job_id]


def test_ask_answers_immediately_when_an_api_tier_answers(client, calls, ai_now):
    body = client.post("/api/kb/ask", json={"question": "sample?"}).json()
    assert body["status"] == "done"
    assert body["result_markdown"].startswith("Sample of 500")
    assert body["model"] == "claude-haiku-test"


def test_jobs_are_private_to_their_user(client, calls, ai):
    job_id = client.post("/api/kb/ask", json={"question": "sample?"}).json()["job_id"]
    client.app.dependency_overrides[kbr.require_read] = lambda: "someone-else"
    assert client.get(f"/api/kb/jobs/{job_id}").status_code == 404
    assert client.get("/api/kb/jobs").json()["jobs"] == []


def test_ask_rejects_overlong_question(client):
    r = client.post("/api/kb/ask", json={"question": "x" * 5000})
    assert r.status_code == 422


def test_draft_biases_retrieval_by_kind(client, calls, ai):
    r = client.post("/api/kb/draft", json={"kind": "proposal", "brief": "UK retail U&A, n=500"})
    assert r.status_code == 200
    assert r.json()["status"] == "queued" and len(r.json()["citations"]) == 2
    assert calls[-1].url.params["doc_type"] == "proposal,costing"
    assert ai.calls[0]["task"] == "kb_draft_proposal"
    assert "Investment" in ai.calls[0]["system"] and "[to be confirmed]" in ai.calls[0]["system"]
    assert "Why Cogentix Research" in ai.calls[0]["system"]

    client.post("/api/kb/draft", json={"kind": "email_reply", "brief": "Client asks for a quote"})
    assert calls[-1].url.params["source"] == "email"


def test_pipe_and_html_table_parsing():
    rows = docx_export.parse_pipe_table(["| A | B |", "|:--|--:|", "| 1 | x \\| y |"])
    assert rows == [["A", "B"], ["1", "x | y"]]
    html = "<table><tr><th>Market</th><th>n</th></tr><tr><td>UK</td><td>500</td></tr></table>"
    assert docx_export.parse_html_table(html) == [["Market", "n"], ["UK", "500"]]


def test_export_docx_has_tables_and_branding(client):
    md = ("# Proposal\n\nIntro with **bold** and *italic* [1].\n\n"
          "## Sample design\n\n| Market | n |\n|---|---|\n| UK | 500 |\n| DE | 400 |\n\n"
          "<table><tr><th>Week</th><th>Task</th></tr><tr><td>1</td><td>Fieldwork</td></tr></table>\n\n"
          "- point one\n- point two\n\n1. first\n2. second\n")
    r = client.post("/api/kb/export/docx", json={"title": "Retail U&A", "markdown": md, "kind": "proposal"})
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    assert r.headers["content-disposition"].endswith('.docx"')
    doc = Document(io.BytesIO(r.content))

    # cover block + pipe table + html table
    assert len(doc.tables) == 3
    cover_text = doc.tables[0].cell(0, 0).text
    assert "COGENTIX" in cover_text and "Retail U&A" in cover_text
    assert "Human insights that drive better decisions" in cover_text

    pipe = doc.tables[1]
    assert [c.text for c in pipe.rows[0].cells] == ["Market", "n"]
    assert [c.text for c in pipe.rows[2].cells] == ["DE", "400"]
    assert 'w:fill="E8890B"' in pipe.rows[0].cells[0]._tc.xml
    assert 'w:fill="FFFBEB"' in pipe.rows[2].cells[0]._tc.xml
    assert doc.tables[2].cell(1, 1).text == "Fieldwork"

    texts = [p.text for p in doc.paragraphs]
    assert "Sample design" in texts
    assert any(p.style.name == "List Bullet" and p.text == "point one" for p in doc.paragraphs)
    assert "1. first" in texts
    bold = [r for p in doc.paragraphs for r in p.runs if r.text == "bold"]
    assert bold and bold[0].bold

    footer = doc.sections[0].footer.paragraphs[0]
    assert "www.cogentixresearch.com" in footer.text
    assert "PAGE" in footer._p.xml


def test_chat_conversation_lifecycle(client, calls, ai):
    r = client.post("/api/kb/chat", json={"message": "What sample did we use for retail?"})
    assert r.status_code == 200
    first = r.json()
    cid = first["conversation_id"]
    assert cid and first["status"] == "queued" and first["citations"]
    assert ai.calls[0]["task"] == "kb_chat"
    assert "(new conversation)" in ai.calls[0]["user"]
    assert "LATEST MESSAGE:\nWhat sample did we use for retail?" in ai.calls[0]["user"]

    convs = client.get("/api/kb/conversations").json()["conversations"]
    assert convs[0]["conversation_id"] == cid and convs[0]["pending"] is True
    assert convs[0]["title"].startswith("What sample")

    # worker answers turn 1; turn 2 sees it as history and searches with context
    ai.gov["ai_queue"].update_one({}, {"$set": {"status": "answered",
                                                 "answer": {"markdown": "n=500 in the UK [1]."}}})
    r2 = client.post("/api/kb/chat", json={"conversation_id": cid, "message": "and the CPI?"})
    assert r2.json()["conversation_id"] == cid
    prompt2 = ai.calls[-1]["user"]
    assert "USER: What sample did we use for retail?" in prompt2
    assert "ASSISTANT: n=500 in the UK [1]." in prompt2
    assert "and the CPI? What sample" in calls[-1].url.params["q"]

    conv = client.get(f"/api/kb/conversations/{cid}").json()
    assert [m["question_or_brief"] for m in conv["messages"]] == [
        "What sample did we use for retail?", "and the CPI?"]
    assert conv["messages"][0]["status"] == "done"
    assert conv["messages"][1]["status"] == "queued"

    assert client.delete(f"/api/kb/conversations/{cid}").json()["ok"] is True
    assert client.get(f"/api/kb/conversations/{cid}").status_code == 404
    assert client.get("/api/kb/conversations").json()["conversations"] == []


def test_conversations_are_private(client, calls, ai):
    cid = client.post("/api/kb/chat", json={"message": "hello"}).json()["conversation_id"]
    client.app.dependency_overrides[kbr.require_read] = lambda: "someone-else"
    assert client.get(f"/api/kb/conversations/{cid}").status_code == 404
    assert client.get("/api/kb/conversations").json()["conversations"] == []
