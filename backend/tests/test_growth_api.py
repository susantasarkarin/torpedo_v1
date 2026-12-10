"""Growth proposals API (2026-12-07): list, approve, reject, publish refusal."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from marketing import growth
from routers import marketing_growth as router_mod
from tests.test_growth import DB, SITE  # reuse the in-memory stand-in


@pytest.fixture
def client(monkeypatch):
    db = DB()
    monkeypatch.setattr(router_mod, "_gd", lambda n: db)
    app = FastAPI()
    app.include_router(router_mod.router)
    app.dependency_overrides[router_mod.verify_session] = lambda: "tester"
    app.dependency_overrides[router_mod.require_approve] = lambda: "owner"
    growth.store(lambda n: db, SITE, "run1", [{"type": "title", "url": "https://cogentixresearch.com/a",
                                               "title": "T", "after": "A", "evidence": [], "rationale": "r",
                                               "metric": "m", "before": "x", "file": "index.html"}])
    return TestClient(app), db


def test_list_returns_open_proposals_with_ids(client):
    c, _ = client
    body = c.get("/api/marketing/growth/proposals").json()
    assert len(body["proposals"]) == 1 and body["proposals"][0]["status"] == "proposed"
    assert body["proposals"][0]["id"]


def test_approve_then_publish_refuses_when_no_clone_is_configured(client, monkeypatch):
    c, _ = client
    pid = c.get("/api/marketing/growth/proposals").json()["proposals"][0]["id"]
    monkeypatch.delenv("GROWTH_REPO_COGENTIXRESEARCH_COM", raising=False)
    approved = c.post(f"/api/marketing/growth/proposals/{pid}/approve").json()
    assert approved["status"] == "approved" and approved["draft"]["status"] == "approved"   # no clone: no drafting
    r = c.post(f"/api/marketing/growth/proposals/{pid}/publish").json()
    assert r["status"] == "approved" and "no local clone" in r["reason"]


def test_reject_twice_is_refused(client):
    c, _ = client
    pid = c.get("/api/marketing/growth/proposals").json()["proposals"][0]["id"]
    assert c.post(f"/api/marketing/growth/proposals/{pid}/reject").status_code == 200
    assert c.post(f"/api/marketing/growth/proposals/{pid}/approve").status_code == 400


def test_bad_action_and_unknown_id(client):
    c, _ = client
    assert c.post("/api/marketing/growth/proposals/0123456789abcdef01234567/nope").status_code == 400
    assert c.post("/api/marketing/growth/proposals/0123456789abcdef01234567/approve").status_code == 404


def test_deploy_refuses_a_proposal_that_is_not_committed(client):
    c, _ = client
    pid = c.get("/api/marketing/growth/proposals").json()["proposals"][0]["id"]
    assert c.post(f"/api/marketing/growth/proposals/{pid}/deploy").status_code == 400


def test_deploy_starts_in_background_for_a_committed_proposal(client, monkeypatch):
    c, db = client
    import threading
    from bson import ObjectId
    pid = c.get("/api/marketing/growth/proposals").json()["proposals"][0]["id"]
    db["growth_proposals"].update_one({"_id": ObjectId(pid)}, {"$set": {"status": "committed"}})
    started = threading.Event()
    seen = []

    def fake_deploy(gd, proposal_id, user):
        seen.append((proposal_id, user))
        started.set()

    monkeypatch.setattr(growth, "deploy", fake_deploy)
    r = c.post(f"/api/marketing/growth/proposals/{pid}/deploy")
    assert r.status_code == 200 and r.json() == {"status": "deploying"}
    assert started.wait(5) and seen == [(pid, "owner")]
