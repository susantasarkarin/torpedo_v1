"""
HR: candidates from the info@ mailbox, jobs, pipeline, employees. Admins only.

  GET    /api/hr/overview
  GET    /api/hr/candidates                 q, stage, job, min_exp, resume, check, sort, page, page_size
  POST   /api/hr/candidates                 add one by hand (form: file, name, email, phone, job_id)
  GET    /api/hr/candidates/export          the filtered list as .xlsx
  GET    /api/hr/candidates/{id}            with applications and employee link
  PATCH  /api/hr/candidates/{id}            stage, job_id, rating, interview, details
  DELETE /api/hr/candidates/{id}            erase the person and their files
  POST   /api/hr/candidates/{id}/notes      {text}
  POST   /api/hr/candidates/{id}/email      {subject, text}: sent from info@
  POST   /api/hr/candidates/{id}/hire       {title, joined_on}: makes an employee
  GET    /api/hr/files/{id}
  GET    /api/hr/review, POST /api/hr/review/{mail_id} {applicant: bool}
  GET/POST /api/hr/jobs, PATCH /api/hr/jobs/{id}
  GET/POST /api/hr/employees, PATCH /api/hr/employees/{id}, POST /api/hr/employees/{id}/files
  GET/PUT  /api/hr/settings                 the automatic acknowledgement

Logic: backend/hr/.
"""
import io
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from bson import ObjectId
from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Response, UploadFile

from hr import cv, intake, resume as R, store as S
from platform_core.audit import log_action
from session_state import verify_session


def admin(response: Response, user: str = Depends(verify_session)) -> str:
    from routers.ops_surveys import _is_admin
    if not _is_admin(user):
        raise HTTPException(403, "HR is open to admins only")
    response.headers["Cache-Control"] = "no-store"
    return user


router = APIRouter(prefix="/api/hr", tags=["HR"], dependencies=[Depends(admin)])

MAX_UPLOAD = 20 * 1024 * 1024
SORTS = {"newest": [("last_applied_at", -1)], "fit": [("fit", -1), ("last_applied_at", -1)],
         "experience": [("profile.experience_years", -1), ("last_applied_at", -1)], "name": [("name", 1)]}
PROFILE_TEXT = tuple(cv.TEXT) + ("current_title", "current_company")
EMPLOYEE_TEXT = ("name", "title", "department", "email", "phone", "location", "type", "joined_on", "left_on", "notes")


def oid(v: str) -> ObjectId:
    if not ObjectId.is_valid(v):
        raise HTTPException(404, "Not found")
    return ObjectId(v)


def text(v: Any, limit: int = 300) -> Optional[str]:
    if v is not None and not isinstance(v, (str, int, float)):
        raise HTTPException(400, "Text expected")
    return (str(v).strip()[:limit] or None) if v is not None else None


