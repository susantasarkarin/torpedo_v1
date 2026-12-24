"""
Skrapp for bounced people
(owner, 2026-10-22: "use skrapp.io to find company details, mail id's which
has bounced, lead enrichment. if you get new mail ids or fresh ids then you
need to consider it as a fresh outreach").

refind_bounced  a person whose address bounced is looked up again by name +
                company domain. A DIFFERENT address Skrapp calls "valid" goes on
                the lead and starts a NEW outreach row from step 1 -- the old
                row stays bounced. 1 email credit per address found; nothing is
                asked while the account has no credits (checked first, free).
"""
import logging
import re
import unicodedata
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

STATE = "skrapp_refind"  # torpedo.<STATE>, one doc per bounced address
# Bounced / same-brand-duplicate rows moved out of outreach_leads_v2 on
# 2026-12-01 (archived_reason: "bounced" | "duplicate_brand"). Bounced people
# are still re-found from here.
ARCHIVE = "outreach_leads_v2_archive"
BOUNCED = ("bounced", "needs_human_intervention")
SERVICE = {"sfw": "data_services", "cogentix": "consumer_insights", "bimwave": "bimwave"}
BASKET = {"sfw": "A", "cogentix": "B", "bimwave": "C"}


def _client():
    from db import get_client
    return get_client()


def _ascii(s: str) -> str:
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()


def lead_names(lead: Dict[str, Any]) -> Tuple[str, str]:
    """('jyoti', 'halder') from the lead. Initials and bracketed nicknames are
    dropped: 'A L Jagannath (Jaggi)' -> ('jagannath', '')."""
    from app.services.email_structure import split_name
    name = re.sub(r"\b(dr|mr|mrs|ms|miss|prof|er|ca|phd|mba|cfa|pmp|jr|sr|ii|iii)\b\.?", " ",
                  _ascii(lead.get("name") or ""), flags=re.I)
    first, last = split_name(name)
    if not first:
        f = re.sub(r"[^a-z]", "", _ascii(lead.get("first_name") or "").lower())
        l = re.sub(r"[^a-z]", "", _ascii(lead.get("last_name") or "").lower())
        first, last = (f, l) if len(f) > 1 else ("", "")
    return first, last


def _names(row: Dict[str, Any], lead: Dict[str, Any]):
    first, last = lead_names({**row, **{k: v for k, v in lead.items() if v}})
    return first, last


def _campaign_for(tdb, lead: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The campaign of the record's ICP (leads/icp_check.py); none without one."""
    from leads.icp_check import LABEL, parse_icp
    biz = parse_icp(lead.get("business"))
    return tdb["outreach_campaigns_v2"].find_one({"business": biz, "is_active": True}) if biz in LABEL else None


def refind_bounced(client=None, limit: int = 20, now: Optional[datetime] = None) -> Dict[str, Any]:
    from leads import skrapp_client
    from leads.icp_check import known_dead
    client = client or _client()
    now = now or datetime.utcnow()
    left = skrapp_client.email_credits_left(client)
    if left is not None and left <= 0:
        return {"skipped": "no Skrapp email credits left"}
    t, ea = client["torpedo"], client["email_automation"]
    state = t[STATE]
    done = {d["_id"] for d in state.find({}, {"_id": 1})}
    dead = known_dead(client)
    stats: Dict[str, int] = {}
    seen = set()
    def _bounced_rows():
        q = {"workflow_status": {"$in": list(BOUNCED)}, "reply_received": {"$ne": True}}
        yield from t["outreach_leads_v2"].find(q).sort("updated_at", -1)
        yield from t[ARCHIVE].find({**q, "archived_reason": "bounced"}).sort("updated_at", -1)
    for row in _bounced_rows():
        old = (row.get("email") or "").lower().strip()
        if not old or old in done or old in seen:
            continue
        seen.add(old)
        if len(seen) > limit:
            break
        lead = ea["leads_enriched"].find_one({"email": old}) or {}
        first, last = _names(row, lead)
        domain = (lead.get("company_domain") or "").lower() or old.split("@")[-1]
        from leads.email_pattern_system import company_email_domain
        domain = company_email_domain(domain) or old.split("@")[-1]
        r = skrapp_client.find(client, first, last, domain=domain, now=now)
        st = r.get("status")
        if st in ("monthly_limit", "not_configured", "key_rejected", "error"):
            stats[st] = stats.get(st, 0) + 1
            break  # out of credits / no key: not a verdict, try again later
        rec: Dict[str, Any] = {"at": now, "skrapp": st, "old_campaign": row.get("campaign_id")}
        new = (r.get("email") or "").lower()
        if st != "found":
            rec["result"] = "not_found"
        elif r.get("quality") not in skrapp_client.USABLE:
            rec.update(result="not_valid", candidate=new, quality=r.get("quality"))
        elif new == old or new in dead:
            rec.update(result="same_or_dead", candidate=new)
        elif t["outreach_leads_v2"].find_one({"email": new}):
            rec.update(result="already_enrolled", candidate=new)
        else:
            camp = _campaign_for(t, lead)
            if not camp:
                rec.update(result="no_campaign", candidate=new)
            else:
                holder = ea["leads_enriched"].find_one({"email": new})
                if holder and (not lead or holder["_id"] != lead["_id"]):
                    # the new address already belongs to another lead record (unique email index):
                    # use that record instead of renaming this one, which would fail on every run
                    ea["leads_enriched"].update_one({"_id": holder["_id"]}, {"$addToSet": {"previous_emails": old},
                                                                            "$set": {"updated_at": now}})
                    lead = {**lead, **holder}
                elif lead:
                    ea["leads_enriched"].update_one({"_id": lead["_id"]}, {
                        "$set": {"email": new, "email_source": "skrapp", "email_status": "Valid",
                                 "email_pattern_confidence": 0.9, "updated_at": now},
                        "$addToSet": {"previous_emails": old}})
                name = lead.get("name") or row.get("name") or f"{first} {last}".strip()
                t["outreach_leads_v2"].insert_one({
                    "lead_id": str(lead.get("_id") or row.get("lead_id") or ""), "campaign_id": camp["campaign_id"],
                    "email": new, "name": name, "first_name": first.title() if first else "",
                    "company_name": lead.get("company_name") or row.get("company_name") or "",
                    "title": lead.get("title") or row.get("title") or "",
                    "company_industry": lead.get("company_industry", ""),
                    "classification_basket": BASKET[camp["business"]],
                    "lead_service_type": SERVICE[camp["business"]], "personalization_level": "medium",
                    "workflow_status": "not_started", "current_step": 0, "next_send_at": now,
                    "enrolled_at": now, "created_at": now, "updated_at": now,
                    "email_source": "skrapp", "email_pattern_confidence": 0.9,
                    "sendable": True, "verification_status": "skrapp:valid", "verified_at": now,
                    "enrolled_by": "skrapp_refind", "replaces_bounced": old})
                rec.update(result="fresh_outreach", candidate=new, campaign=camp["business"])
        state.update_one({"_id": old}, {"$set": rec}, upsert=True)
        stats[rec["result"]] = stats.get(rec["result"], 0) + 1
    logger.info("[SkrappRefind] %s", stats)
    return stats


