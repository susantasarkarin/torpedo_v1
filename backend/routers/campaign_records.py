"""
Campaign module: the records, their cold mail buckets, upload and duplicates.

All rules live in leads/campaign_buckets.py (which bucket), campaign_upload.py
(files) and campaign_duplicates.py (the same person twice). Nothing here sends
mail. Every route needs a login.
"""
import csv
import io
import json
import logging
import re
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from bson import ObjectId
from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse

from db import get_client
from leads import campaign_buckets as cb
from leads import campaign_duplicates as dup
from leads import campaign_upload as up
from session_state import verify_session

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/campaign-records", tags=["campaign-records"], dependencies=[Depends(verify_session)])

BUCKETS = list(cb.LABEL) + list(cb.WAITING)
SHOWN = ("name", "email", "email_status", "title", "company_name", "company_domain", "company_industry", "location",
         "linkedin_url", "business", "campaign_bucket", "campaign_reason", "campaign_status", "classification_basket",
         "source", "created_at", "lead_status", "seniority_level")
SUGGEST = {v: k for k, v in cb.BASKET.items()}
EXPORT = [("Record ID", "_id"), ("First name", "first_name"), ("Last name", "last_name"), ("Full name", "name"),
          ("Email", "email"), ("Email status", "email_status"), ("Other emails", "email_alternatives"),
          ("Job title", "title"), ("Company", "company_name"), ("Company domain", "company_domain"),
          ("Industry", "company_industry"), ("Company size", "company_size"), ("Location", "location"),
          ("LinkedIn", "linkedin_url"), ("Phone", "phone"), ("ICP", "business"), ("Goes to", "campaign_bucket"),
          ("Why", "campaign_reason"), ("Cold mail status", "campaign_status"), ("Source", "source"),
          ("Added", "created_at")]
BUCKET_NAME = {**cb.LABEL, "needs_icp": "Needs ICP", "check_email": "Email check", "no_email": "No email",
               "mailed_other": "Mailed by another brand", "blocked": "Do not mail"}


def _leads():
    return get_client()["email_automation"]["leads_enriched"]


def _query(bucket: str, q: str, reason: str = "", status: str = "", lead_status: str = "",
           seniority: str = "", location: str = "") -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if bucket:
        if bucket not in BUCKETS:
            raise HTTPException(400, "Unknown bucket")
        out["campaign_bucket"] = bucket
    if reason:
        out["campaign_reason"] = reason
    if status:
        out["campaign_status"] = status
    if lead_status == "Neutral":  # what the badge shows when nobody has set one
        out["lead_status"] = {"$in": ["Neutral", "", None]}
    elif lead_status:
        out["lead_status"] = lead_status
    if seniority:
        out["seniority_level"] = seniority
    if location.strip():
        out["location"] = {"$regex": re.escape(location.strip()), "$options": "i"}
    q = q.strip()
    if q:
        rx = {"$regex": re.escape(q), "$options": "i"}
        out["$or"] = [{f: rx} for f in ("name", "email", "company_name", "title", "company_domain")]
    return out


def _ids(raw: Any) -> List[ObjectId]:
    if not isinstance(raw, list) or not raw or len(raw) > 5000 or not all(ObjectId.is_valid(str(i)) for i in raw):
        raise HTTPException(400, "Choose between 1 and 5,000 records")
    return [ObjectId(str(i)) for i in raw]


@router.get("/summary")
def summary():
    client = get_client()
    counts: Dict[str, int] = {}
    statuses: Dict[str, Dict[str, int]] = {}
    reasons: Dict[str, Dict[str, int]] = {}
    for r in _leads().aggregate([{"$group": {"_id": {"b": "$campaign_bucket", "s": "$campaign_status",
                                                     "r": "$campaign_reason"}, "n": {"$sum": 1}}}]):
        k = r["_id"]
        b = k.get("b") or "needs_icp"
        counts[b] = counts.get(b, 0) + r["n"]
        for group, v in ((statuses, k.get("s")), (reasons, k.get("r"))):
            if v:
                d = group.setdefault(b, {})
                d[v] = d.get(v, 0) + r["n"]
    stop = client["torpedo"]["outreach_kill_switch"].find_one({"_id": "global"}) or {}
    return {"total": sum(counts.values()), "buckets": {b: counts.get(b, 0) for b in BUCKETS},
            "statuses": statuses, "reasons": reasons, "labels": BUCKET_NAME,
            "sending_paused": bool(stop.get("paused")), "paused_since": stop.get("updated_at")}


