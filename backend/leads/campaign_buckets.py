"""
Which cold mail bucket a record belongs to -- the only place that decides it.

Owner, 2026-12-13: "depending on the icp column put the record in the proper
cold mail bucket" ... "use my Business column as the ICP".

The ICP is leads_enriched.business (Survey Fieldwork / Cogentix Research /
BIMwave). Nothing is guessed: a record without one waits in "Needs ICP".
Before this, five jobs each decided from another field (classification_basket,
icp_segment, company type), and 1,856 records ready for cold mail sat in a
bucket the owner had not chosen.

route() says where one record goes; sync() applies it to the cold mail queue
(torpedo.outreach_leads_v2) and stores the answer on the record as
campaign_bucket / campaign_reason / campaign_status, which the Campaign page
reads. It never sends mail.
"""
import logging
import re
import threading
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from pymongo import InsertOne, UpdateOne

logger = logging.getLogger(__name__)

LABEL = {"sfw": "Survey Fieldwork", "cogentix": "Cogentix Research", "bimwave": "BIMwave"}
NO_FIT = "No fit"
BASKET = {"sfw": "A", "cogentix": "B", "bimwave": "C"}
SERVICE = {"sfw": "data_services", "cogentix": "consumer_insights", "bimwave": "bimwave"}
# campaign_bucket values besides the three businesses
WAITING = ("needs_icp", "check_email", "no_email", "mailed_other", "blocked")

_ICP_WORDS = {
    "sfw": {"survey fieldwork", "surveyfieldwork", "survey fieldwork sfw", "sfw", "a", "basket a", "fieldwork",
            "data services", "data collection"},
    "cogentix": {"cogentix research", "cogentix", "cogentix research b", "b", "basket b", "consumer insights"},
    "bimwave": {"bimwave", "bim wave", "bim", "c", "basket c", "bimwave solutions", "bimwave consultants"},
    NO_FIT: {"no fit", "none of these", "not relevant", "no business fit"},
}
_ICP_LOOKUP = {w: k for k, words in _ICP_WORDS.items() for w in words}

ACTIVE = ("not_started", "pending_scheduled", "in_sequence")
HELD = "held_campaign_rule"
# a row parked by the old bucket jobs (or by this one) that may go back in line
RESUMABLE = {HELD, "moved_to_correct_bucket", "skipped_icp_mismatch", "paused_duplicate_brand", "icp_review"}
STATUS_LABEL = {
    "not_started": "Queued", "pending_scheduled": "Queued", "in_sequence": "In sequence",
    "completed": "Finished", "replied": "Replied", "bounced": "Bounced", "suppressed": "Stopped",
}

GOOD_EMAIL = {"valid", "delivered", "verified", "deliverable"}
BAD_EMAIL = {"bounced", "invalid", "hard_bounce"}
_OUR_RELATION = {"client": "Client", "vendor": "Vendor", "both": "Client and vendor", "internal": "Internal"}

# every field route() and sync() read
FIELDS = {f: 1 for f in (
    "email", "name", "first_name", "last_name", "title", "company_name", "company_domain", "company_industry",
    "seniority_level", "linkedin_url", "business", "email_status", "email_source", "email_pattern_confidence",
    "verification_status_inhouse", "cold_email_ready", "cold_outreach_blocked", "segment", "company_relationship",
    "lead_status", "stage", "mail_two_way", "junk", "transferred_to_vendor_leads", "superseded_by",
    "merged_emails", "previous_emails", "campaign_bucket", "campaign_reason", "campaign_status")}


def parse_icp(value: Any) -> Optional[str]:
    """'Survey Fieldwork (SFW)', 'cogentix', 'C' ... -> sfw | cogentix | bimwave | 'No fit' | None."""
    words = " ".join(re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).split())
    return _ICP_LOOKUP.get(words)


def icp_label(key: Optional[str]) -> str:
    return LABEL.get(key or "", key or "")


def norm_email(v: Any) -> str:
    return str(v or "").strip().lower()


def email_verified(lead: Dict[str, Any]) -> bool:
    return (str(lead.get("email_status") or "").strip().lower() in GOOD_EMAIL
            or lead.get("verification_status_inhouse") == "inhouse:valid")


