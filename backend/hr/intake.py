"""The info@ mailbox -> candidates. Every 10 minutes for new mail; run(full=True) once for all past mail.

Trash and Spam are read too: some applications land there, and Gmail empties both after 30 days.
Nothing in the mailbox is changed."""
import base64
import html
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from email.utils import parseaddr
from typing import Any, Dict, List, Optional

from hr import resume as R
from hr import store as S

logger = logging.getLogger(__name__)

MAX_FILE = 20 * 1024 * 1024
PAST_AFTER = timedelta(days=180)
LOCK_FOR = timedelta(minutes=30)
QUERIES = (
    "has:attachment (filename:pdf OR filename:doc OR filename:docx OR filename:rtf OR filename:odt) -from:me",
    "has:attachment (filename:resume OR filename:cv OR filename:biodata)",
    "-from:me has:attachment (filename:jpg OR filename:jpeg OR filename:png) (resume OR cv OR \"job application\" OR internship OR vacancy)",
    "-from:me (subject:resume OR subject:cv OR subject:application OR subject:vacancy OR subject:internship OR subject:intern OR subject:hiring "
    "OR subject:applying OR subject:fresher OR subject:career OR subject:biodata OR subject:job OR subject:developer OR subject:analyst "
    "OR \"my resume\" OR \"updated resume\" OR \"my cv\" OR \"apply for\" OR \"applying for\")",
)
_local = threading.local()


def _messages():
    """One Gmail client per thread (httplib2 is not thread-safe)."""
    if not hasattr(_local, "gm"):
        from app.services.gmail_workspace_service import GmailWorkspaceService
        _local.gm = GmailWorkspaceService(db_name="torpedo_gmail")._get_service(S.MAILBOX).users().messages()
    return _local.gm


def _ids(query: str) -> List[str]:
    out, token = [], None
    while True:
        r = _messages().list(userId="me", q=query, maxResults=500, pageToken=token, includeSpamTrash=True).execute(num_retries=3)
        out += [m["id"] for m in r.get("messages") or []]
        token = r.get("nextPageToken")
        if not token:
            return out


def _walk(part: Dict[str, Any]):
    yield part
    for p in part.get("parts") or []:
        yield from _walk(p)


def _decode(s: Optional[str]) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)) if s else b""


def _body(payload: Dict[str, Any]) -> str:
    plain = rich = ""
    for p in _walk(payload):
        if p.get("filename"):
            continue
        data = (p.get("body") or {}).get("data")
        if data and p.get("mimeType") == "text/plain":
            plain += _decode(data).decode("utf-8", "ignore")
        elif data and p.get("mimeType") == "text/html":
            rich += _decode(data).decode("utf-8", "ignore")
    if not plain.strip() and rich:
        rich = re.sub(r"(?is)<(style|script|head).*?</\1>", "", rich)
        rich = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h\d)>", "\n", rich)
        plain = html.unescape(re.sub(r"<[^>]+>", "", rich))
    return re.sub(r"\n{3,}", "\n\n", plain.replace("\r", "")).strip()[:20000]


def fetch(gid: str) -> Dict[str, Any]:
    m = _messages().get(userId="me", id=gid, format="full").execute(num_retries=3)
    head = {h["name"].lower(): h["value"] for h in m["payload"].get("headers") or []}
    name, addr = parseaddr(head.get("from", ""))
    out = {"id": gid, "thread": m.get("threadId"), "labels": m.get("labelIds") or [], "from_name": name, "from": addr.lower(),
           "subject": head.get("subject", "")[:300], "message_id": head.get("message-id"),
           "received_at": datetime.utcfromtimestamp(int(m["internalDate"]) / 1000), "body": _body(m["payload"]), "files": []}
    if R.machine_sender(out["from"]):
        return out                                   # bank statements, invoices: never opened
    for p in _walk(m["payload"]):
        fn = (p.get("filename") or "").strip()
        low, b = fn.lower(), p.get("body") or {}
        is_doc = low.endswith(R.DOC_EXT) or p.get("mimeType") == "application/pdf"
        is_img = low.endswith(R.IMAGE_EXT) and not re.match(r"(image\d+|outlook-|logo)", low) and (b.get("size") or 0) > 60000
        if not fn or not (is_doc or is_img) or (b.get("size") or 0) > MAX_FILE:
            continue
        raw = b.get("data")
        if not raw and b.get("attachmentId"):
            raw = _messages().attachments().get(userId="me", messageId=gid, id=b["attachmentId"]).execute(num_retries=3).get("data")
        data = _decode(raw)
        text, scanned = R.read_file(fn, data, ocr=R.worth_ocr(out["from"], out["subject"], fn))
        out["files"].append({"filename": fn, "mime": p.get("mimeType") or "application/octet-stream", "data": data, "text": text, "scanned": scanned})
    return out


