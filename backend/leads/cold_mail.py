"""
"Add to cold mail" on Campaign > Lead Import (owner, 2026-12-14): a person puts
the people they selected into the cold mail campaign of their Business unit.

Nothing here sends mail, opens a campaign or touches the kill switch, and nothing
runs by itself: only people someone selected are added. The sender asks
leads/icp_check.py again before every mail.

A person is left out, with the reason, when they have no unit, must never get
cold mail (client, vendor, bounced, unsubscribed, not interested ...), have no
verified address, were already mailed by another brand, or have already been in
this campaign.
"""
import logging
import threading
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from leads.icp_check import (LABEL, blocked_reason, company_verdict, email_verified, known_dead, norm_email, parse_icp)
from leads.skrapp_jobs import BASKET, SERVICE

logger = logging.getLogger(__name__)

WAITING = ("not_started", "pending_scheduled", "in_sequence")
# put aside by the old bucket jobs or the send check, not by the person's own answer: may go back in line
RESUMABLE = ("held_campaign_rule", "moved_to_correct_bucket", "skipped_icp_mismatch", "paused_duplicate_brand",
             "icp_review")
_LOCK = threading.Lock()


def _addresses(lead: Dict[str, Any]) -> List[str]:
    """The person's address, then earlier and other ones: mail sent there counts too."""
    out = [lead.get("email")] + (lead.get("merged_emails") or []) + (lead.get("previous_emails") or [])
    return [e for e in dict.fromkeys(norm_email(x) for x in out) if e]


def _row(lead: Dict[str, Any], unit: str, campaign_id: str, by: str, now: datetime) -> Dict[str, Any]:
    name = lead.get("name") or " ".join(x for x in (lead.get("first_name"), lead.get("last_name")) if x)
    return {
        "lead_id": str(lead["_id"]), "name": name, "first_name": lead.get("first_name") or (name.split() or [""])[0],
        "company_name": lead.get("company_name") or "", "title": lead.get("title") or "",
        "company_industry": lead.get("company_industry") or "", "seniority_level": lead.get("seniority_level") or "",
        "country": lead.get("country") or "", "classification_basket": BASKET[unit],
        "lead_service_type": SERVICE[unit], "personalization_level": "medium",
        "workflow_status": "not_started", "current_step": 0, "next_send_at": now,
        "enrolled_at": now, "created_at": now, "updated_at": now, "enrolled_by": "lead_import", "enrolled_by_user": by,
        "email_source": lead.get("email_source"), "email_pattern_confidence": lead.get("email_pattern_confidence"),
        "sendable": True,  # only verified addresses get this far
        "verification_status": f"record:{str(lead.get('email_status') or '').lower()}", "verified_at": now}


def _decide(lead, rows, unit_of, campaign_for, mailed, dead, client, companies) -> Tuple[str, str]:
    """-> ('add' | 'resume', unit) or ('skip', why)."""
    why = blocked_reason(lead, dead)
    if why:
        return "skip", why
    unit = parse_icp(lead.get("business"))
    if unit not in LABEL:
        return "skip", "No business unit"
    email = norm_email(lead.get("email"))
    if not email:
        return "skip", "No email address"
    if unit not in campaign_for:
        return "skip", f"{LABEL[unit]} has no active campaign"
    mine = [r.get("workflow_status") for r in rows if unit_of.get(r.get("campaign_id")) == unit]
    if any(s in WAITING for s in mine):
        return "skip", "Already in this campaign"
    sent_by: Set[str] = set().union(*(mailed.get(e, set()) for e in _addresses(lead)))
    if sent_by - {unit}:
        return "skip", "Already mailed by " + ", ".join(LABEL[u] for u in LABEL if u in sent_by - {unit})
    if any(s in ("completed", "replied") for s in mine) or (sent_by and not mine):
        return "skip", "Already had this campaign"
    if any(s not in RESUMABLE for s in mine):
        return "skip", "Stopped earlier in this campaign"
    if not email_verified(lead):
        return "skip", "Email not verified"
    key = (unit, lead.get("company_name") or "", email.split("@")[-1], lead.get("title") or "")
    if key not in companies:
        companies[key] = company_verdict(email, unit, key[1], key[3], client)
    verdict, why = companies[key]
    if verdict != "fit":
        return "skip", "Company is our client, vendor or competitor" if verdict == "excluded" else "Job title does not buy this"
    return ("resume" if mine else "add"), unit