def blocked_reason(lead: Dict[str, Any], dead: Set[str]) -> Optional[str]:
    """Why this person must never get cold mail, or None."""
    from leads.canonical_ingestion import company_role
    seg = str(lead.get("segment") or "").lower()
    if seg in _OUR_RELATION:
        return _OUR_RELATION[seg]
    email = norm_email(lead.get("email"))
    role = company_role(email.split("@", 1)[1] if "@" in email else lead.get("company_domain") or "")
    if role:
        return {"Both (Client & Vendor)": "Client and vendor", "Internal / Test": "Internal"}.get(role, role)
    if lead.get("company_relationship") in _OUR_RELATION:
        return _OUR_RELATION[lead["company_relationship"]]
    if lead.get("transferred_to_vendor_leads"):
        return "Moved to Vendors"
    if lead.get("superseded_by"):
        return "Old address, person has moved"
    if lead.get("stage") in ("won", "discovery_call") or lead.get("mail_two_way") is True:
        return "Already talking to us"
    if str(lead.get("lead_status") or "") == "Negative":
        return "Not interested"
    junk = lead.get("junk")
    junk = junk.get("reason") if isinstance(junk, dict) else junk
    if email and (email in dead or str(lead.get("email_status") or "").lower() in BAD_EMAIL
                  or junk == "bounced" and not email_verified(lead)):
        return "Bounced or unsubscribed"
    if junk and junk != "bounced":
        return "Personal email" if "personal" in str(junk) else "No business fit" if "fit" in str(junk) else "Hidden"
    ready = str(lead.get("cold_email_ready") or "")
    for mark, why in (("no business fit", "No business fit"), ("duplicate", "Duplicate"), ("internal", "Internal")):
        if ready.startswith("No") and mark in ready:
            return why
    if parse_icp(lead.get("business")) == NO_FIT:
        return "No business fit"
    if lead.get("cold_outreach_blocked") is True:
        return "Blocked"
    return None


def route(lead: Dict[str, Any], dead: Set[str], mailed_by: Iterable[str] = (),
          proven: bool = False) -> Tuple[str, str]:
    """-> (bucket, reason). bucket is a business key or one of WAITING.
    mailed_by: businesses that already mailed this person (at any address);
    proven: this address already took our mail without bouncing."""
    why = blocked_reason(lead, dead)
    if why:
        return "blocked", why
    biz = parse_icp(lead.get("business"))
    if biz not in LABEL:
        return "needs_icp", "No ICP on this record"
    if not norm_email(lead.get("email")):
        return "no_email", "No email address"
    mailed_by = set(mailed_by)
    if mailed_by and biz not in mailed_by:
        return "mailed_other", "Already mailed by " + ", ".join(LABEL[b] for b in LABEL if b in mailed_by)
    if not proven and not email_verified(lead):
        return "check_email", "Email not verified yet"
    return biz, ""


def do_not_mail(client) -> Set[str]:
    """Every address that bounced, unsubscribed or was stopped by a person."""
    from leads.icp_check import known_dead
    dead = known_dead(client)
    dead |= {norm_email(d.get("email")) for d in client["email_automation"]["suppression_list"].find({}, {"email": 1})}
    dead.discard("")
    return dead


def mailed_by_business(tdb, biz_of: Dict[str, str], emails: Optional[List[str]] = None) -> Dict[str, Set[str]]:
    """email -> the businesses whose mail it has taken (a bounce reached nobody)."""
    out: Dict[str, Set[str]] = defaultdict(set)
    q: Dict[str, Any] = {"status": {"$ne": "bounced"}}
    if emails is not None:
        q["email"] = {"$in": emails}
    for s in tdb["outreach_sends_v2"].find(q, {"email": 1, "campaign_id": 1}):
        b = biz_of.get(s.get("campaign_id"))
        if b:
            out[norm_email(s.get("email"))].add(b)
    return out


def other_addresses(lead: Dict[str, Any]) -> List[str]:
    """The person's other and earlier addresses; mail sent there counts."""
    return [norm_email(e) for e in (lead.get("merged_emails") or []) + (lead.get("previous_emails") or [])]


