"""
KB ask/draft jobs over Torpedo's model ladder (platform_core.ladder).

Every Claude call goes through ladder.escalate_json(). With API tiers available
it answers at once (job status "done"); otherwise, or with AI_QUEUE_ONLY=1, the
ladder saves the request in ai_governance.ai_queue and the Claude Code worker
answers it later through /api/ai-queue/next|answer. The prompt carries the full
numbered sources, so the worker needs nothing else.

A job (collection torpedo_settings.knowledge_base_jobs) keeps the user, kind,
question/brief, filters, citations and the queue request id (ladder._queue_key).
Polling a queued job reads the queue entry and takes the answer through
ladder._queued_answer(), the same check-and-mark-used path every ladder caller
uses on retry.
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from knowledge_base.prompts import RESULT_SCHEMA

logger = logging.getLogger(__name__)

COLLECTION = "knowledge_base_jobs"
QUEUE_GIVE_UP = timedelta(hours=72)
MISSING_GRACE = timedelta(minutes=10)

_indexes_done = False


def _ladder():
    from platform_core import ladder
    return ladder


def _col():
    global _indexes_done
    from db import settings
    col = settings()[COLLECTION]
    if not _indexes_done:
        try:
            col.create_index([("user", 1), ("created_at", -1)], name="user_created")
            col.create_index([("user", 1), ("conversation_id", 1), ("created_at", 1)],
                             name="user_conversation")
        except Exception as e:  # pragma: no cover - best effort
            logger.debug("knowledge_base_jobs index: %s", e)
        _indexes_done = True
    return col


def _now() -> datetime:
    return datetime.utcnow()


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if not dt:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def check_result(data: Any) -> List[str]:
    if not isinstance(data, dict) or not str(data.get("markdown") or "").strip():
        return ["markdown is empty"]
    return []


def _model_name(tier: Optional[str]) -> str:
    if not tier:
        return ""
    if tier == "claude_code":
        return "claude_code"
    try:
        return _ladder().cfg()["models"][tier]["model"]
    except Exception:
        return tier


def view(job: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "job_id": job["_id"],
        "conversation_id": job.get("conversation_id"),
        "kind": job.get("kind"),
        "status": job.get("status"),
        "result_markdown": job.get("result_markdown"),
        "citations": job.get("citations") or [],
        "question_or_brief": job.get("question_or_brief"),
        "created_at": _iso(job.get("created_at")),
        "answered_at": _iso(job.get("answered_at")),
        "model": job.get("model"),
        "error": job.get("error"),
    }


def create(*, user: str, kind: str, task: str, text: str, filters: Dict[str, Any], k: int,
           citations: List[Dict[str, Any]], system: str, prompt: str, max_tokens: int,
           immediate_markdown: Optional[str] = None,
           conversation_id: Optional[str] = None) -> Dict[str, Any]:
    """Create the job and run it through the ladder once (blocking: call via a thread).
    `immediate_markdown` finishes the job without any AI call (e.g. no sources)."""
    now = _now()
    job: Dict[str, Any] = {
        "_id": uuid.uuid4().hex, "user": user, "kind": kind, "task": task,
        "question_or_brief": text, "filters": filters, "k": k, "citations": citations,
        "status": "queued", "result_markdown": None, "model": None, "error": None,
        "queue_id": None, "created_at": now, "answered_at": None,
        "conversation_id": conversation_id,
    }
    if immediate_markdown is not None:
        job.update(status="done", result_markdown=immediate_markdown, model="none", answered_at=now)
    else:
        ladder = _ladder()
        job["queue_id"] = ladder._queue_key(task, system, prompt, RESULT_SCHEMA)
        try:
            data, tier, attempts = ladder.escalate_json(
                task=task, system=system, user=prompt, schema=RESULT_SCHEMA,
                check=check_result, max_tokens=max_tokens)
        except Exception as e:
            logger.error("kb %s ladder call failed: %s", task, e)
            data, tier, attempts = None, None, [{"status": "error", "problems": [str(e)[:200]]}]
        if data is not None:
            job.update(status="done", result_markdown=data["markdown"], model=_model_name(tier),
                       answered_at=_now())
        elif not any(a.get("status") == "queued" for a in attempts or []):
            problems = [p for a in attempts or [] for p in (a.get("problems") or [])]
            job.update(status="failed", error="; ".join(problems)[:300] or "AI is unavailable")
    _col().insert_one(job)
    logger.info("kb job %s user=%s kind=%s status=%s", job["_id"], user, kind, job["status"])
    return job


def resolve(job: Dict[str, Any]) -> Dict[str, Any]:
    """Advance a queued job from the ladder's queue. Blocking (Mongo)."""
    if job.get("status") != "queued" or not job.get("queue_id"):
        return job
    ladder = _ladder()
    now = _now()
    upd: Dict[str, Any] = {}
    try:
        gov = ladder._gov_db()
        q = gov["ai_queue"].find_one({"_id": job["queue_id"]},
                                     {"task": 1, "system": 1, "user": 1, "schema": 1, "status": 1})
        if q and q.get("status") in ("answered", "used"):
            data = ladder._queued_answer(gov, q.get("task"), q.get("system"), q.get("user"),
                                         q.get("schema"), check_result)
            if data is not None:
                upd = {"status": "done", "result_markdown": data["markdown"],
                       "model": "claude_code", "answered_at": now}
        created = job.get("created_at") or now
        if not upd and not q and now - created > MISSING_GRACE:
            upd = {"status": "failed", "error": "The request is missing from the AI queue"}
        elif not upd and now - created > QUEUE_GIVE_UP:
            upd = {"status": "failed", "error": "No answer from the AI queue within 72 hours"}
    except Exception as e:
        logger.warning("kb job %s resolve failed: %s", job.get("_id"), e)
        return job
    if upd:
        _col().update_one({"_id": job["_id"]}, {"$set": upd})
        job = {**job, **upd}
    return job


