"""
Vendor companies belong in the Vendor module, not Sales > Leads (owner,
2026-12-04: "all vendors should come under the Vendor module").

A company is a vendor when party_relationships says so (set by a person in
Mail review, or from the ICP dropdown on Sales > Leads). Then:
  - its people are copied to Vendor > Leads (email_automation.vendor_leads)
    and their sales lead is flagged transferred_to_vendor_leads, which takes
    it off Sales > Leads and out of outreach (same as
    scripts/move_vendor_leads.py; nothing is deleted, clearing the flag puts
    a lead back);
  - the company is listed on Vendor > All Vendors as a "company" vendor until
    it is set up as a panel or billing vendor.
"""
import re
from datetime import datetime
from typing import Any, Dict, List

from .company_fit import _company_ors, normalise_domain

VENDOR_RELATIONSHIPS = ("vendor", "both")


def _vendor_lead_doc(lead: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    """Same field mapping as POST /vendor-leads/transfer-from-ai-database."""
    s = lambda v: v.strip() if isinstance(v, str) else ""
    return {
        "name": s(lead.get("name")) or f"{s(lead.get('first_name'))} {s(lead.get('last_name'))}".strip() or "Unknown",
        "first_name": s(lead.get("first_name")),
        "last_name": s(lead.get("last_name")),
        "email": s(lead.get("email")).lower(),
        "title": s(lead.get("title")),
        "company": s(lead.get("company_name")) or s(lead.get("company")),
        "phone": s(lead.get("phone")),
        "linkedin_url": s(lead.get("linkedin_url")),
        "website": s(lead.get("company_website")) or s(lead.get("company_domain")),
        "industry": s(lead.get("company_industry")),
        "location": s(lead.get("location")),
        "seniority_level": lead.get("seniority_level"),
        "department": lead.get("department"),
        "status": "new",
        "notes": f"Moved from Sales > Leads on {now:%Y-%m-%d} (company is a vendor)",
        "source": "sales_leads",
        "source_lead_id": str(lead["_id"]),
        "source_collection": "leads_enriched",
        "transferred_from_ai_database": True,
        "created_at": now,
        "updated_at": now,
    }


def move_company_leads(db, name: str, domain: str) -> int:
    """Move every lead at this company to Vendor > Leads. -> leads moved."""
    ors = _company_ors(name, domain)
    if not ors:
        return 0
    leads, vendors = db["leads_enriched"], db["vendor_leads"]
    now = datetime.utcnow()
    moved = 0
    for lead in leads.find({"$or": ors, "transferred_to_vendor_leads": {"$ne": True}}):
        email = (lead.get("email") or "").strip().lower()
        existing = vendors.find_one({"email": email}, {"_id": 1}) if email else None
        if existing:
            vid = existing["_id"]
        else:
            vid = vendors.insert_one(_vendor_lead_doc(lead, now)).inserted_id
        leads.update_one({"_id": lead["_id"]}, {"$set": {
            "transferred_to_vendor_leads": True, "transferred_at": now,
            "vendor_lead_id": str(vid), "vendor_move_reason": "company_is_vendor"}})
        moved += 1
    return moved


def vendor_companies(db, search: str = "") -> List[Dict[str, Any]]:
    """Companies marked vendor in party_relationships, one row per domain
    (a bare-name key is listed only when no domain key covers it)."""
    rels = list(db["party_relationships"].find(
        {"relationship": {"$in": list(VENDOR_RELATIONSHIPS)}, "key": {"$type": "string"}}))
    domains = {normalise_domain(r["key"]) for r in rels if "." in r["key"] and "@" not in r["key"]}
    rows = []
    for r in rels:
        key = r["key"].strip().lower()
        if "@" in key:
            continue
        is_domain = "." in key
        if not is_domain and any(d.split(".")[0] == key.replace(" ", "") or key in d for d in domains):
            continue
        k = re.escape(key)
        q = {"$or": [{"website": {"$regex": f"{k}/?$", "$options": "i"}},
                     {"email": {"$regex": f"@{k}$", "$options": "i"}}]} if is_domain \
            else {"company": {"$regex": f"^\\s*{k}\\s*$", "$options": "i"}}
        contacts = db["vendor_leads"].count_documents(q)
        one = db["vendor_leads"].find_one(q, {"company": 1, "email": 1, "name": 1}) or {}
        name = r.get("name") or one.get("company") or key
        if search and search.lower() not in f"{name} {key}".lower():
            continue
        rows.append({
            "_id": f"company:{key}", "source_id": str(r["_id"]), "vendor_type": "company",
            "display_name": name, "domain": key if is_domain else "",
            "email": one.get("email") or "", "contact_person": one.get("name") or "",
            "phone": "", "status": "active", "contacts": contacts,
            "relationship": r.get("relationship"), "created_at": r.get("at") or r.get("updated_at"),
        })
    return rows
