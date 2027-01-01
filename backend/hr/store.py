"""HR collections (database hr_db, files in GridFS so the nightly Mongo backup covers them)."""
import hashlib
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from bson import ObjectId

STAGES = ["new", "shortlisted", "interview", "offer", "hired", "rejected", "past"]   # past = applied long before the module existed
MAILBOX = "info@surveyfieldwork.com"          # info@cogentixresearch.com is an alias of it

JOB_SEED = [   # the roles on cogentixresearch.com/careers (2027-01-01)
    ("research-manager-quant", "Research Manager – Quantitative", "Full-time", "Own quant study design, questionnaire logic, analysis plans and client-ready reporting for brand and product studies.",
     ["research manager", "quantitative research", "quant research"], 0),
    ("qual-research-executive", "Qualitative Research Executive", "Full-time", "Moderate IDIs/FGDs, support discussion guides, synthesize themes and contribute to insight presentations.",
     ["qual research", "qualitative"], 1),
    ("fieldwork-coordinator", "Fieldwork / Project Coordinator", "Full-time", "Manage sample, field progress, quality checks and client updates for multi-market online studies.",
     ["fieldwork", "project coordinator"], 0),
    ("panel-operations", "Panel Operations Associate", "Full-time", "Support panel recruitment, profiling, quality monitoring and partner coordination across markets.",
     ["panel operation", "panel analyst", "research operation"], 0),
    ("data-analyst", "Data Analyst – Insights", "Full-time", "Clean data, build tables, run significance tests, support conjoint/MaxDiff and prepare chart-ready outputs.",
     ["data analyst", "data analytics", "data analysis", "mis analyst", "research data"], 0),
    ("survey-programmer", "Survey Programmer", "Full-time", "Program complex questionnaires (logic, quotas, multi-language), test thoroughly and support field launches.",
     ["survey programm"], 0),
    ("client-relationship-manager", "Client Relationship Manager", "Full-time", "Own client communication, scoping, proposals and delivery oversight for key accounts.",
     ["client relationship"], 0),
    ("business-development", "Business Development Executive", "Full-time", "Identify opportunities, run discovery calls and convert proposals for panel, fieldwork and full-service research.",
     ["business development"], 0),
    ("coding-specialist", "Open-End Coding Specialist", "Full-time", "Code verbatims consistently, maintain code frames and support quality review for multi-language projects.",
     ["open end coding", "coding specialist"], 0),
    ("research-intern", "Intern – Market Research", "Internship", "Support live market research projects.",
     ["intern", "internship", "sip"], 5),
]


def client():
    from database import get_client
    return get_client()


def db():
    return client()["hr_db"]


def fs():
    import gridfs
    return gridfs.GridFS(db(), collection="files")


def setup(d=None) -> None:
    d = d if d is not None else db()
    d["candidates"].create_index("emails")
    d["candidates"].create_index("phones")
    d["candidates"].create_index([("stage", 1), ("last_applied_at", -1)])
    d["applications"].create_index("candidate_id")
    d["messages"].create_index("status")
    if not d["jobs"].count_documents({}):
        now = datetime.utcnow()
        for i, (code, title, kind, about, kw, pr) in enumerate(JOB_SEED):
            d["jobs"].insert_one({"_id": code, "title": title, "type": kind, "location": "Bangalore", "about": about, "keywords": kw,
                                  "priority": pr, "status": "open", "order": i, "created_at": now})


def save_file(data: bytes, filename: str, mime: str, files=None, **meta) -> Dict[str, Any]:
    files = files if files is not None else fs()
    sha = hashlib.sha256(data).hexdigest()
    fid = files.put(data, filename=filename[:200], metadata={"sha256": sha, "mime": mime, **meta})
    return {"id": fid, "filename": filename[:200], "mime": mime, "size": len(data), "sha256": sha}


def find_person(d, mails: List[str], tels: List[str], name: str) -> Optional[Dict[str, Any]]:
    """Same email = same person. Same phone only when the names share a word too."""
    from hr.resume import words
    if mails:
        hit = d["candidates"].find_one({"emails": {"$in": mails}})
        if hit:
            return hit
    if tels:
        for hit in d["candidates"].find({"phones": {"$in": tels}}):
            if not name or not hit.get("name") or words(name) & words(hit["name"]):
                return hit
    return None


