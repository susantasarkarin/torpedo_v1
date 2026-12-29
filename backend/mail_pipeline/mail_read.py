"""One AI read per email (owner, 2026-12-25).

Before this, the same email could be sent to the model by up to seven jobs:
the email classifier (category + a deeper "tier 2" pass), the mail
categoriser, the mail pipeline (sender type, reply type, summary) and the
lead-enrichment helpers (summary, segment, contacts). Each job sent the
whole email again.

Now every job asks `read()`. The first ask makes one model call that answers
all of them at once, plus the writing style of the sender (and of the
receiver, when their earlier mail is quoted in the thread). The answer is
stored in ai_governance.mail_reads, keyed by the email's content, and every
later ask -- by any job -- is served from there with no model call.

The writing styles are also kept per address in ai_governance.writing_styles
(latest style, a short history, how many mails it rests on), so drafts can
later match how each person writes.

Rules still come first in every job: `read()` is only reached for mail the
rules could not place.
"""
import hashlib
import logging
import re
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

READ_VERSION = 1
KEY_CHARS = 1500           # the key rests on this much of the cleaned body
INPUT_CHARS = 3000         # the model sees at most this much (= the categoriser's body projection)
MAX_TOKENS = 900
QUEUE_PER_DAY = 300        # Claude Code requests a day (MAIL_READ_QUEUE_PER_DAY); more would eat the plan's limits

KINDS = ["client", "vendor", "internal", "promotional", "invoice", "banking", "automated", "spam", "others"]
BUSINESS = ["rfq", "active_deal", "proposal", "new_inquiry", "client", "vendor",
            "invoice", "promotional", "automated", "spam", "others"]
SENDER = ["client", "vendor", "internal", "other"]
SEGMENTS = ["CLIENT", "VENDOR", "RECRUITER", "INTERNAL", "SPAM"]
REPLY = ["positive", "negative", "bounce", "neutral", "out_of_office", "rfq",
         "confirmation", "redirect_request", "other"]
INTENTS = ["new_inquiry", "rfq_request", "follow_up", "meeting_request", "complaint", "feedback",
           "negotiation", "order", "invoice", "other"]

_STR = {"type": "string"}
_STRS = {"type": "array", "items": {"type": "string"}}
_STYLE = {
    "type": "object",
    "required": ["formality", "tone", "length", "language"],
    "properties": {
        "formality": {"type": "string", "enum": ["formal", "neutral", "casual"]},
        "tone": _STR,                       # e.g. "direct, friendly"
        "length": {"type": "string", "enum": ["short", "medium", "long"]},
        "language": _STR,                   # e.g. "English (Indian)"
        "greeting": {"type": ["string", "null"]},
        "sign_off": {"type": ["string", "null"]},
        "habits": _STRS,                    # e.g. "bullet lists", "no greeting", "asks one question"
    },
}
READ_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": ["kind", "business_category", "sender_type", "segment", "confidence", "reason",
                 "summary", "sentiment", "urgency", "is_rfq", "contacts", "reply", "style"],
    "properties": {
        "kind": {"type": "string", "enum": KINDS},
        "business_category": {"type": "string", "enum": BUSINESS},
        "sender_type": {"type": "string", "enum": SENDER},
        "segment": {"type": "string", "enum": SEGMENTS},
        "confidence": {"type": "number"},
        "reason": _STR,
        "intent": {"type": ["string", "null"], "enum": INTENTS + [None]},
        "sub_category": {"type": ["string", "null"]},
        "summary": _STR,
        "key_points": _STRS,
        "asks": _STRS,
        "action_items": _STRS,
        "deadline": {"type": ["string", "null"]},
        "mentioned_amounts": _STRS,
        "mentioned_dates": _STRS,
        "sentiment": {"type": "string", "enum": ["positive", "neutral", "negative"]},
        "urgency": {"type": "string", "enum": ["high", "medium", "low"]},
        "contains_offer": {"type": ["boolean", "null"]},
        "next_steps": {"type": ["string", "null"]},
        "is_rfq": {"type": "boolean"},
        "contacts": {"type": "array", "items": {
            "type": "object", "required": ["name", "email"],
            "properties": {"name": {"type": ["string", "null"]}, "email": {"type": ["string", "null"]},
                           "phone": {"type": ["string", "null"]}, "company": {"type": ["string", "null"]},
                           "title": {"type": ["string", "null"]}}}},
        "reply": {"type": "object", "required": ["category"], "properties": {
            "category": {"type": "string", "enum": REPLY},
            "neutral_subtype": {"type": ["string", "null"], "enum": ["transferred", "reconnect_later", "other", None]},
            "company_wide_decline": {"type": ["boolean", "null"]},
            "wants": _STRS}},
        "style": {"type": "object", "required": ["sender"], "properties": {
            "sender": _STYLE,
            "receiver": {**_STYLE, "type": ["object", "null"]}}},
    },
}