def history(lead: Dict[str, Any], mailed: Dict[str, Set[str]]) -> Tuple[Set[str], bool]:
    """-> (businesses that mailed this person, whether the current address took mail)."""
    own = mailed.get(norm_email(lead.get("email")), set())
    return own.union(*(mailed.get(e, set()) for e in other_addresses(lead))), bool(own)


def _new_row(lead: Dict[str, Any], biz: str, campaign_id: str, now: datetime) -> Dict[str, Any]:
    name = lead.get("name") or " ".join(x for x in (lead.get("first_name"), lead.get("last_name")) if x)
    return {
        "lead_id": str(lead["_id"]), "campaign_id": campaign_id, "email": norm_email(lead["email"]), "name": name,
        "first_name": lead.get("first_name") or ((name.split() or [""])[0]),
        "company_name": lead.get("company_name") or "", "title": lead.get("title") or "",
        "company_industry": lead.get("company_industry") or "", "seniority_level": lead.get("seniority_level") or "",
        "classification_basket": BASKET[biz], "lead_service_type": SERVICE[biz], "personalization_level": "medium",
        "workflow_status": "not_started", "current_step": 0, "next_send_at": now,
        "enrolled_at": now, "created_at": now, "updated_at": now, "enrolled_by": "campaign_icp",
        "email_source": lead.get("email_source"), "email_pattern_confidence": lead.get("email_pattern_confidence"),
        # route() only lets a verified address through, which is what `sendable` asserts
        "sendable": True, "verification_status": f"record:{str(lead.get('email_status') or '').lower()}",
        "verified_at": now}


def _status_label(rows: List[Dict[str, Any]]) -> str:
    """One word for where the person is in their own bucket."""
    states = [r.get("workflow_status") for r in rows]
    for s in ("replied", "in_sequence", "not_started", "pending_scheduled", "completed"):
        if s in states:
            return STATUS_LABEL[s]
    return STATUS_LABEL.get(states[0], "Stopped") if states else "Queued"


_LOCK = threading.Lock()


def sync(client=None, apply: bool = True, ids: Optional[List[Any]] = None,
         now: Optional[datetime] = None) -> Dict[str, Any]:
    """Put every record (or just `ids`) where route() says.

    Returns counts, plus the queue changes when apply is False so they can be
    reviewed first. One run at a time; a scheduled run that meets another one
    is skipped, a run for `ids` (an upload, an ICP edit) waits its turn."""
    if not _LOCK.acquire(blocking=ids is not None or not apply):
        return {"skipped": "already running"}
    try:
        return _sync(client, apply, ids, now or datetime.utcnow())
    finally:
        _LOCK.release()