def day(v: Any) -> Optional[str]:
    v = text(v, 10)
    if v:
        try:
            datetime.strptime(v, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(400, "Date must be YYYY-MM-DD")
    return v


def out(v: Any) -> Any:
    if isinstance(v, ObjectId):
        return str(v)
    if isinstance(v, datetime):
        return v.isoformat() + "Z"
    if isinstance(v, list):
        return [out(x) for x in v]
    if isinstance(v, dict):
        return {("id" if k == "_id" else k): out(x) for k, x in v.items()}
    return v


def candidate(cid: str) -> Dict[str, Any]:
    c = S.db()["candidates"].find_one({"_id": oid(cid)})
    if not c:
        raise HTTPException(404, "Candidate not found")
    return c


def wanted(q: str = "", stage: str = "", job: str = "", min_exp: Optional[float] = None, resume: str = "", check: bool = False,
           degree: str = "", max_ctc: Optional[float] = None, notice: Optional[int] = None) -> Dict[str, Any]:
    f: Dict[str, Any] = {}
    if stage == "active":
        f["stage"] = {"$in": ["new", "shortlisted", "interview", "offer"]}
    elif stage:
        f["stage"] = stage
    if job:
        f["job_id"] = None if job == "none" else job
    if min_exp is not None:
        f["profile.experience_years"] = {"$gte": min_exp}
    if degree:
        f["profile.highest_degree"] = {"$in": cv.LEVELS[:cv.LEVELS.index(degree) + 1]} if degree in cv.LEVELS else degree
    if max_ctc is not None:
        f["profile.expected_ctc_lpa"] = {"$lte": max_ctc}
    if notice is not None:
        f["profile.notice_days"] = {"$lte": notice}
    if resume == "no":
        f["files"] = []
    if check:
        f["check"] = {"$nin": [None, ""]}
    if q.strip():
        f["$and"] = [{"$or": [{k: S.rx(w)} for k in ("name", "emails", "phones", "applied_for", "profile.skills", "profile.city", "profile.work.company", "profile.education.institution", "resume_text")]}
                     for w in q.split()[:6]]
    return f


LIST_FIELDS = {"resume_text": 0, "replies": 0, "history": 0, "notes": 0, "ai_input": 0, "links": 0}


@router.get("/overview")
def overview():
    d, week = S.db(), datetime.utcnow() - timedelta(days=7)
    c = d["candidates"]
    stages = {r["_id"]: r["n"] for r in c.aggregate([{"$group": {"_id": "$stage", "n": {"$sum": 1}}}])}
    by_job = {r["_id"]: r["n"] for r in c.aggregate([{"$match": {"stage": {"$in": S.STAGES[:4]}}}, {"$group": {"_id": "$job_id", "n": {"$sum": 1}}}])}
    state = d["state"].find_one({"_id": "intake"}) or {}
    now = datetime.utcnow().isoformat()[:16]
    return out({
        "stages": {s: stages.get(s, 0) for s in S.STAGES}, "total": sum(stages.values()),
        "this_week": c.count_documents({"last_applied_at": {"$gte": week}}),
        "jobs": [{"_id": j["_id"], "title": j["title"], "n": by_job.get(j["_id"], 0)} for j in d["jobs"].find({"status": "open"}).sort("order", 1)],
        "no_job": by_job.get(None, 0),
        "interviews": list(c.find({"stage": "interview", "interview.at": {"$gte": now}}, {"name": 1, "interview": 1, "job_id": 1}).sort("interview.at", 1).limit(8)),
        "latest": list(c.find({}, {"name": 1, "applied_for": 1, "last_applied_at": 1, "fit": 1, "stage": 1}).sort("last_applied_at", -1).limit(8)),
        "review": d["messages"].count_documents({"status": "review"}), "check": c.count_documents({"check": {"$nin": [None, ""]}}),
        "reading": c.count_documents({"profile_status": "pending"}), "employees": d["employees"].count_documents({"left_on": None}),
        "mailbox": {"last_ok": state.get("last_ok"), "error": state.get("error")}})


# ------------------------------------------------------------------ candidates
@router.get("/candidates")
def candidates(q: str = "", stage: str = "", job: str = "", min_exp: Optional[float] = None, resume: str = "", check: bool = False,
               degree: str = "", max_ctc: Optional[float] = None, notice: Optional[int] = None, sort: str = "newest", page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=500)):
    col, f = S.db()["candidates"], wanted(q, stage, job, min_exp, resume, check, degree, max_ctc, notice)
    rows = col.find(f, LIST_FIELDS).sort(SORTS.get(sort, SORTS["newest"]) + [("_id", 1)]).skip((page - 1) * page_size).limit(page_size)
    return {"rows": out(list(rows)), "total": col.count_documents(f)}


