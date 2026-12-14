"""
Lead Import page: people from Skrapp and from an uploaded file, with the same
fields as Sales > Leads plus a Business unit (owner, 2026-12-13).

Rules are in leads/lead_import.py (files and saving) and leads/skrapp_pull.py
(the Skrapp lists). Nothing here sends mail. Every route needs a login.
"""
import json
import logging
import re
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from bson import ObjectId
from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Form, HTTPException, Query, UploadFile

from db import get_client
from leads import cold_mail
from leads import lead_import as li
from leads import lead_query as lq
from leads import skrapp_pull as sp
from leads.icp_check import LABEL
from leads.lead_query import UNITS
from session_state import verify_session

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/lead-import", tags=["lead-import"], dependencies=[Depends(verify_session)])


def _leads():
    return get_client()["email_automation"]["leads_enriched"]


def _base() -> Dict[str, Any]:
    """Records this page is about: pulled from Skrapp, or from an uploaded file. Hidden ones left out."""
    q = lq.hidden_clause()
    q["$and"] = [{"$or": [{"skrapp_imported_at": {"$exists": True}},
                          {"upload_lists": {"$exists": True, "$ne": []}},
                          {"source": {"$in": ["csv", "csv_import"]}}]}]
    return q


def _shape(d: Dict[str, Any]) -> Dict[str, Any]:
    d["business"] = d.get("business") or ""
    d["business_unit"] = lq.unit_key(d.get("business"))
    d["skrapp_lists"] = d.get("skrapp_lists") or []
    d["upload_lists"] = d.get("upload_lists") or []
    d["origin"] = "skrapp" if d.get("skrapp_imported_at") else "file"
    return d