READ_SYSTEM = (
    "You read one email for a market-research data-collection company (Survey Fieldwork, Cogentix "
    "Research, BIMwave). Answer every field from the email only; never invent names, numbers or dates. "
    "JSON only.\n"
    "kind: client (buys research/sample from us, or a prospect), vendor (sells sample/services to us), "
    "internal, promotional (newsletters, marketing), invoice (bills, payments), banking, automated "
    "(system notices, auto-replies), spam, others.\n"
    "business_category: rfq (asks us to quote a project), active_deal (sign-off, PO, contract, scheduling, "
    "delivery), proposal (a quote already exchanged), new_inquiry (someone new asking about our services), "
    "client, vendor, invoice, promotional, automated, spam, others.\n"
    "sender_type: client, vendor, internal or other. segment: CLIENT, VENDOR, RECRUITER, INTERNAL or SPAM.\n"
    "confidence: 0-1 for kind. reason: one short sentence.\n"
    "summary: at most two short sentences, who wants what. asks: up to 3 things the sender asks us to do. "
    "deadline: only if stated.\n"
    "reply: treat the newest message as a reply to us: positive (interested, asks for something), negative "
    "(declines, remove me), neutral (transferred / reconnect later / other), out_of_office, rfq (asks for a "
    "quote with specs), confirmation (awards the work, go-ahead, PO), redirect_request (asks for our redirect "
    "links), other. wants: credentials, panel_book, meeting, pricing, capabilities or other.\n"
    "contacts: people named with an email or phone (signature, body, cc).\n"
    "style.sender: how the newest message is written (formality, tone, length, language, greeting, sign-off, "
    "habits). style.receiver: the same for the person it is addressed to, only if their own earlier message "
    "is quoted below it; else null."
)

_WS = re.compile(r"\s+")

# Our own system senders (Panel notices, no-reply mailers): filed by rule, never sent to a model.
# 2026-12-29: panel@surveyfieldwork.com alone was 95% of all mail reads (3,308 mails in 3 days).
OWN_DOMAINS = {"surveyfieldwork.com", "cogentixresearch.com", "bimwavesolutions.com"}
SYSTEM_LOCALS = {"panel", "noreply", "no-reply", "donotreply", "do-not-reply", "notifications",
                 "notification", "newsletter", "mailer", "mailer-daemon", "alerts", "system"}


# Machine senders anywhere (bounces, no-reply mailers, digests): no person to read, no style to learn.
_MACHINE_LOCAL = re.compile(r"(mailer-daemon|postmaster|no-?reply|do-?not-?reply|donotreply|"
                            r"notifications?|digest|newsletters?|bounces?)", re.I)


def system_sender(from_email: str) -> bool:
    local, _, dom = (from_email or "").lower().strip().strip("<>").rpartition("@")
    if not dom:
        return False
    if dom in OWN_DOMAINS and local.split("+")[0] in SYSTEM_LOCALS:
        return True
    return bool(_MACHINE_LOCAL.search(local))


