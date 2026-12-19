"""Marketing > Websites: growth proposals (2026-12-07). Approve / reject; publish to a local clone only."""
import threading
from typing import Any, Dict

from bson import ObjectId
from fastapi import APIRouter, Body, Depends, HTTPException

from app.security import require
from marketing import growth, schema
from session_state import verify_session

router = APIRouter(prefix="/api/marketing/growth", tags=["Marketing"])
require_approve = require("approve")


def _gd(n):
    from database import get_database
    return get_database(n)


def _out(doc: Dict[str, Any]) -> Dict[str, Any]:
    doc = dict(doc)
    doc["id"] = str(doc.pop("_id"))
    for k in ("created_at", "updated_at", "decided_at", "deploy_started_at", "deployed_at"):
        if doc.get(k) is not None:
            doc[k] = doc[k].isoformat()
    return doc


@router.get("/proposals")
async def proposals(site: str = "", status: str = "proposed", user: str = Depends(verify_session)):
    q: Dict[str, Any] = {}
    if site:
        q["site"] = site
    if status == "action":      # everything waiting on the owner, plus work in progress so its status stays in view
        q["status"] = {"$in": ["proposed", "drafting", "drafted", "committed", "deploying", "deploy_failed"]}
    elif status and status != "all":
        q["status"] = status
    rows = list(_gd(schema.DB)["growth_proposals"].find(q).sort("created_at", -1).limit(200))
    runs = list(_gd(schema.DB)["growth_runs"].find({}, {"site": 1, "at": 1, "sources": 1, "totals": 1, "claude": 1,
                                                       "stored": 1}).sort("at", -1).limit(12))
    for r in runs:
        r["id"] = str(r.pop("_id"))
        r["at"] = r["at"].isoformat() if r.get("at") else None
    return {"proposals": [_out(r) for r in rows], "runs": runs}


@router.get("/scores")
async def scores(site: str = "", user: str = Depends(verify_session)):
    """Content scores: today's score per page (weakest first), change vs 7 / 28 days, index watch, site trend."""
    from marketing import content_score
    domains = [s["domain"].removeprefix("www.") for s in growth.sites(None)]
    if site and site.removeprefix("www.") not in domains:
        raise HTTPException(404, "unknown site")
    out = [content_score.latest(_gd, d) for d in ([site.removeprefix("www.")] if site else domains)]
    watch = list(_gd(schema.DB)["index_watch"].find({}, {"_id": 0}).sort("changed_at", -1).limit(100))
    for w in watch:
        for k in ("changed_at", "notified_at", "renotified_at", "indexed_seen_at", "flagged_at"):
            if w.get(k) is not None:
                w[k] = w[k].isoformat()
    return {"sites": out, "index_watch": watch}


@router.get("/scores/history")
async def score_history(site: str, key: str, days: int = 90, user: str = Depends(verify_session)):
    from marketing import content_score
    return {"site": site, "key": key, "history": content_score.history(_gd, site.removeprefix("www."), key, min(days, 365))}


@router.post("/run")
async def run_now(body: Dict[str, Any] = Body(default={}), user: str = Depends(require_approve)):
    """Run the analysis now for one site (domain) or all of them."""
    targets = [s for s in growth.sites(None) if not body.get("site") or s["domain"] == body["site"]]
    if not targets:
        raise HTTPException(404, "unknown site")
    return {"results": [growth.run_site(s, _gd) for s in targets]}


@router.post("/proposals/{pid}/publish")
async def publish(pid: str, user: str = Depends(require_approve)):
    if not ObjectId.is_valid(pid):
        raise HTTPException(400, "bad id")
    try:
        return growth.publish(_gd, pid)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/proposals/{pid}/deploy")
async def deploy(pid: str, user: str = Depends(require_approve)):
    if not ObjectId.is_valid(pid):
        raise HTTPException(400, "bad id")
    doc = _gd(schema.DB)["growth_proposals"].find_one({"_id": ObjectId(pid)})
    if not doc:
        raise HTTPException(404, "not found")
    if doc.get("status") not in growth.DEPLOYABLE:
        raise HTTPException(400, "only committed proposals can be deployed")
    # a build can take minutes: run it in the background, the client polls the list
    threading.Thread(target=growth.deploy, args=(_gd, pid, user), daemon=True).start()
    return {"status": "deploying"}


@router.post("/proposals/{pid}/{action}")
async def decide(pid: str, action: str, user: str = Depends(require_approve)):
    try:
        return growth.decide(_gd, pid, action, user)
    except LookupError:
        raise HTTPException(404, "not found")
    except ValueError as e:
        raise HTTPException(400, str(e))
