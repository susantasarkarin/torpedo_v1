"""
KNOWLEDGE BASE ROUTER  (/api/kb/*)

Search, read, ask and draft over the company's past market-research work and
email threads. Retrieval is the local kb-search service (KB_SEARCH_URL, default
http://127.0.0.1:8765); generation goes through Torpedo's model ladder (platform_core.ladder.escalate_json),
which answers at once when an API tier is available and otherwise queues the
request for the Claude Code worker (AI_QUEUE_ONLY=1 on the VM). /ask and /draft
therefore return a job; poll GET /api/kb/jobs/{job_id}. All routes need a
logged-in user.
"""

import asyncio
import logging
import time
import uuid
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from app.security import require
from knowledge_base import client as kb
from knowledge_base import jobs, prompts
from knowledge_base.docx_export import build_docx, safe_filename

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/kb", tags=["Knowledge Base"])

require_read = require("read")

MAX_TEXT = 4000
MAX_BRIEF = 8000  # the frontend appends pinned references to the brief
MAX_K = 30
MAX_EXPORT_CHARS = 400_000
ASK_MAX_TOKENS = 2500
DRAFT_MAX_TOKENS = 8000
NO_SOURCES_ANSWER = ("The knowledge base has no sources that match this question. "
                     "Try different wording or fewer filters.")


# ============================================================ models

class KBFilters(BaseModel):
    doc_type: Optional[List[str]] = None
    source: Optional[str] = None
    project: Optional[str] = None
    counterparty: Optional[str] = None
    year_from: Optional[int] = None
    year_to: Optional[int] = None


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=MAX_TEXT)
    filters: KBFilters = Field(default_factory=KBFilters)
    k: int = Field(12, ge=1)

    @field_validator("question")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("question is empty")
        return v


class DraftRequest(BaseModel):
    kind: Literal["proposal", "questionnaire", "case_study", "email_reply"]
    brief: str = Field(..., min_length=1, max_length=MAX_BRIEF)
    filters: KBFilters = Field(default_factory=KBFilters)
    k: int = Field(16, ge=1)

    @field_validator("brief")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("brief is empty")
        return v


class ChatRequest(BaseModel):
    conversation_id: Optional[str] = Field(None, max_length=64)
    message: str = Field(..., min_length=1, max_length=MAX_BRIEF)
    k: int = Field(12, ge=1)

    @field_validator("message")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("message is empty")
        return v


class ExportRequest(BaseModel):
    title: str = Field("", max_length=300)
    markdown: str = Field(..., max_length=MAX_EXPORT_CHARS)
    kind: str = Field("", max_length=40)


# ============================================================ helpers

def _search_params(q: str, k: int, filters: Dict[str, Any], mode: str = "hybrid") -> Dict[str, Any]:
    doc_type = filters.get("doc_type")
    if isinstance(doc_type, (list, tuple)):
        doc_type = ",".join(str(d).strip() for d in doc_type if str(d).strip())
    return {
        "q": q,
        "k": max(1, min(int(k), MAX_K)),
        "mode": mode,
        "doc_type": doc_type,
        "source": filters.get("source"),
        "project": filters.get("project"),
        "counterparty": filters.get("counterparty"),
        "year_from": filters.get("year_from"),
        "year_to": filters.get("year_to"),
    }


def _queued_view(job: Dict[str, Any]) -> Dict[str, Any]:
    v = jobs.view(job)
    return {**v, "queued_at": v["created_at"]}


# ============================================================ routes

@router.get("/health")
async def kb_health(_user: str = Depends(require_read)):
    try:
        health = await kb.get_json("/health")
    except HTTPException:
        return {"ok": False, "vectors": 0, "stats": None}
    try:
        stats = await kb.get_json("/stats")
    except HTTPException:
        stats = None
    return {"ok": bool(health.get("ok")), "vectors": int(health.get("vectors") or 0), "stats": stats}


@router.get("/facets")
async def kb_facets(_user: str = Depends(require_read)):
    return await kb.get_json("/facets")


@router.get("/search")
async def kb_search(
    q: str = Query(..., min_length=1, max_length=MAX_TEXT),
    k: int = Query(8, ge=1),
    doc_type: Optional[str] = Query(None, description="Comma-separated doc types"),
    source: Optional[str] = Query(None, description="document | email"),
    project: Optional[str] = None,
    counterparty: Optional[str] = None,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    mode: Literal["hybrid", "vector", "keyword"] = "hybrid",
    user: str = Depends(require_read),
):
    started = time.monotonic()
    params = _search_params(q, k, {
        "doc_type": doc_type, "source": source, "project": project,
        "counterparty": counterparty, "year_from": year_from, "year_to": year_to,
    }, mode)
    data = await kb.search(params)
    took = int((time.monotonic() - started) * 1000)
    logger.info("kb search user=%s k=%s mode=%s results=%s took_ms=%s",
                user, params["k"], mode, len(data["results"]), took)
    return {"results": data["results"], "took_ms": took}


@router.get("/document/{doc_id:path}")
async def kb_document(doc_id: str, _user: str = Depends(require_read)):
    return await kb.get_json(f"/document/{quote(doc_id, safe='')}", passthrough_404=True)


