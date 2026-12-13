"""
Last look before a cold mail is sent: is this person still in the right bucket?

The ICP column decides the bucket (leads/campaign_buckets.py, owner
2026-12-13). Until then this file moved people by company type and mailed them
again from a second brand; that is gone. What is left can only stop a mail.
"""
import logging
from typing import Tuple

from leads import company_fit as cf

logger = logging.getLogger(__name__)


def gate(email: str, business: str, company: str, title: str, client=None) -> Tuple[str, str]:
    """-> ('send' | 'hold' | 'stop', why). Asked before every step."""
    from leads.campaign_buckets import parse_icp, icp_label
    if client is None:
        from db import get_client
        client = get_client()
    lead = client["email_automation"]["leads_enriched"].find_one(
        {"email": (email or "").strip().lower()}, {"business": 1})
    icp = parse_icp((lead or {}).get("business"))
    if not icp:
        return "hold", "no ICP on the record"
    if icp != business:
        return "stop", f"the record's ICP is {icp_label(icp)}"
    # the owner chose the bucket, so the company's type is taken as right; a
    # client, vendor or competitor, or a job that never buys, still stops it
    doc = cf.lookup(company, email.split("@")[-1], client=client, queue_if_unknown=False) or {}
    verdict, why = cf.decide({**doc, "type": cf.TYPE_FOR_BUSINESS.get(business)}, business, title)
    return ("send", "ICP matches") if verdict == "fit" else ("stop", why)


def known_dead(client) -> set:
    """Every address known to bounce: the outreach suppression list, any
    bounced outreach send, a lead marked bounced/invalid, and the shared
    suppression list's bounces. The resends of 2026-10-22 went to 199 such
    addresses (48% of the day's sends) because only the first was checked."""
    from app.services.email_structure import bounced_addresses
    tdb = client["torpedo"]  # == db.outreach()
    dead = {d["email"].strip().lower() for d in tdb["outreach_bounce_suppression"].find({}, {"email": 1})
            if d.get("email")}
    dead |= {e.strip().lower() for e in tdb["outreach_sends_v2"].distinct("email", {"status": "bounced"}) if e}
    dead |= {e.strip().lower() for e in client["email_automation"]["leads_enriched"].distinct(
        "email", {"email_status": {"$in": ["bounced", "Bounced", "invalid", "Invalid", "hard_bounce"]}}) if e}
    dead |= bounced_addresses(client)
    return dead