def rule_read(subject: str, from_email: str = "") -> Dict[str, Any]:
    """The read for system / machine mail, without a model."""
    local, _, dom = (from_email or "").lower().rpartition("@")
    bounce = bool(re.search(r"mailer-daemon|postmaster|bounce", local))
    news = bool(re.search(r"newsletter|digest", local))
    own = dom in OWN_DOMAINS
    return {"kind": "promotional" if news else "automated",
            "business_category": "promotional" if news else "automated",
            "sender_type": "internal" if own else "other",
            "segment": "INTERNAL" if own else "SPAM", "confidence": 1.0,
            "reason": ("bounce" if bounce else "newsletter / digest" if news else "system sender") + " (rule)",
            "intent": None, "sub_category": None, "summary": (subject or "Automated notice from our own system")[:200],
            "key_points": [], "asks": [], "action_items": [], "deadline": None, "mentioned_amounts": [],
            "mentioned_dates": [], "sentiment": "neutral", "urgency": "low", "contains_offer": False,
            "next_steps": None, "is_rfq": False, "contacts": [],
            "reply": {"category": "bounce" if bounce else "other"},
            "style": {"sender": None, "receiver": None}}


def _clean(body: str) -> str:
    try:
        from sales.reply_triage import strip_quoted
        newest = strip_quoted(body or "")
    except Exception:
        newest = body or ""
    return _WS.sub(" ", newest).strip()


def read_key(subject: str, body: str) -> str:
    blob = f"v{READ_VERSION}|{(subject or '').strip().lower()}|{_clean(body)[:KEY_CHARS]}"
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def check(data: Any) -> List[str]:
    if not isinstance(data, dict):
        return ["answer is not a JSON object"]
    probs = []
    if data.get("kind") not in KINDS:
        probs.append("kind missing or invalid")
    if data.get("sender_type") not in SENDER:
        probs.append("sender_type missing or invalid")
    if not isinstance(data.get("reply"), dict) or data["reply"].get("category") not in REPLY:
        probs.append("reply.category missing or invalid")
    if not (data.get("summary") or "").strip():
        probs.append("empty summary")
    return probs


def _db(db):
    if db is not None:
        return db
    from platform_core import ladder
    return ladder._gov_db()


def cached(subject: str, body: str, db=None) -> Optional[Dict[str, Any]]:
    try:
        doc = _db(db)["mail_reads"].find_one({"_id": read_key(subject, body)}, {"data": 1})
        return (doc or {}).get("data")
    except Exception as e:
        logger.warning("mail_reads lookup failed: %s", e)
        return None


def queue_room(db=None) -> bool:
    """True while today's Claude Code mail reads are under the daily limit."""
    import os
    try:
        limit = int(os.getenv("MAIL_READ_QUEUE_PER_DAY") or QUEUE_PER_DAY)
    except ValueError:
        limit = QUEUE_PER_DAY
    try:
        today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        return _db(db)["ai_queue"].count_documents({"task": "mail_read", "created_at": {"$gte": today}}) < limit
    except Exception:
        return False


def _user_text(subject: str, body: str, from_email: str, to_emails: List[str] = None) -> str:
    """The request text. The same email gives the same text whichever job asks (no TO list,
    sender lower-cased, a fixed body length), so Claude Code answers it once."""
    full = _WS.sub(" ", body or "").strip()
    return (f"FROM: {(from_email or '').lower().strip()}\nSUBJECT: {(subject or '')[:200]}\n\n"
            f"{full[:INPUT_CHARS]}")


def _legacy_user_texts(subject: str, body: str, from_email: str, to_emails: List[str]) -> List[str]:
    """Request texts used before 2026-12-29, so answers already given for them are reused."""
    full = _WS.sub(" ", body or "").strip()

    def old(frm, to):
        return f"FROM: {frm or ''}\nTO: {', '.join(to or [])}\nSUBJECT: {(subject or '')[:200]}\n\n{full[:4000]}"
    return list(dict.fromkeys([old(from_email, to_emails), old((from_email or "").lower(), to_emails), old("", [])]))