def event(text: str, by: str = "Torpedo") -> Dict[str, Any]:
    return {"at": datetime.utcnow(), "by": by, "text": text}


def record_application(d, person: Dict[str, Any], app: Dict[str, Any], files: List[Dict[str, Any]], resume_text: str,
                       job_id: Optional[str], *, past: bool = False) -> ObjectId:
    """One candidate per person, one application per email. Safe to run twice for the same email."""
    now, when = datetime.utcnow(), app["received_at"]
    done = d["applications"].find_one({"_id": app["_id"]})
    if done:
        return done["candidate_id"]
    have = find_person(d, person["emails"], person["phones"], person["name"])
    if have is None:
        cid = d["candidates"].insert_one({
            "name": person["name"], "emails": person["emails"], "phones": person["phones"], "links": person.get("links") or [],
            "stage": "past" if past else "new", "stage_at": now, "job_id": job_id, "applied_for": app.get("applied_for"),
            "first_applied_at": when, "last_applied_at": when, "applications": 1, "files": files, "resume_text": resume_text,
            "profile": {}, "profile_status": "pending", "edited": [], "notes": [], "rating": None,
            "history": [event(f"Applied: {app.get('applied_for') or 'no subject'}")], "created_at": now, "updated_at": now}).inserted_id
    else:
        cid = have["_id"]
        newest = when >= have["last_applied_at"]
        seen = {f["sha256"] for f in have.get("files") or []}
        fresh = [f for f in files if f["sha256"] not in seen]
        upd: Dict[str, Any] = {
            "emails": have["emails"] + [e for e in person["emails"] if e not in have["emails"]],
            "phones": have["phones"] + [p for p in person["phones"] if p not in have["phones"]],
            "links": (have.get("links") or []) + [x for x in person.get("links") or [] if x not in (have.get("links") or [])],
            "files": (fresh + have["files"]) if newest else (have["files"] + fresh),
            "first_applied_at": min(when, have["first_applied_at"]), "last_applied_at": max(when, have["last_applied_at"]),
            "updated_at": now}
        if not have.get("name") and person["name"]:
            upd["name"] = person["name"]
        if resume_text and (newest or not have.get("resume_text")) and resume_text != have.get("resume_text"):
            upd.update(resume_text=resume_text, profile_status="pending", ai_input=None)
        if newest:
            upd["applied_for"] = app.get("applied_for")
            if job_id and "job_id" not in (have.get("edited") or []):
                upd["job_id"] = job_id
            if have["stage"] == "past" and not past:
                upd.update(stage="new", stage_at=now)
        d["candidates"].update_one({"_id": cid}, {"$set": upd, "$inc": {"applications": 1},
                                                  "$push": {"history": event(f"Applied again: {app.get('applied_for') or 'no subject'}")}})
    d["applications"].insert_one({**app, "candidate_id": cid, "job_id": job_id, "files": [f["id"] for f in files], "created_at": now})
    return cid


def erase(d, cand: Dict[str, Any], files=None) -> None:
    """Remove a person: files, applications and the record. The mail id stays, so the next scan does not bring them back."""
    files = files if files is not None else fs()
    for f in cand.get("files") or []:
        files.delete(f["id"])
    ids = [a["_id"] for a in d["applications"].find({"candidate_id": cand["_id"]})]
    for a in d["applications"].find({"candidate_id": cand["_id"]}):
        for fid in a.get("files") or []:
            files.delete(fid)
    d["messages"].update_many({"_id": {"$in": ids}}, {"$set": {"status": "erased", "subject": None, "from": None, "reason": "deleted in HR"}})
    d["applications"].delete_many({"candidate_id": cand["_id"]})
    d["candidates"].delete_one({"_id": cand["_id"]})


def rx(q: str) -> Dict[str, str]:
    return {"$regex": re.escape(q.strip()[:80]), "$options": "i"}