@router.get("/records")
def records(page: int = Query(1, ge=1), limit: int = Query(50, ge=1, le=200), search: str = "", business: str = "",
            origin: str = "", lead_status: str = "", list: str = "", sort_by: Optional[str] = None,
            sort_order: Optional[str] = Query(None, pattern="^(asc|desc)$")):
    if business not in ("", "none", *UNITS):
        raise HTTPException(400, "Unknown business unit")
    if origin not in ("", "skrapp", "file"):
        raise HTTPException(400, "Unknown origin")
    query = _base()
    lq.apply_business(query, business)
    if origin:
        query["skrapp_imported_at"] = {"$exists": origin == "skrapp"}
    if list:
        query["skrapp_lists"] = list
    lq.apply_search(query, re.escape(search.strip()) or None)  # typed text, not a pattern
    lq.apply_lead_status(query, lead_status or None)
    rows, total = lq.fetch_page(_leads(), query, sort_by, sort_order, page, limit, default_sort="created_at")
    return {"leads": [_shape(d) for d in rows], "total": total, "page": page, "limit": limit,
            "pages": (total + limit - 1) // limit}


@router.get("/summary")
def summary():
    col = _leads()
    base = _base()
    total = col.count_documents(base)
    by = {k: col.count_documents({**base, "business": LABEL[k]}) for k in UNITS}
    from_skrapp = col.count_documents({**base, "skrapp_imported_at": {"$exists": True}})
    return {"total": total, "by_business": {**by, "none": total - sum(by.values())},
            "by_origin": {"skrapp": from_skrapp, "file": total - from_skrapp},
            "skrapp": sp.status(get_client())}


def _ids(data: Dict[str, Any]) -> List[ObjectId]:
    ids = data.get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > 500 or not all(ObjectId.is_valid(str(i)) for i in ids):
        raise HTTPException(400, "Choose between 1 and 500 people")
    return [ObjectId(str(i)) for i in ids]


@router.post("/cold-mail")
def add_to_cold_mail(data: Dict[str, Any] = Body(...), user: str = Depends(verify_session)):
    """{"ids": [...up to 500], "apply": bool}. Without apply: only says who would be added. Never sends mail."""
    return cold_mail.add_people(get_client(), _ids(data), data.get("apply") is True, str(user))


@router.post("/business")
def set_business(data: Dict[str, Any] = Body(...), user: str = Depends(verify_session)):
    """{"ids": [...up to 500], "business": "sfw" | "cogentix" | "bimwave" | ""}: only those records."""
    ids, unit = _ids(data), data.get("business") or ""
    if unit not in ("", *UNITS):
        raise HTTPException(400, "Choose Survey Fieldwork, Cogentix Research, BIMwave or Not set")
    now = datetime.utcnow()
    flt = {"_id": {"$in": ids}}
    if unit:
        upd = {"$set": {"business": LABEL[unit], "business_how": "set by a person", "business_by": str(user),
                        "business_at": now, "updated_at": now}}
    else:
        upd = {"$unset": {"business": "", "business_how": "", "business_by": "", "business_at": ""},
               "$set": {"updated_at": now}}
    r = _leads().update_many(flt, upd)
    return {"updated": int(getattr(r, "matched_count", 0) or 0)}


# --- Skrapp -------------------------------------------------------------------
@router.post("/skrapp/pull")
def skrapp_pull(tasks: BackgroundTasks):
    client = get_client()
    if sp.is_running(client):
        return {"started": False, "running": True}
    from leads import skrapp_client
    if not skrapp_client.is_configured(client):
        raise HTTPException(400, "No Skrapp key is set")
    tasks.add_task(sp.pull)
    return {"started": True, "running": True}


@router.put("/skrapp/lists/{list_id}/business")
def skrapp_list_business(list_id: str, data: Dict[str, Any] = Body(...), user: str = Depends(verify_session)):
    unit = data.get("business") or ""
    if unit not in ("", *UNITS):
        raise HTTPException(400, "Choose Survey Fieldwork, Cogentix Research, BIMwave or Not set")
    if not re.fullmatch(r"[\w-]{1,40}", list_id):
        raise HTTPException(400, "Unknown list")
    return sp.set_list_business(get_client(), list_id, unit, bool(data.get("existing")), str(user))


# --- upload -------------------------------------------------------------------
def _json(raw: str, what: str) -> Dict[str, str]:
    try:
        d = json.loads(raw or "{}")
        assert isinstance(d, dict)
        return {str(k): str(v) for k, v in d.items() if v}
    except Exception:
        raise HTTPException(400, f"{what} could not be read")


def _options(icp_map: str, default_business: str):
    if default_business and default_business not in UNITS:
        raise HTTPException(400, "Unknown business unit")
    return {k: v for k, v in _json(icp_map, "The business unit choices").items() if v in UNITS}, default_business or None


def _plan(data: bytes, filename: str, mapping: str, icp_map: str, default_business: str, replace: bool):
    units, default = _options(icp_map, default_business)
    try:
        headers, rows = li.read_table(data, filename)
        cols = _json(mapping, "The column choices") if mapping else li.match_columns(headers, rows)
        if not cols.get("email") and not cols.get("linkedin_url"):
            return headers, rows, cols, None  # the person matches it by hand
        return headers, rows, cols, li.plan(get_client(), headers, rows, cols, units, default, replace)
    except li.UploadError as e:
        raise HTTPException(400, str(e))


@router.post("/file/preview")
def file_preview(file: UploadFile = File(...), mapping: str = Form(""), icp_map: str = Form(""),
                 default_business: str = Form(""), replace: bool = Form(False)):
    headers, rows, cols, p = _plan(file.file.read(), file.filename or "", mapping, icp_map, default_business, replace)
    examples = {h: [r[i] for r in rows[:200] if r[i]][:3] for i, h in enumerate(headers)}
    out: Dict[str, Any] = {"columns": headers, "examples": examples, "mapping": cols, "rows": len(rows),
                           "fields": [{"key": k, "label": v} for k, v in li.LABELS.items()],
                           "summary": None, "business_values": [], "business_blank": 0, "sample": []}
    if p:
        out.update({k: p[k] for k in ("summary", "business_values", "business_blank", "sample")})
    else:
        out["problem"] = "Match a column to Email or LinkedIn profile, so each person can be recognised."
    return out


def _run_upload(job_id: str, args: tuple, filename: str, user: str) -> None:
    jobs = get_client()["email_automation"][li.JOBS]

    def save(**kw):
        jobs.update_one({"_id": job_id}, {"$set": {**kw, "updated_at": datetime.utcnow()}})

    try:
        p = _plan(*args)[3]
        if not p:
            raise HTTPException(400, "Match a column to Email or LinkedIn profile, so each person can be recognised.")
        result = li.run(get_client(), p, filename, by=user, progress=lambda pct: save(percent=pct))
        save(status="done", percent=100, result={**p["summary"], **result})
    except HTTPException as e:
        save(status="failed", error=str(e.detail))
    except Exception as e:
        logger.exception("[LeadImport] upload %s failed", job_id)
        save(status="failed", error="The import stopped part-way. Upload the same file again; saved people are not duplicated.",
             detail=str(e)[:500])


@router.post("/file/import")
def file_import(tasks: BackgroundTasks, file: UploadFile = File(...), mapping: str = Form(...), icp_map: str = Form(""),
                default_business: str = Form(""), replace: bool = Form(False), user: str = Depends(verify_session)):
    filename = re.sub(r"[^\w .()-]", "", file.filename or "upload")[:120]
    data = file.file.read()
    if len(data) > li.MAX_BYTES:
        raise HTTPException(400, "The file is larger than 60 MB. Split it and upload the parts.")
    _options(icp_map, default_business)
    cols = _json(mapping, "The column choices")
    if not cols.get("email") and not cols.get("linkedin_url"):
        raise HTTPException(400, "Match a column to Email or LinkedIn profile, so each person can be recognised.")
    job_id = uuid.uuid4().hex
    now = datetime.utcnow()
    get_client()["email_automation"][li.JOBS].insert_one(
        {"_id": job_id, "kind": "file", "file": filename, "by": str(user), "status": "running", "percent": 0,
         "created_at": now, "updated_at": now})
    tasks.add_task(_run_upload, job_id, (data, file.filename or "", mapping, icp_map, default_business, replace),
                   filename, str(user))
    return {"job_id": job_id}


@router.get("/jobs/{job_id}")
def job(job_id: str):
    d = get_client()["email_automation"][li.JOBS].find_one({"_id": job_id}, {"detail": 0})
    if not d:
        raise HTTPException(404, "Not found")
    # a server restart ends a running job without a word
    if d["status"] == "running" and (datetime.utcnow() - d["updated_at"]).total_seconds() > 600:
        d.update(status="failed", error="This stopped before it finished. Start it again; nothing is duplicated.")
    return {"status": d["status"], "percent": d.get("percent", 0), "result": d.get("result"), "error": d.get("error")}
