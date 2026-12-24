"""
Claude Code queue (owner, 2026-12-03): the AI requests Torpedo's jobs could not
get answered by an API model (platform_core/ladder.py saves them), served to a
Claude Code cloud scheduled task that answers them on the owner's Claude Code
subscription. The task never holds Torpedo credentials or database access:

  GET  /api/ai-queue/next?limit=20[&task=...]   claim pending requests
  POST /api/ai-queue/answer                     {"answers": [{"id", "answer"} | {"id", "skip"}]}
  GET  /api/ai-queue/stats                      counts by task and status

Auth: header X-AI-Queue-Key must equal AI_QUEUE_KEY (env). In the cloud
environment the key is a "network secret" attached to requests for this host,
so the scheduled task itself never sees it. auth_guard lets /ai-queue/ through
to this check.

Each answer is stored as-is; the job that asked judges it with its own checks
on its next retry (a failing answer goes back to pending).
"""
import hmac
import json
import os
from datetime import datetime, timedelta
from typing import Any, Dict, List

from fastapi import APIRouter, Body, HTTPException, Query, Request

router = APIRouter(prefix="/api/ai-queue", tags=["AI queue (Claude Code)"])

CLAIM_TTL = timedelta(hours=2)
MAX_ANSWER_BYTES = 200_000


def _col():
    from platform_core.ladder import _gov_db
    return _gov_db()["ai_queue"]


def _auth(request: Request) -> None:
    key = os.getenv("AI_QUEUE_KEY", "")
    sent = request.headers.get("x-ai-queue-key", "")
    if not key or not sent or not hmac.compare_digest(sent, key):
        raise HTTPException(status_code=401, detail="unauthorized")


@router.get("/next")
def next_requests(request: Request, limit: int = Query(20, ge=1, le=100), task: str = Query(None)) -> Dict[str, Any]:
    _auth(request)
    col, now = _col(), datetime.utcnow()
    col.update_many({"status": "claimed", "claimed_at": {"$lt": now - CLAIM_TTL}}, {"$set": {"status": "pending"}})
    q: Dict[str, Any] = {"status": "pending"}
    if task:
        q["task"] = task
    items: List[Dict[str, Any]] = []
    for d in col.find(q, {"task": 1, "system": 1, "user": 1, "schema": 1, "max_tokens": 1,
                          "rejected_problems": 1}).sort("created_at", 1).limit(limit):
        col.update_one({"_id": d["_id"], "status": "pending"}, {"$set": {"status": "claimed", "claimed_at": now}})
        items.append({"id": d["_id"], "task": d.get("task"), "system": d.get("system"), "user": d.get("user"),
                      "schema": d.get("schema"), "max_tokens": d.get("max_tokens"),
                      "previous_answer_rejected_because": d.get("rejected_problems")})
    return {"items": items, "pending_left": col.count_documents({"status": "pending"})}


@router.post("/answer")
def answer(request: Request, data: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    _auth(request)
    col, now = _col(), datetime.utcnow()
    stored = skipped = refused = 0
    for a in (data.get("answers") or [])[:200]:
        rid = str(a.get("id") or "")
        if not rid:
            refused += 1
            continue
        if a.get("skip"):
            # one retry: a second skip of the same exact request is final (it never changes, so
            # asking again only re-spends the worker's time); the caller sees skip_reason
            prev = col.find_one({"_id": rid}, {"skips": 1}) or {}
            col.update_one({"_id": rid, "status": {"$in": ["pending", "claimed"]}},
                           {"$set": {"status": "skipped" if (prev.get("skips") or 0) >= 1 else "pending",
                                     "skip_reason": str(a["skip"])[:300], "skipped_at": now},
                            "$inc": {"skips": 1}})
            skipped += 1
            continue
        ans = a.get("answer")
        if not isinstance(ans, (dict, list)) or len(json.dumps(ans, default=str)) > MAX_ANSWER_BYTES:
            refused += 1
            continue
        r = col.update_one({"_id": rid, "status": {"$in": ["pending", "claimed"]}},
                           {"$set": {"status": "answered", "answer": ans, "answered_at": now,
                                     "answered_by": "claude_code"}})
        stored += r.modified_count
        refused += 1 - r.modified_count
    return {"stored": stored, "skipped": skipped, "refused": refused,
            "pending_left": col.count_documents({"status": "pending"})}


@router.get("/stats")
def stats(request: Request) -> Dict[str, Any]:
    _auth(request)
    out: Dict[str, Dict[str, int]] = {}
    for r in _col().aggregate([{"$group": {"_id": {"task": "$task", "status": "$status"}, "n": {"$sum": 1}}}]):
        out.setdefault(r["_id"]["task"] or "?", {})[r["_id"]["status"] or "?"] = r["n"]
    return {"by_task": out}