def get(job_id: str, user: str) -> Optional[Dict[str, Any]]:
    job = _col().find_one({"_id": job_id, "user": user})
    return resolve(job) if job else None


def recent(user: str, limit: int = 20) -> List[Dict[str, Any]]:
    docs = list(_col().find({"user": user}).sort("created_at", -1).limit(limit))
    return [resolve(d) for d in docs]


# ------------------------------------------------------------ chat conversations
# A conversation is the ordered list of a user's "chat" jobs sharing one
# conversation_id: each job is one user message plus the assistant's reply.

def conversation_jobs(user: str, conversation_id: str) -> List[Dict[str, Any]]:
    docs = list(_col().find({"user": user, "conversation_id": conversation_id})
                .sort("created_at", 1))
    return [resolve(d) for d in docs]


def conversations(user: str, limit: int = 50) -> List[Dict[str, Any]]:
    for d in _col().find({"user": user, "kind": "chat", "status": "queued"}).limit(50):
        resolve(d)          # refresh pending flags from the AI queue
    convs: Dict[str, Dict[str, Any]] = {}
    docs = _col().find({"user": user, "kind": "chat"},
                       {"conversation_id": 1, "question_or_brief": 1, "created_at": 1, "status": 1}
                       ).sort("created_at", -1).limit(3000)
    for d in docs:                       # newest first
        cid = d.get("conversation_id")
        if not cid:
            continue
        c = convs.setdefault(cid, {"conversation_id": cid, "updated_at": d.get("created_at"),
                                   "message_count": 0, "pending": False, "first": None})
        c["message_count"] += 1
        c["pending"] = c["pending"] or d.get("status") == "queued"
        c["first"] = d.get("question_or_brief")      # ends as the oldest message
    out = sorted(convs.values(), key=lambda c: c["updated_at"] or _now(), reverse=True)[:limit]
    return [{"conversation_id": c["conversation_id"], "title": title_of(c["first"]),
             "updated_at": _iso(c["updated_at"]), "message_count": c["message_count"],
             "pending": c["pending"]} for c in out]


def delete_conversation(user: str, conversation_id: str) -> int:
    return _col().delete_many({"user": user, "conversation_id": conversation_id}).deleted_count


def title_of(text: Optional[str]) -> str:
    t = " ".join(str(text or "").split())
    return (t[:60] + "…") if len(t) > 60 else (t or "New chat")