def add_people(client, ids: List[Any], apply: bool, by: str = "", now: Optional[datetime] = None) -> Dict[str, Any]:
    """Says what would happen to these people, and does it when `apply` is true."""
    with _LOCK:  # a second click waits, then finds them already in the campaign
        return _add_people(client, ids, apply, by, now or datetime.utcnow())


def _add_people(client, ids, apply, by, now) -> Dict[str, Any]:
    tdb, ea = client["torpedo"], client["email_automation"]
    queue = tdb["outreach_leads_v2"]
    camps = list(tdb["outreach_campaigns_v2"].find({}, {"campaign_id": 1, "business": 1, "is_active": 1}))
    unit_of = {c["campaign_id"]: c.get("business") for c in camps}
    campaign_for = {c["business"]: c["campaign_id"] for c in camps if c.get("is_active") and c.get("business") in LABEL}

    leads = list(ea["leads_enriched"].find({"_id": {"$in": ids}}))
    emails = list({e for d in leads for e in _addresses(d)})
    dead = known_dead(client) | {norm_email(d.get("email")) for d in
                                 ea["suppression_list"].find({"email": {"$in": emails}}, {"email": 1})}
    rows: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in queue.find({"email": {"$in": emails}}, {"email": 1, "campaign_id": 1, "workflow_status": 1, "current_step": 1}):
        rows[norm_email(r.get("email"))].append(r)
    mailed: Dict[str, Set[str]] = defaultdict(set)
    for s in tdb["outreach_sends_v2"].find({"email": {"$in": emails}, "status": {"$ne": "bounced"}},
                                           {"email": 1, "campaign_id": 1}):
        if unit_of.get(s.get("campaign_id")):
            mailed[norm_email(s.get("email"))].add(unit_of[s["campaign_id"]])

    added: Counter = Counter()
    left_out: Dict[str, List[str]] = defaultdict(list)
    seen: Set[str] = set()
    companies: Dict[Any, Tuple[str, str]] = {}
    for lead in leads:
        email = norm_email(lead.get("email"))
        mine = [r for e in _addresses(lead) for r in rows.get(e, [])]
        what, unit = _decide(lead, mine, unit_of, campaign_for, mailed, dead, client, companies)
        if what != "skip" and email in seen:
            what, unit = "skip", "Same address selected twice"
        if what == "skip":
            left_out[unit].append(lead.get("name") or email or "No name")
            continue
        seen.add(email)
        added[unit] += 1
        if not apply:
            continue
        for r in mine:  # waiting for another brand's first mail: the unit on the record wins
            if r.get("workflow_status") in WAITING and unit_of.get(r.get("campaign_id")) != unit:
                queue.update_one({"_id": r["_id"]}, {"$set": {
                    "pre_icp_status": r["workflow_status"], "workflow_status": "moved_to_correct_bucket",
                    "last_send_error": f"Business unit is {LABEL[unit]}", "updated_at": now}})
        if what == "resume":
            r = next(x for x in mine if unit_of.get(x.get("campaign_id")) == unit)
            queue.update_one({"_id": r["_id"]}, {"$set": {
                # icp_resumed_at: the sender then holds an address last mailed over 60 days ago
                "workflow_status": "in_sequence" if int(r.get("current_step") or 0) else "not_started",
                "email": email, "sendable": True, "next_send_at": now, "icp_resumed_at": now, "updated_at": now,
                "enrolled_by_user": by}})
        else:
            queue.update_one({"email": email, "campaign_id": campaign_for[unit]},
                             {"$setOnInsert": _row(lead, unit, campaign_for[unit], by, now)}, upsert=True)
    if apply:
        logger.info("[ColdMail] %s added %s, left out %s", by, dict(added), {k: len(v) for k, v in left_out.items()})
    return {"added": {u: added[u] for u in LABEL if added[u]}, "total": sum(added.values()),
            "left_out": [{"why": w, "n": len(p), "names": p[:5]}
                         for w, p in sorted(left_out.items(), key=lambda x: -len(x[1]))],
            "sending": _sending_on(tdb)}


def _sending_on(tdb) -> List[str]:
    """The units whose cold mail is switched on now; the same test the sender makes."""
    from messaging.deliverability import bu_outreach_open
    switch = tdb["outreach_kill_switch"].find_one({"_id": "global"})
    if not switch or switch.get("paused", True):
        return []
    return [u for u in LABEL if bu_outreach_open(tdb, u)]
