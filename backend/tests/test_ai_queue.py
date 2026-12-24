"""Claude Code queue (2026-12-03): unanswered AI requests are queued, answered
by a Claude Code scheduled task, and returned to the job on its next retry
after the job's own checks."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from platform_core import ladder
from routers import ai_queue


def _match(doc, q):
    for k, v in q.items():
        have = doc.get(k)
        if isinstance(v, dict):
            for op, arg in v.items():
                if op == "$in" and have not in arg: return False
                if op == "$lt" and not (have is not None and have < arg): return False
        elif have != v:
            return False
    return True


class _Cur(list):
    def sort(self, *a, **k): return self
    def limit(self, n): return _Cur(self[:n])


class _Col:
    def __init__(self): self.docs = []
    def find_one(self, q=None, proj=None):
        q = q or {}
        return next((d for d in self.docs if _match(d, q)), None)
    def find(self, q, proj=None): return _Cur(d for d in self.docs if _match(d, q))
    def count_documents(self, q): return sum(1 for d in self.docs if _match(d, q))
    def insert_one(self, d): self.docs.append(dict(d))
    def _apply(self, d, u):
        d.update(u.get("$set", {}))
        for k, n in u.get("$inc", {}).items(): d[k] = d.get(k, 0) + n
    def update_one(self, q, u, upsert=False):
        d = self.find_one(q)
        if d is None and upsert:
            d = {k: v for k, v in q.items() if not isinstance(v, dict)}; d.update(u.get("$setOnInsert", {})); self.docs.append(d)
        if d is None:
            return type("R", (), {"modified_count": 0})()
        self._apply(d, u); return type("R", (), {"modified_count": 1})()
    def update_many(self, q, u):
        for d in [d for d in self.docs if _match(d, q)]: self._apply(d, u)
    def aggregate(self, pipeline): return []


class _Db(dict):
    def __missing__(self, k): self[k] = _Col(); return self[k]


@pytest.fixture
def db(monkeypatch):
    d = _Db()
    monkeypatch.setattr(ladder, "_gov_db", lambda: d)
    monkeypatch.setattr(ladder, "cfg", lambda: {"enabled": True, "models": {}, "default_tiers": []})
    monkeypatch.setenv("AI_QUEUE_KEY", "k1")
    return d


SCHEMA = {"type": "object", "properties": {"label": {"type": "string"}}, "required": ["label"]}


def _ask(db, check=lambda d: []):
    return ladder.escalate_json(task="t", system="sys", user="hello", schema=SCHEMA, check=check, db=db)


def test_unanswered_request_is_queued_then_answer_is_returned(db):
    data, tier, att = _ask(db)
    assert data is None and att[-1]["status"] == "queued"
    assert db["ai_queue"].count_documents({"status": "pending"}) == 1
    app = FastAPI(); app.include_router(ai_queue.router); c = TestClient(app)
    assert c.get("/api/ai-queue/next").status_code == 401
    items = c.get("/api/ai-queue/next", headers={"X-AI-Queue-Key": "k1"}).json()["items"]
    assert items[0]["system"] == "sys" and items[0]["user"] == "hello"
    r = c.post("/api/ai-queue/answer", headers={"X-AI-Queue-Key": "k1"},
               json={"answers": [{"id": items[0]["id"], "answer": {"label": "client"}}]}).json()
    assert r["stored"] == 1
    data, tier, _ = _ask(db)
    assert data == {"label": "client"} and tier == "claude_code"
    assert _ask(db)[0] == {"label": "client"}          # stays usable for repeat calls


def test_answer_failing_the_callers_check_goes_back_to_pending(db):
    _ask(db)
    key = db["ai_queue"].find_one()["_id"]
    db["ai_queue"].update_one({"_id": key}, {"$set": {"status": "answered", "answer": {"label": "bogus"}}})
    data, _, _ = _ask(db, check=lambda d: [] if d["label"] in ("client", "vendor") else ["unknown label"])
    assert data is None
    doc = db["ai_queue"].find_one({"_id": key})
    assert doc["status"] == "pending" and doc["rejected_problems"] == ["unknown label"]


def test_wrong_key_and_bad_answers_refused(db):
    app = FastAPI(); app.include_router(ai_queue.router); c = TestClient(app)
    assert c.get("/api/ai-queue/stats", headers={"X-AI-Queue-Key": "nope"}).status_code == 401
    _ask(db)
    rid = db["ai_queue"].find_one()["_id"]
    r = c.post("/api/ai-queue/answer", headers={"X-AI-Queue-Key": "k1"},
               json={"answers": [{"id": rid, "answer": "not json object"}, {"id": "missing", "answer": {"a": 1}}]}).json()
    assert r["stored"] == 0 and r["refused"] == 2


def test_queue_only_skips_api_tiers(db, monkeypatch):
    monkeypatch.setattr(ladder, "cfg", lambda: {"enabled": True, "models": {"haiku": {}}, "default_tiers": ["haiku"]})
    monkeypatch.setenv("AI_QUEUE_ONLY", "1")
    called = []
    data, tier, att = ladder.escalate_json(task="t", system="s", user="u", schema=SCHEMA, check=lambda d: [],
                                           db=db, cloud_transport=lambda **k: called.append(1))
    assert called == [] and att[-1]["status"] == "queued"


def test_second_skip_of_the_same_request_is_final(db):
    _ask(db)
    app = FastAPI(); app.include_router(ai_queue.router); c = TestClient(app)
    h = {"X-AI-Queue-Key": "k1"}
    for expected in ("pending", "skipped"):
        rid = c.get("/api/ai-queue/next", headers=h).json()["items"][0]["id"]
        c.post("/api/ai-queue/answer", headers=h, json={"answers": [{"id": rid, "skip": "sources too thin"}]})
        doc = db["ai_queue"].find_one({"_id": rid})
        assert doc["status"] == expected and doc["skip_reason"] == "sources too thin"
    assert c.get("/api/ai-queue/next", headers=h).json()["items"] == []     # not handed out again