def _sync(client, apply, ids, now) -> Dict[str, Any]:
    if client is None:
        from db import get_client
        client = get_client()
    tdb, leads = client["torpedo"], client["email_automation"]["leads_enriched"]
    queue = tdb["outreach_leads_v2"]
    camps = list(tdb["outreach_campaigns_v2"].find({}, {"campaign_id": 1, "business": 1, "is_active": 1}))
    biz_of = {c["campaign_id"]: c.get("business") for c in camps}
    campaign_for = {c["business"]: c["campaign_id"] for c in camps if c.get("is_active") and c.get("business") in LABEL}
    dead = do_not_mail(client)

    records = list(leads.find({"_id": {"$in": list(ids)}} if ids is not None else {}, FIELDS))
    emails = None
    if ids is not None:
        emails = [e for e in (norm_email(x) for d in records for x in
                              [d.get("email")] + other_addresses(d)) if e]
    mailed = mailed_by_business(tdb, biz_of, emails)
    rows: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in queue.find({"email": {"$in": emails}} if emails is not None else {},
                        {"email": 1, "campaign_id": 1, "workflow_status": 1, "current_step": 1, "pre_icp_status": 1,
                         "sendable": 1}):
        rows[norm_email(r.get("email"))].append(r)

    buckets: Counter = Counter()
    reasons: Counter = Counter()
    moves: Counter = Counter()
    changes: List[Dict[str, Any]] = []
    queue_ops, lead_ops = [], []

    def _hold(r, email, status, why, lead=None):
        moves["taken out of the queue: " + why] += 1
        changes.append({"email": email, "from": biz_of.get(r.get("campaign_id")), "action": "taken out", "why": why,
                        "name": (lead or {}).get("name"), "company": (lead or {}).get("company_name")})
        queue_ops.append(UpdateOne({"_id": r["_id"]}, {"$set": {
            "pre_icp_status": r.get("workflow_status"), "workflow_status": status,
            "last_send_error": why[:300], "updated_at": now}}))

    for lead in records:
        email = norm_email(lead.get("email"))
        mine_all = rows.pop(email, []) if email else []
        sent_by, proven = history(lead, mailed)
        bucket, why = route(lead, dead, sent_by, proven)
        status = ""
        active = [r for r in mine_all if r.get("workflow_status") in ACTIVE]
        if bucket not in LABEL:
            for r in active:
                _hold(r, email, HELD, why, lead)
        else:
            for r in active:
                if biz_of.get(r.get("campaign_id")) != bucket:
                    _hold(r, email, "moved_to_correct_bucket", f"ICP is {LABEL[bucket]}", lead)
            mine = [r for r in mine_all if biz_of.get(r.get("campaign_id")) == bucket]
            parked = [r for r in mine if r.get("workflow_status") in RESUMABLE]
            if not mine and bucket in campaign_for:
                moves[f"added to {LABEL[bucket]}"] += 1
                changes.append({"email": email, "to": bucket, "action": "added", "why": "",
                                "name": lead.get("name"), "company": lead.get("company_name")})
                queue_ops.append(InsertOne(_new_row(lead, bucket, campaign_for[bucket], now)))
            elif mine and len(parked) == len(mine) and not (sent_by - {bucket}):
                r = parked[0]
                back = "in_sequence" if int(r.get("current_step") or 0) else "not_started"
                r["workflow_status"] = back
                moves[f"back in line in {LABEL[bucket]}"] += 1
                changes.append({"email": email, "to": bucket, "action": "back in line", "why": "",
                                "name": lead.get("name"), "company": lead.get("company_name")})
                upd = {"workflow_status": back, "next_send_at": now, "updated_at": now}
                if email_verified(lead):
                    upd["sendable"] = True
                queue_ops.append(UpdateOne({"_id": r["_id"]}, {"$set": upd}))
            status = _status_label(mine)
        buckets[bucket] += 1
        if why:
            reasons[(bucket, why)] += 1
        new = {"campaign_bucket": bucket, "campaign_reason": why, "campaign_status": status}
        if any(lead.get(k) != v for k, v in new.items()):
            lead_ops.append(UpdateOne({"_id": lead["_id"]}, {"$set": new}))

    if ids is None:  # people in the queue who are not in the records at all: no ICP, so they wait
        for email, rs in rows.items():
            for r in rs:
                if r.get("workflow_status") in ACTIVE:
                    _hold(r, email, HELD, "Not in the records")

    if apply:
        for col, ops in ((queue, queue_ops), (leads, lead_ops)):
            for i in range(0, len(ops), 1000):
                col.bulk_write(ops[i:i + 1000], ordered=False)
    out = {"records": len(records), "buckets": dict(buckets), "moves": dict(moves), "records_updated": len(lead_ops),
           "reasons": [{"bucket": b, "reason": r, "n": n} for (b, r), n in reasons.most_common()]}
    if not apply:
        out["changes"] = changes
    logger.info("[CampaignBuckets] %s", {k: out[k] for k in ("records", "buckets", "moves")})
    return out


def set_icp(client, ids: List[Any], icp: Optional[str], by: str = "") -> int:
    """A person sets (or clears) the ICP on records; they move at once."""
    label = icp_label(icp) if icp else ""
    n = client["email_automation"]["leads_enriched"].update_many({"_id": {"$in": list(ids)}}, {"$set": {
        "business": label, "business_how": "set by a person", "business_by": by,
        "business_at": datetime.utcnow()}})
    sync(client, ids=list(ids))
    return getattr(n, "matched_count", len(ids))