@router.get("/records")
def records(bucket: str = "", q: str = "", reason: str = "", status: str = "", lead_status: str = "",
            seniority: str = "", location: str = "", page: int = Query(1, ge=1), limit: int = Query(50, ge=1, le=200)):
    query = _query(bucket, q, reason, status, lead_status, seniority, location)
    col = _leads()
    total = col.count_documents(query)
    rows = []
    for d in col.find(query, {f: 1 for f in SHOWN}).sort([("created_at", -1), ("_id", -1)]).skip((page - 1) * limit).limit(limit):
        d["_id"] = str(d["_id"])
        # only a hint for a person to accept; nothing uses it to choose a bucket
        d["suggested_icp"] = SUGGEST.get(d.pop("classification_basket", None)) if not d.get("business") else None
        rows.append(d)
    return {"records": rows, "total": total, "page": page, "pages": max((total + limit - 1) // limit, 1)}


@router.get("/export.csv")
def export(bucket: str = "", q: str = "", reason: str = "", status: str = "", lead_status: str = "",
           seniority: str = "", location: str = "", user: str = Depends(verify_session)):
    query = _query(bucket, q, reason, status, lead_status, seniority, location)

    def cell(v):
        if v is None:
            return ""
        if isinstance(v, datetime):
            return v.strftime("%Y-%m-%d")
        if isinstance(v, list):
            return "; ".join(str(x) for x in v)
        v = " ".join(str(v).split())
        return "'" + v if v[:1] in "=+-@" and v else v  # Excel must not run it as a formula

    def lines():
        buf = io.StringIO()
        w = csv.writer(buf)
        buf.write("﻿")
        w.writerow([c for c, _ in EXPORT])
        for d in _leads().find(query, {f: 1 for _, f in EXPORT}):
            d["campaign_bucket"] = BUCKET_NAME.get(d.get("campaign_bucket"), "")
            w.writerow([cell(d.get(f)) for _, f in EXPORT])
            if buf.tell() > 64_000:
                yield buf.getvalue()
                buf.seek(0)
                buf.truncate()
        yield buf.getvalue()

    logger.info("[Campaign] %s downloaded records (bucket=%s)", user, bucket or "all")
    name = f"campaign_{bucket or 'all'}_{datetime.utcnow():%Y-%m-%d}.csv"
    return StreamingResponse(lines(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@router.post("/icp")
def set_icp(data: Dict[str, Any] = Body(...), user: str = Depends(verify_session)):
    """{"ids": [...], "icp": "sfw" | "cogentix" | "bimwave" | "No fit" | ""}"""
    icp = data.get("icp") or None
    if icp not in (None, cb.NO_FIT, *cb.LABEL):
        raise HTTPException(400, "Choose Survey Fieldwork, Cogentix Research, BIMwave or No fit")
    n = cb.set_icp(get_client(), _ids(data.get("ids")), icp, by=str(user))
    return {"updated": n}


# --- upload -----------------------------------------------------------------
def _json(raw: str, what: str) -> Dict[str, str]:
    try:
        d = json.loads(raw or "{}")
        assert isinstance(d, dict)
        return {str(k): str(v) for k, v in d.items() if v}
    except Exception:
        raise HTTPException(400, f"{what} could not be read")


def _plan(data: bytes, filename: str, mapping: str, icp_map: str, default_icp: str, replace: bool):
    allowed = {*cb.LABEL, cb.NO_FIT}
    icps = {k: v for k, v in _json(icp_map, "The ICP choices").items() if v in allowed}
    if default_icp and default_icp not in cb.LABEL:
        raise HTTPException(400, "Unknown ICP")
    try:
        headers, rows = up.read_table(data, filename)
        cols = _json(mapping, "The column choices") if mapping else up.match_columns(headers, rows)
        if not cols.get("email") and not cols.get("linkedin_url") and not cols.get("lead_id"):
            return headers, rows, cols, None  # the person matches it by hand
        return headers, rows, cols, up.plan(get_client(), headers, rows, cols, icps, default_icp or None, replace)
    except up.UploadError as e:
        raise HTTPException(400, str(e))


@router.post("/upload/preview")
def upload_preview(file: UploadFile = File(...), mapping: str = Form(""), icp_map: str = Form(""),
                   default_icp: str = Form(""), replace: bool = Form(False)):
    headers, rows, cols, p = _plan(file.file.read(), file.filename or "", mapping, icp_map, default_icp, replace)
    examples = {h: next((r[i] for r in rows[:200] if r[i]), "")[:80] for i, h in enumerate(headers)}
    out = {"columns": headers, "examples": examples, "mapping": cols, "rows": len(rows), "labels": BUCKET_NAME,
           "fields": [{"key": k, "label": v} for k, v in up.LABELS.items()]}
    if p:
        out.update({k: p[k] for k in ("summary", "icp_values", "icp_blank", "sample")})
    return out


def _run_upload(job_id: str, args: tuple, filename: str, user: str) -> None:
    jobs = get_client()["email_automation"][up.JOBS]

    def save(**kw):
        jobs.update_one({"_id": job_id}, {"$set": {**kw, "updated_at": datetime.utcnow()}})

    try:
        p = _plan(*args)[3]
        result = up.run(get_client(), p, filename, by=user, progress=lambda pct: save(percent=pct))
        save(status="done", percent=100, result={**p["summary"], **result})
    except HTTPException as e:
        save(status="failed", error=str(e.detail))
    except Exception as e:
        logger.exception("[Campaign] upload %s failed", job_id)
        save(status="failed", error="The upload stopped part-way. Upload the same file again; saved records are not duplicated.",
             detail=str(e)[:500])


@router.post("/upload/import")
def upload_import(tasks: BackgroundTasks, file: UploadFile = File(...), mapping: str = Form(...), icp_map: str = Form(""),
                  default_icp: str = Form(""), replace: bool = Form(False), user: str = Depends(verify_session)):
    filename = re.sub(r"[^\w .()-]", "", file.filename or "upload")[:120]
    data = file.file.read()
    if len(data) > up.MAX_BYTES:
        raise HTTPException(400, "The file is larger than 60 MB. Split it and upload the parts.")
    job_id = uuid.uuid4().hex
    now = datetime.utcnow()
    get_client()["email_automation"][up.JOBS].insert_one(
        {"_id": job_id, "kind": "upload", "file": filename, "by": str(user), "status": "running", "percent": 0,
         "created_at": now, "updated_at": now})
    tasks.add_task(_run_upload, job_id, (data, file.filename or "", mapping, icp_map, default_icp, replace), filename, str(user))
    return {"job_id": job_id}


@router.get("/jobs/{job_id}")
def job(job_id: str):
    d = get_client()["email_automation"][up.JOBS].find_one({"_id": job_id}, {"detail": 0})
    if not d:
        raise HTTPException(404, "Not found")
    # a server restart ends a running job without a word
    if d["status"] == "running" and (datetime.utcnow() - d["updated_at"]).total_seconds() > 600:
        d.update(status="failed", error="This stopped before it finished. Start it again; nothing is duplicated.")
    return d


# --- duplicates -------------------------------------------------------------
def _brief(d: Dict[str, Any]) -> Dict[str, Any]:
    return {"_id": str(d["_id"]), **{k: d.get(k) or "" for k in (
        "name", "email", "email_status", "title", "company_name", "linkedin_url", "business")}}


@router.get("/duplicates")
def duplicates(review: bool = False, page: int = Query(1, ge=1), limit: int = Query(25, ge=1, le=100)):
    client = get_client()
    groups = dup.find_groups(dup.all_records(client))
    sure = [g for g in groups if not g["review"]]
    chosen = [g for g in groups if g["review"]] if review else sure
    dead = cb.do_not_mail(client)
    out = []
    for g in chosen[(page - 1) * limit: page * limit]:
        p = dup.plan_merge(g["records"], dead)
        out.append({"how": g["how"], "review": g["review"], "icp_conflict": p["icp_conflict"],
                    "keep": {**_brief({**p["keep"], **p["set"]}), "other_emails": p["set"].get("merged_emails", [])},
                    "records": [_brief(d) for d in g["records"]]})
    return {"groups": out, "page": page, "pages": max((len(chosen) + limit - 1) // limit, 1),
            "people": len(sure), "extra": sum(len(g["records"]) - 1 for g in sure), "to_review": len(groups) - len(sure)}


def _run_merge(job_id: str, ids: Optional[List[List[str]]], user: str) -> None:
    client = get_client()
    jobs = client["email_automation"][up.JOBS]
    try:
        if ids:
            groups = [{"records": [{"_id": ObjectId(i)} for i in g], "how": "chosen by a person"} for g in ids]
        else:
            groups = [g for g in dup.find_groups(dup.all_records(client)) if not g["review"]]
        done = dup.merge(client, groups, by=user)
        jobs.update_one({"_id": job_id}, {"$set": {"status": "done", "percent": 100, "result": done,
                                                  "updated_at": datetime.utcnow()}})
    except Exception as e:
        logger.exception("[Campaign] merge %s failed", job_id)
        jobs.update_one({"_id": job_id}, {"$set": {
            "status": "failed", "error": "Merging stopped part-way. Start it again to finish the rest.",
            "detail": str(e)[:500], "updated_at": datetime.utcnow()}})


@router.post("/duplicates/merge")
def merge(tasks: BackgroundTasks, data: Dict[str, Any] = Body(...), user: str = Depends(verify_session)):
    """{"all": true} merges every sure match; {"groups": [[id, id], ...]} merges those a person checked."""
    groups = data.get("groups")
    if groups:
        if not isinstance(groups, list) or len(groups) > 500 or any(
                not isinstance(g, list) or len(g) < 2 or not all(ObjectId.is_valid(str(i)) for i in g) for g in groups):
            raise HTTPException(400, "Choose the records to merge")
        groups = [[str(i) for i in g] for g in groups]
    elif data.get("all") is not True:
        raise HTTPException(400, "Choose the records to merge")
    job_id = uuid.uuid4().hex
    now = datetime.utcnow()
    get_client()["email_automation"][up.JOBS].insert_one(
        {"_id": job_id, "kind": "merge", "by": str(user), "status": "running", "percent": 0, "created_at": now, "updated_at": now})
    tasks.add_task(_run_merge, job_id, groups, str(user))
    return {"job_id": job_id}
