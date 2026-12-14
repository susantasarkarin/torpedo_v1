"""
Last look before a cold mail is sent: may this brand mail this person?

The ICP is leads_enriched.business (owner, 2026-12-13). The Campaign records
page and the job that sorted records into cold mail buckets were removed the
same day, so nothing adds people to the cold mail queue any more and every stop
rule that job applied (client, vendor, not interested, already talking to us)
is asked here, before every step. This file can only stop a mail.
"""
import logging
import re
from typing import Any, Dict, Optional, Set, Tuple

from leads import company_fit as cf

logger = logging.getLogger(__name__)

LABEL = {"sfw": "Survey Fieldwork", "cogentix": "Cogentix Research", "bimwave": "BIMwave"}
NO_FIT = "No fit"

_ICP_WORDS = {
    "sfw": {"survey fieldwork", "surveyfieldwork", "survey fieldwork sfw", "sfw", "a", "basket a", "fieldwork",
            "data services", "data collection"},
    "cogentix": {"cogentix research", "cogentix", "cogentix research b", "b", "basket b", "consumer insights"},
    "bimwave": {"bimwave", "bim wave", "bim", "c", "basket c", "bimwave solutions", "bimwave consultants"},
    NO_FIT: {"no fit", "none of these", "not relevant", "no business fit"},
}
_ICP_LOOKUP = {w: k for k, words in _ICP_WORDS.items() for w in words}

GOOD_EMAIL = {"valid", "delivered", "verified", "deliverable"}
BAD_EMAIL = {"bounced", "invalid", "hard_bounce"}
_OUR_RELATION = {"client": "Client", "vendor": "Vendor", "both": "Client and vendor", "internal": "Internal"}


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


def blocked_reason(lead: Dict[str, Any], dead: Set[str] = frozenset()) -> Optional[str]:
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


def company_verdict(email: str, business: str, company: str, title: str, client) -> Tuple[str, str]:
    """-> ('fit' | 'excluded' | 'mismatch', why). The owner chose the unit, so the
    company's type is taken as right; a client, vendor or competitor, or a job
    that never buys, still stops it."""
    doc = cf.lookup(company, email.split("@")[-1], client=client) or {}
    return cf.decide({**doc, "type": cf.TYPE_FOR_BUSINESS.get(business)}, business, title)


def gate(email: str, business: str, company: str, title: str, client=None) -> Tuple[str, str]:
    """-> ('send' | 'hold' | 'stop', why). Asked before every step."""
    if client is None:
        from db import get_client
        client = get_client()
    lead = client["email_automation"]["leads_enriched"].find_one(
        {"email": norm_email(email)}) or {}
    blocked = blocked_reason(lead)
    if blocked:
        return "stop", blocked
    icp = parse_icp(lead.get("business"))
    if not icp:
        return "hold", "no ICP on the record"
    if icp != business:
        return "stop", f"the record's ICP is {icp_label(icp)}"
    verdict, why = company_verdict(email, business, company, title, client)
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