def _applied_for(subject: str) -> str:
    s = re.sub(r"^\s*((re|fwd?|aw)\s*:\s*)+", "", subject or "", flags=re.I)
    return re.sub(r"\s+", " ", s).strip()[:160]


def store(mail: Dict[str, Any], d=None, files=None, decision: Optional[str] = None) -> str:
    """File one fetched email. decision ("applicant") is a person's answer from the review list."""
    d = d if d is not None else S.db()
    now = datetime.utcnow()
    kind, why = R.classify(mail["from"], mail["subject"], mail["body"], mail["files"])
    known = S.find_person(d, [mail["from"]], [], "") if mail["from"] and R.domain(mail["from"]) not in R.OWN_DOMAINS else None
    has_resume = any(R.is_resume(f["filename"], f["text"]) for f in mail["files"])
    if decision:
        kind, why = decision, "checked by a person"
    elif known and why not in ("bounce or auto-reply", "automatic sender") and not has_resume and re.match(r"\s*re\s*:", mail["subject"], re.I):
        kind, why = "reply", "reply from a candidate"
    if kind == "reply":
        own = re.split(r"\n\s*(?:On .{5,200}wrote:|-{2,} ?Original Message|From: )|\n>", mail["body"], maxsplit=1, flags=re.S)[0].strip()   # without the quoted mail
        if not d["messages"].find_one({"_id": mail["id"]}):
            d["candidates"].update_one({"_id": known["_id"]}, {
                "$push": {"history": S.event(f"Replied: {own[:400]}", known.get("name") or "Candidate"), "replies": {"at": mail["received_at"], "text": own[:3000]}},
                # read again with the reply, which may give CTC or notice period
                "$set": {"updated_at": now, **({"profile_status": "pending", "ai_input": None} if re.search(r"\d|immediate|ctc|notice|salary", own, re.I) else {})}})
    elif kind == "applicant":
        past = mail["received_at"] < now - PAST_AFTER
        jobs = [] if past else list(d["jobs"].find({}))        # today's roles did not exist then
        order = sorted(mail["files"], key=lambda f: not R.is_resume(f["filename"], f["text"]))
        main = order[0] if order else {"text": "", "filename": ""}
        person = R.identity(mail["from_name"], mail["from"], main["text"], main["filename"])
        person["links"] = R.links(main["text"] + "\n" + mail["body"])
        if not d["applications"].find_one({"_id": mail["id"]}):
            saved = [S.save_file(f["data"], f["filename"], f["mime"], files, gmail_id=mail["id"], scanned=f["scanned"]) for f in order]
            S.record_application(d, person, {
                "_id": mail["id"], "thread_id": mail["thread"], "message_id": mail["message_id"], "subject": mail["subject"],
                "applied_for": _applied_for(mail["subject"]), "from": mail["from"], "from_name": mail["from_name"], "body": mail["body"],
                "received_at": mail["received_at"], "source": "email",
                "folder": "trash" if "TRASH" in mail["labels"] else "spam" if "SPAM" in mail["labels"] else "inbox"},
                saved, main["text"], R.match_job(jobs, mail["subject"], main["filename"], mail["body"][:600]),
                past=past)
            if not decision:
                _acknowledge(d, mail, person)
    d["messages"].update_one({"_id": mail["id"]}, {"$set": {
        "status": kind, "reason": why, "subject": mail["subject"] if kind != "no" else None, "from": mail["from"] if kind != "no" else None,
        "received_at": mail["received_at"], "snippet": mail["body"][:300] if kind == "review" else None,
        "filenames": [f["filename"] for f in mail["files"]] if kind == "review" else [], "at": now}}, upsert=True)
    return kind