@router.post("/ask")
async def kb_ask(body: AskRequest, user: str = Depends(require_read)):
    filters = body.filters.model_dump(exclude_none=True)
    data = await kb.search(_search_params(body.question, body.k, filters))
    results = data["results"]
    sources, citations = prompts.build_sources(results)
    logger.info("kb ask user=%s k=%s sources=%s", user, body.k, len(results))
    job = await asyncio.to_thread(
        jobs.create, user=user, kind="ask", task="kb_ask", text=body.question,
        filters=filters, k=body.k, citations=citations, system=prompts.ASK_SYSTEM,
        prompt=prompts.ask_prompt(body.question, sources), max_tokens=ASK_MAX_TOKENS,
        immediate_markdown=None if results else NO_SOURCES_ANSWER)
    return _queued_view(job)


@router.post("/draft")
async def kb_draft(body: DraftRequest, user: str = Depends(require_read)):
    filters = prompts.merge_filters(body.filters.model_dump(exclude_none=True), body.kind)
    hint = prompts.KIND_QUERY_HINT.get(body.kind, "")
    query = f"{body.brief[:1500]} {hint}".strip()
    data = await kb.search(_search_params(query, body.k, filters))
    results = data["results"]
    sources, citations = prompts.build_sources(results)
    logger.info("kb draft user=%s kind=%s k=%s sources=%s", user, body.kind, body.k, len(results))
    job = await asyncio.to_thread(
        jobs.create, user=user, kind=body.kind, task=f"kb_draft_{body.kind}", text=body.brief,
        filters=filters, k=body.k, citations=citations, system=prompts.draft_system(body.kind),
        prompt=prompts.draft_prompt(body.kind, body.brief, sources), max_tokens=DRAFT_MAX_TOKENS)
    return _queued_view(job)


# ------------------------------------------------------------ AI Assistant chat

CHAT_MAX_TOKENS = 8000


@router.post("/chat")
async def kb_chat(body: ChatRequest, user: str = Depends(require_read)):
    """One chat turn: retrieve sources for the message (plus the previous user
    message, so short follow-ups still find the right material), then queue a
    grounded answer that also sees the conversation so far."""
    cid = body.conversation_id or uuid.uuid4().hex
    history_jobs = []
    if body.conversation_id:
        history_jobs = await asyncio.to_thread(jobs.conversation_jobs, user, cid)
    prev_user = history_jobs[-1].get("question_or_brief") if history_jobs else ""
    query = (f"{body.message} {prev_user}" if len(body.message) < 120 and prev_user
             else body.message)[:1500]
    data = await kb.search(_search_params(query, body.k, {}))
    results = data["results"]
    sources, citations = prompts.build_sources(results)
    history = [{"user": j.get("question_or_brief"), "assistant": j.get("result_markdown")}
               for j in history_jobs if j.get("status") == "done" and j.get("result_markdown")]
    logger.info("kb chat user=%s conversation=%s turn=%s sources=%s",
                user, cid, len(history_jobs) + 1, len(results))
    job = await asyncio.to_thread(
        jobs.create, user=user, kind="chat", task="kb_chat", text=body.message,
        filters={}, k=body.k, citations=citations, system=prompts.CHAT_SYSTEM,
        prompt=prompts.chat_prompt(history, body.message, sources),
        max_tokens=CHAT_MAX_TOKENS, conversation_id=cid)
    return jobs.view(job)


@router.get("/conversations")
async def kb_conversations(limit: int = Query(50, ge=1, le=200), user: str = Depends(require_read)):
    return {"conversations": await asyncio.to_thread(jobs.conversations, user, limit)}


@router.get("/conversations/{conversation_id}")
async def kb_conversation(conversation_id: str, user: str = Depends(require_read)):
    docs = await asyncio.to_thread(jobs.conversation_jobs, user, conversation_id)
    if not docs:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"conversation_id": conversation_id,
            "title": jobs.title_of(docs[0].get("question_or_brief")),
            "messages": [jobs.view(d) for d in docs]}


@router.delete("/conversations/{conversation_id}")
async def kb_delete_conversation(conversation_id: str, user: str = Depends(require_read)):
    n = await asyncio.to_thread(jobs.delete_conversation, user, conversation_id)
    if not n:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"ok": True, "deleted": n}


@router.get("/jobs")
async def kb_jobs(limit: int = Query(20, ge=1, le=100), user: str = Depends(require_read)):
    docs = await asyncio.to_thread(jobs.recent, user, limit)
    return {"jobs": [jobs.view(d) for d in docs]}


@router.get("/jobs/{job_id}")
async def kb_job(job_id: str, user: str = Depends(require_read)):
    job = await asyncio.to_thread(jobs.get, job_id, user)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return jobs.view(job)


@router.post("/export/docx")
async def kb_export_docx(body: ExportRequest, user: str = Depends(require_read)):
    try:
        content = await asyncio.to_thread(build_docx, body.title, body.markdown, body.kind)
    except Exception as e:
        logger.error("kb docx export failed: %s", e)
        raise HTTPException(status_code=500, detail="Could not build the Word document")
    filename = safe_filename(body.title)
    logger.info("kb export user=%s kind=%s bytes=%s", user, body.kind, len(content))
    return StreamingResponse(
        iter([content]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