def _legacy_answer(subject, body, from_email, to_emails, db) -> Optional[Dict[str, Any]]:
    try:
        from platform_core import ladder
        gdb = _db(db)
        for text in _legacy_user_texts(subject, body, from_email, to_emails):
            data = ladder._queued_answer(gdb, "mail_read", READ_SYSTEM, text, READ_SCHEMA, check)
            if data is not None:
                return data
    except Exception as e:
        logger.warning("legacy mail read lookup failed: %s", e)
    return None


def read(*, subject: str, body: str, from_email: str = "", to_emails: Optional[List[str]] = None,
         ref: Optional[Dict[str, Any]] = None, enqueue: bool = True, db=None,
         model: Optional[Callable[..., Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
    """The combined read of this email, or None when no model has answered yet
    (queued for Claude Code when `enqueue`). `model` = an injected ladder.run."""
    hit = cached(subject, body, db)
    if hit is not None:
        return hit
    if not (subject or body):
        return None
    if system_sender(from_email):
        return rule_read(subject, from_email)
    enqueue = enqueue and queue_room(db)
    to_emails = [a for a in (to_emails or []) if a]
    user = _user_text(subject, body, from_email, to_emails)
    data = _legacy_answer(subject, body, from_email, to_emails, db)
    tier = "claude_code" if data is not None else None
    try:
        if data is not None:
            pass
        elif model is not None:
            r = model(task="mail_read", system=READ_SYSTEM, subject="", body=user, schema=READ_SCHEMA,
                      code_check=lambda d, _c: check(d), ref=ref, enqueue_on_fail=enqueue)
            if r.get("status") == "ok" and isinstance(r.get("data"), dict):
                data, tier = r["data"], r.get("tier")
        else:
            from platform_core import ladder
            data, tier, _att = ladder.escalate_json(task="mail_read", system=READ_SYSTEM, user=user,
                                                    schema=READ_SCHEMA, check=check, max_tokens=MAX_TOKENS,
                                                    db=db, enqueue=enqueue)
    except Exception as e:
        logger.warning("mail read failed: %s", e)
        return None
    if data is None:
        return None
    _store(subject, body, from_email, to_emails, data, tier, ref, db)
    return data


def _store(subject, body, from_email, to_emails, data, tier, ref, db) -> None:
    now = datetime.utcnow()
    try:
        d = _db(db)
        upd: Dict[str, Any] = {"$set": {"data": data, "tier": tier, "version": READ_VERSION, "at": now,
                                        "from_email": (from_email or "").lower(), "subject": (subject or "")[:200]}}
        if ref:
            upd["$addToSet"] = {"refs": ref}
        d["mail_reads"].update_one({"_id": read_key(subject, body)}, upd, upsert=True)
        style = data.get("style") or {}
        sender = (from_email or "").lower().strip()
        if sender and isinstance(style.get("sender"), dict):
            _keep_style(d, sender, style["sender"], now)
        if to_emails and isinstance(style.get("receiver"), dict):
            _keep_style(d, to_emails[0].lower().strip(), style["receiver"], now)
    except Exception as e:
        logger.warning("mail read store failed: %s", e)


def _keep_style(d, email: str, style: Dict[str, Any], now: datetime) -> None:
    d["writing_styles"].update_one(
        {"_id": email},
        {"$set": {"latest": style, "updated_at": now},
         "$push": {"history": {"$each": [{**style, "at": now}], "$slice": -20}},
         "$inc": {"mails": 1}},
        upsert=True)


def style_of(email: str, db=None) -> Optional[Dict[str, Any]]:
    """How this person writes (latest read), or None."""
    try:
        doc = _db(db)["writing_styles"].find_one({"_id": (email or "").lower().strip()}, {"latest": 1, "mails": 1})
        return {**doc["latest"], "mails": doc.get("mails", 0)} if doc and doc.get("latest") else None
    except Exception:
        return None