@router.get("/candidates/export")
def export(q: str = "", stage: str = "", job: str = "", min_exp: Optional[float] = None, resume: str = "", check: bool = False, degree: str = "",
           max_ctc: Optional[float] = None, notice: Optional[int] = None, sort: str = "newest", user: str = Depends(admin)):
    d = S.db()
    titles = {j["_id"]: j["title"] for j in d["jobs"].find({})}
    found = list(d["candidates"].find(wanted(q, stage, job, min_exp, resume, check, degree, max_ctc, notice), LIST_FIELDS).sort(SORTS.get(sort, SORTS["newest"])))
    data = workbook(found, titles)
    log_action(actor=user, action="hr_export", entity_type="candidate", entity_id="list", metadata={"rows": len(found)})
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="candidates-{datetime.utcnow():%Y-%m-%d}.xlsx"'})


def workbook(found: List[Dict[str, Any]], titles: Dict[str, str]) -> bytes:
    """One sheet for people and one per kind of row, joined by name and email."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    join = lambda v: ", ".join(v or [])
    sheets: Dict[str, List[list]] = {
        "Candidates": [["Name", "Email", "Phone", "City", "State", "Country", "Stage", "Role", "Applied for", "Fit", "Level", "Experience (years)", "Internship (months)",
                        "Current or last title", "Current or last company", "Working now", "Past companies", "Average stay (months)", "Current CTC", "Current CTC (LPA)",
                        "Expected CTC", "Expected CTC (LPA)", "Notice period", "Available from", "Relocation", "Work mode", "Highest degree", "Skills", "Languages",
                        "Awards", "Publications", "Leadership", "Summary", "Links", "First applied", "Last applied", "Resume file"]],
        "Work history": [["Name", "Email", "Company", "Title", "Type", "City", "Joined", "Left", "Months", "Duties", "Achievements", "Tools"]],
        "Education": [["Name", "Email", "Level", "Degree", "Subject", "Institution", "Start", "End", "Marks", "Marks %"]],
        "Projects": [["Name", "Email", "Project", "About", "Tools", "Link", "Date"]],
        "Certifications": [["Name", "Email", "Certificate", "Issued by", "Date"]]}
    for c in found:
        p = c.get("profile") or {}
        who = [c.get("name"), (c["emails"] or [None])[0]]
        sheets["Candidates"].append([
            c.get("name"), join(c["emails"]), join(c["phones"]), p.get("city"), p.get("state"), p.get("country"), c["stage"], titles.get(c.get("job_id")), c.get("applied_for"),
            c.get("fit"), p.get("level"), p.get("experience_years"), p.get("internship_months"), p.get("current_title"), p.get("current_company"),
            ("Yes" if p.get("working_now") else "No") if p.get("work") else None, join(p.get("past_companies")), p.get("average_stay_months"), p.get("current_ctc"),
            p.get("current_ctc_lpa"), p.get("expected_ctc"), p.get("expected_ctc_lpa"), p.get("notice_period"), p.get("available_from"), p.get("relocation"), p.get("work_mode"),
            p.get("highest_degree"), join(p.get("skills")), join([x["language"] for x in p.get("languages") or []]), "; ".join(p.get("awards") or []),
            "; ".join(p.get("publications") or []), "; ".join(p.get("leadership") or []), p.get("summary"), join(c.get("links")), c["first_applied_at"], c["last_applied_at"],
            c["files"][0]["filename"] if c.get("files") else None])
        for w in p.get("work") or []:
            sheets["Work history"].append(who + [w["company"], w["title"], w["type"], w["city"], w["start"], "Present" if w["current"] else w["end"], w.get("months"),
                                                 "; ".join(w.get("duties") or []), "; ".join(w.get("achievements") or []), join(w.get("tools"))])
        for e in p.get("education") or []:
            sheets["Education"].append(who + [e[k] for k in ("level", "degree", "subject", "institution", "start", "end", "marks", "marks_percent")])
        for x in p.get("projects") or []:
            sheets["Projects"].append(who + [x["name"], x["about"], join(x["tools"]), x["link"], x["date"]])
        for x in p.get("certifications") or []:
            sheets["Certifications"].append(who + [x["name"], x["issuer"], x["date"]])
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in sheets.items():
        ws = wb.create_sheet(title)
        for row in rows:
            ws.append([re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", v) if isinstance(v, str) else v for v in row])
            for cell in ws[ws.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"                   # a value starting with = stays text, never a formula
        for cell in ws[1]:
            cell.font = Font(bold=True)
            ws.column_dimensions[cell.column_letter].width = 22
        ws.freeze_panes = "B2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@router.post("/candidates")
def add(file: UploadFile = File(None), name: str = Form(""), email: str = Form(""), phone: str = Form(""), job_id: str = Form(""), user: str = Depends(admin)):
    d = S.db()
    data = file.file.read(MAX_UPLOAD + 1) if file else b""
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "The file is larger than 20 MB")
    if file and not (file.filename or "").lower().endswith(R.DOC_EXT + R.IMAGE_EXT):
        raise HTTPException(400, "Use a PDF, Word, RTF, ODT, text or image file")
    txt = R.read_file(file.filename, data)[0] if data else ""
    who = R.identity("", "", txt, file.filename if file else "")
    who["emails"] = list(dict.fromkeys(R.emails(email) + [e for e in who["emails"] if e]))
    who["phones"] = list(dict.fromkeys(R.phones(phone) + who["phones"]))
    who["name"] = R.clean_name(name) or who["name"]
    who["links"] = R.links(txt)
    if email.strip() and not R.emails(email):
        raise HTTPException(400, "That email address is not valid")
    if phone.strip() and not R.phones(phone):
        raise HTTPException(400, "That phone number is not valid. Write numbers from outside India with a +.")
    if not who["name"] and not who["emails"]:
        raise HTTPException(400, "Give a name or an email, or a resume that has them")
    jobs = list(d["jobs"].find({}))
    if job_id and job_id not in {j["_id"] for j in jobs}:
        raise HTTPException(400, "Unknown job")
    saved = [S.save_file(data, file.filename, file.content_type or "application/octet-stream", by=user)] if data else []
    cid = S.record_application(d, who, {"_id": f"manual-{ObjectId()}", "subject": "Added by hand", "applied_for": None, "from_name": who["name"], "body": "",
                                        "received_at": datetime.utcnow(), "source": "manual", "by": user}, saved, txt, job_id or None)
    return {"id": str(cid)}


@router.get("/candidates/{cid}")
def one(cid: str):
    d, c = S.db(), candidate(cid)
    c.pop("ai_input", None)
    c["applied"] = list(d["applications"].find({"candidate_id": c["_id"]}).sort("received_at", -1))
    emp = d["employees"].find_one({"candidate_id": c["_id"]}, {"_id": 1})
    c["employee_id"] = emp["_id"] if emp else None
    return out(c)


@router.patch("/candidates/{cid}")
def edit(cid: str, body: Dict[str, Any] = Body(...), user: str = Depends(admin)):
    d, c, now = S.db(), candidate(cid), datetime.utcnow()
    upd: Dict[str, Any] = {"updated_at": now}
    log: List[Dict[str, Any]] = []
    edited = set(c.get("edited") or [])
    if "stage" in body and body["stage"] != c["stage"]:
        if body["stage"] not in S.STAGES:
            raise HTTPException(400, "Unknown stage")
        upd.update(stage=body["stage"], stage_at=now)
        log.append(S.event(f"Moved from {c['stage']} to {body['stage']}", user))
    if "job_id" in body:
        j = d["jobs"].find_one({"_id": body["job_id"]}) if body["job_id"] else None
        if body["job_id"] and not j:
            raise HTTPException(400, "Unknown job")
        upd["job_id"] = body["job_id"] or None
        edited.add("job_id")
        log.append(S.event(f"Role set to {j['title'] if j else 'none'}", user))
    if "rating" in body:
        if body["rating"] not in (None, 1, 2, 3, 4, 5):
            raise HTTPException(400, "Rating is 1 to 5")
        upd["rating"] = body["rating"]
    if "interview" in body:
        iv = body["interview"]
        if iv is not None:
            try:
                at = datetime.strptime(str(iv.get("at"))[:16], "%Y-%m-%dT%H:%M")
            except (ValueError, AttributeError):
                raise HTTPException(400, "Choose the interview date and time")
            iv = {"at": (at - timedelta(hours=5, minutes=30)).isoformat()[:16], "mode": text(iv.get("mode"), 40), "where": text(iv.get("where")), "with": text(iv.get("with"), 120)}
            log.append(S.event(f"Interview on {at:%d %b %Y, %I:%M %p} IST", user))
        upd["interview"] = iv
    if "name" in body:
        upd["name"] = text(body["name"], 80) or c.get("name")
        edited.add("name")
    for k, read in (("emails", R.emails), ("phones", R.phones)):
        if k in body:
            upd[k] = read(text(body[k], 500) or "")
    for k in PROFILE_TEXT:
        if k in body:
            upd[f"profile.{k}"] = text(body[k], 1000)
            edited.add(k)
    if "experience_years" in body:
        v = body["experience_years"]
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 60):
            raise HTTPException(400, "Experience is 0 to 60 years")
        upd["profile.experience_years"] = v
        edited.add("experience_years")
    if "skills" in body:
        if not isinstance(body["skills"], list):
            raise HTTPException(400, "Skills must be a list")
        upd["profile.skills"] = [s for s in (text(x, 60) for x in body["skills"][:30]) if s]
        edited.add("skills")
    for k, clean in (("work", cv.clean_work), ("education", cv.clean_education)):
        if k in body:
            if not isinstance(body[k], list):
                raise HTTPException(400, f"{k} must be a list")
            upd[f"profile.{k}"] = clean(body[k])
            edited.add(k)
    if any(k.startswith("profile.") for k in upd):         # experience, gaps, CTC in lakh follow from what was changed
        prof = {**(c.get("profile") or {}), **{k[8:]: v for k, v in upd.items() if k.startswith("profile.")}}
        prof.update(cv.derive(prof, c["last_applied_at"], edited))
        upd = {**{k: v for k, v in upd.items() if not k.startswith("profile.")}, "profile": prof}
    if body.get("check_cleared"):
        upd.update(check=None, check_cleared=True)
    upd["edited"] = sorted(edited)
    d["candidates"].update_one({"_id": c["_id"]}, {"$set": upd, **({"$push": {"history": {"$each": log}}} if log else {})})
    return one(cid)


@router.delete("/candidates/{cid}")
def remove(cid: str, user: str = Depends(admin)):
    c = candidate(cid)
    if S.db()["employees"].find_one({"candidate_id": c["_id"]}):
        raise HTTPException(400, "This person is an employee, so the record is kept")
    S.erase(S.db(), c)
    log_action(actor=user, action="hr_delete_candidate", entity_type="candidate", entity_id=cid)
    return {"deleted": True}


@router.post("/candidates/{cid}/notes")
def note(cid: str, body: Dict[str, Any] = Body(...), user: str = Depends(admin)):
    c, t = candidate(cid), text(body.get("text"), 4000)
    if not t:
        raise HTTPException(400, "Write a note first")
    S.db()["candidates"].update_one({"_id": c["_id"]}, {"$push": {"notes": S.event(t, user)}, "$set": {"updated_at": datetime.utcnow()}})
    return one(cid)


@router.post("/candidates/{cid}/email")
def email_person(cid: str, body: Dict[str, Any] = Body(...), user: str = Depends(admin)):
    d, c = S.db(), candidate(cid)
    subject, msg = text(body.get("subject"), 200), text(body.get("text"), 8000)
    if not subject or not msg:
        raise HTTPException(400, "Write a subject and a message")
    if not c["emails"]:
        raise HTTPException(400, "No email address for this candidate")
    try:
        intake.send(c["emails"][0], re.sub(r"[\r\n]+", " ", subject), msg)
    except Exception as e:
        raise HTTPException(502, f"The mail was not sent: {str(e)[:200]}")
    d["candidates"].update_one({"_id": c["_id"]}, {"$push": {"history": S.event(f"Email sent: {subject}\n{msg}", user)}})
    return one(cid)


@router.post("/candidates/{cid}/hire")
def hire(cid: str, body: Dict[str, Any] = Body(...), user: str = Depends(admin)):
    d, c, now = S.db(), candidate(cid), datetime.utcnow()
    have = d["employees"].find_one({"candidate_id": c["_id"]})
    if have:
        return {"id": str(have["_id"])}
    job = d["jobs"].find_one({"_id": c.get("job_id")}) or {}
    eid = d["employees"].insert_one({
        "candidate_id": c["_id"], "name": c["name"] or c["emails"][0], "email": (c["emails"] or [None])[0], "phone": (c["phones"] or [None])[0],
        "title": text(body.get("title"), 120) or job.get("title"), "department": text(body.get("department"), 80), "location": job.get("location"),
        "type": job.get("type"), "joined_on": day(body.get("joined_on")), "left_on": None, "notes": None,
        "files": [], "created_at": now, "created_by": user}).inserted_id
    d["candidates"].update_one({"_id": c["_id"]}, {"$set": {"stage": "hired", "stage_at": now}, "$push": {"history": S.event("Hired", user)}})
    return {"id": str(eid)}


@router.get("/files/{fid}")
def download(fid: str):
    import gridfs
    try:
        f = S.fs().get(oid(fid))
    except gridfs.errors.NoFile:
        raise HTTPException(404, "File not found")
    pdf = (f.filename or "").lower().endswith(".pdf")
    return Response(f.read(), media_type="application/pdf" if pdf else "application/octet-stream", headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": f"{'inline' if pdf else 'attachment'}; filename*=UTF-8''{quote(f.filename or 'file')}"})


# ------------------------------------------------------------------ mail a rule could not decide
@router.get("/review")
def review():
    return {"rows": out(list(S.db()["messages"].find({"status": "review"}).sort("received_at", -1).limit(200)))}


@router.post("/review/{mail_id}")
def decide(mail_id: str, body: Dict[str, Any] = Body(...), user: str = Depends(admin)):
    d = S.db()
    if not d["messages"].find_one({"_id": mail_id, "status": "review"}):
        raise HTTPException(404, "Already decided")
    if body.get("applicant"):
        try:
            mail = intake.fetch(mail_id)
        except Exception:
            raise HTTPException(502, "Gmail did not return that email. It may have been deleted.")
        intake.store(mail, d, decision="applicant")
    else:
        d["messages"].update_one({"_id": mail_id}, {"$set": {"status": "no", "reason": f"not an applicant ({user})", "subject": None, "from": None, "snippet": None}})
    return {"ok": True}


# ------------------------------------------------------------------ jobs
def job_fields(body: Dict[str, Any]) -> Dict[str, Any]:
    o: Dict[str, Any] = {k: text(body[k], 4000 if k == "about" else 120) for k in ("title", "type", "location", "about") if k in body}
    if "title" in o and not o["title"]:
        raise HTTPException(400, "Give the job a title")
    if "status" in body:
        if body["status"] not in ("open", "closed"):
            raise HTTPException(400, "Status is open or closed")
        o["status"] = body["status"]
    if "keywords" in body:
        o["keywords"] = [k for k in (text(x, 60) for x in (body["keywords"] or [])[:20]) if k and len(k) >= 3]
    return o


@router.get("/jobs")
def jobs():
    d = S.db()
    S.setup(d)
    n: Dict[Any, Dict[str, int]] = {}
    for r in d["candidates"].aggregate([{"$group": {"_id": {"j": "$job_id", "s": "$stage"}, "n": {"$sum": 1}}}]):
        n.setdefault(r["_id"].get("j"), {})[r["_id"].get("s")] = r["n"]
    return {"rows": [{**out(j), "stages": n.get(j["_id"], {})} for j in d["jobs"].find({}).sort([("status", -1), ("order", 1)])]}


@router.post("/jobs")
def add_job(body: Dict[str, Any] = Body(...)):
    d, f = S.db(), job_fields({"title": None, **body})
    base = re.sub(r"[^a-z0-9]+", "-", f["title"].lower()).strip("-")[:40] or "job"
    code, i = base, 2
    while d["jobs"].find_one({"_id": code}):
        code, i = f"{base}-{i}", i + 1
    f.setdefault("keywords", [])
    f["keywords"] = f["keywords"] or [f["title"]]
    d["jobs"].insert_one({"_id": code, "type": "Full-time", "location": None, "about": None, "priority": 0, "status": "open",
                          "order": d["jobs"].count_documents({}), "created_at": datetime.utcnow(), **f})
    return {"id": code}


@router.patch("/jobs/{code}")
def edit_job(code: str, body: Dict[str, Any] = Body(...)):
    f = job_fields(body)
    if f and not S.db()["jobs"].update_one({"_id": code}, {"$set": f}).matched_count:
        raise HTTPException(404, "Job not found")
    return {"ok": True}


# ------------------------------------------------------------------ employees
def employee_fields(body: Dict[str, Any]) -> Dict[str, Any]:
    f = {k: (day(body[k]) if k.endswith("_on") else text(body[k], 2000 if k == "notes" else 160)) for k in EMPLOYEE_TEXT if k in body}
    if "name" in f and not f["name"]:
        raise HTTPException(400, "Give a name")
    return f


@router.get("/employees")
def employees():
    return {"rows": out(list(S.db()["employees"].find({}).sort([("left_on", 1), ("name", 1)])))}


@router.post("/employees")
def add_employee(body: Dict[str, Any] = Body(...), user: str = Depends(admin)):
    f = employee_fields({"name": None, **body})
    return {"id": str(S.db()["employees"].insert_one({**dict.fromkeys(EMPLOYEE_TEXT), **f, "files": [], "created_at": datetime.utcnow(), "created_by": user}).inserted_id)}


@router.patch("/employees/{eid}")
def edit_employee(eid: str, body: Dict[str, Any] = Body(...)):
    f = employee_fields(body)
    if f and not S.db()["employees"].update_one({"_id": oid(eid)}, {"$set": f}).matched_count:
        raise HTTPException(404, "Employee not found")
    return {"ok": True}


@router.post("/employees/{eid}/files")
def employee_file(eid: str, file: UploadFile = File(...), user: str = Depends(admin)):
    d = S.db()
    if not d["employees"].find_one({"_id": oid(eid)}):
        raise HTTPException(404, "Employee not found")
    data = file.file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "The file is larger than 20 MB")
    f = S.save_file(data, file.filename or "file", file.content_type or "application/octet-stream", by=user)
    d["employees"].update_one({"_id": oid(eid)}, {"$push": {"files": f}})
    return out(f)


# ------------------------------------------------------------------ settings
@router.get("/settings")
def settings():
    c = S.db()["settings"].find_one({"_id": "ack"}) or {}
    return {"ack_on": bool(c.get("on")), "ack_text": c.get("text") or intake.ACK_TEXT}


@router.put("/settings")
def save_settings(body: Dict[str, Any] = Body(...), user: str = Depends(admin)):
    d = S.db()
    was = d["settings"].find_one({"_id": "ack"}) or {}
    on = bool(body.get("ack_on"))
    upd: Dict[str, Any] = {"on": on, "text": text(body.get("ack_text"), 4000), "by": user}
    if on and not was.get("on"):
        upd["since"] = datetime.utcnow()             # only mail that arrives after this is answered
    d["settings"].update_one({"_id": "ack"}, {"$set": upd}, upsert=True)
    log_action(actor=user, action="hr_ack_setting", entity_type="hr_settings", entity_id="ack", changes={"on": on})
    return settings()