def _acknowledge(d, mail: Dict[str, Any], person: Dict[str, Any]) -> None:
    """"We received your application": only when switched on, and only for mail that came after that."""
    cfg = d["settings"].find_one({"_id": "ack"}) or {}
    if (not cfg.get("on") or not cfg.get("since") or mail["received_at"] < cfg["since"] or not person["sender_is_candidate"]
            or {"SPAM", "TRASH"} & set(mail["labels"])):
        return
    if d["candidates"].count_documents({"emails": mail["from"], "ack_at": {"$gte": datetime.utcnow() - timedelta(days=30)}}):
        return
    d["candidates"].update_many({"emails": mail["from"]}, {"$set": {"ack_at": datetime.utcnow()}})   # first, so a crash never sends twice
    try:
        send(mail["from"], "Re: " + _applied_for(mail["subject"]), cfg.get("text") or ACK_TEXT, mail["message_id"], mail["thread"])
    except Exception as e:
        logger.error("[HR] acknowledgement not sent: %s", e)


ACK_TEXT = ("Hello,\n\nThank you for applying to Cogentix Research. We have received your application and will contact you if your "
            "profile matches an open role.\n\nTo help us, please reply with your current CTC, expected CTC, notice period and current city. If you are a student, "
            "please send your available dates instead.\n\nRegards,\nHR Team\nCogentix Research")


def send(to: str, subject: str, text: str, reply_to: Optional[str] = None, thread: Optional[str] = None) -> None:
    from app.services.gmail_workspace_service import GmailWorkspaceService
    rich = "".join(f"<p>{html.escape(p)}</p>".replace("\n", "<br>") for p in text.strip().split("\n\n"))
    r = GmailWorkspaceService(db_name="torpedo_gmail").send_email(
        from_email=S.MAILBOX, to=[to], subject=subject, body_html=rich, body_plain=text, reply_to_message_id=reply_to, thread_id=thread)
    if not r.get("success"):
        raise RuntimeError(r.get("error") or "Gmail refused the mail")


def _lock(d, now: datetime) -> bool:
    from pymongo.errors import DuplicateKeyError
    try:
        d["state"].update_one({"_id": "intake", "$or": [{"until": None}, {"until": {"$lt": now}}]}, {"$set": {"until": now + LOCK_FOR}}, upsert=True)
        return True
    except DuplicateKeyError:
        return False


def run(full: bool = False) -> Dict[str, int]:
    d, now = S.db(), datetime.utcnow()
    S.setup(d)
    if not _lock(d, now):
        return {"busy": 1}
    counts: Dict[str, int] = {}
    error = None
    try:
        ids: List[str] = []
        for q in QUERIES:
            ids += _ids(q if full else f"newer_than:7d {q}")
        # replies from people in progress, whatever their subject says
        active = [e for c in d["candidates"].find({"stage": {"$in": ["shortlisted", "interview", "offer"]}}, {"emails": 1}) for e in c["emails"]]
        for k in range(0, len(active), 40):
            ids += _ids("newer_than:7d from:(" + " OR ".join(active[k:k + 40]) + ")")
        ids = list(dict.fromkeys(ids))
        seen = {m["_id"] for m in d["messages"].find({"_id": {"$in": ids}}, {"_id": 1})}
        todo = sorted((i for i in ids if i not in seen), key=lambda i: int(i, 16))   # Gmail ids grow with time: oldest first

        def safe(i):
            try:
                return fetch(i)
            except Exception as e:
                logger.warning("[HR] mail %s not read: %s", i, e)
                return None
        with ThreadPoolExecutor(4) as pool:
            for k in range(0, len(todo), 30):                 # 30 at a time keeps the attachments in memory small
                for mail in pool.map(safe, todo[k:k + 30]):
                    try:
                        key = store(mail, d) if mail else "failed"
                    except Exception:
                        logger.exception("[HR] mail %s not stored", mail["id"])
                        key = "failed"
                    counts[key] = counts.get(key, 0) + 1
        return counts
    except Exception as e:
        error = str(e)[:300]
        raise
    finally:
        d["state"].update_one({"_id": "intake"}, {"$set": {"until": None, "last_run": datetime.utcnow(), "counts": counts, "error": error,
                                                           **({} if error else {"last_ok": datetime.utcnow()})}})
