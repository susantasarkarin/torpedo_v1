"""
Vendor companies belong in the Vendor module, not Sales > Leads (owner,
2026-12-04: "all vendors should come under the Vendor module").

A lead is a vendor when its company is marked vendor in party_relationships
(Mail review, or the ICP dropdown on Sales > Leads) or the party check labelled
the record vendor (leads.party_type -> leads_enriched.party_type). Then:
  - its person is copied to Vendor > Leads (email_automation.vendor_leads) and
    the sales lead is flagged transferred_to_vendor_leads, which takes it off
    Sales > Leads and out of outreach. Nothing is deleted; clearing the flag
    puts a lead back. sync_vendor_marked() does this every 30 minutes.
  - Vendor > All Vendors lists every vendor company (vendor_companies()):
    panel and billing vendors come from their own collections, the rest from
    party_relationships and the people in Vendor > Leads.
A company a person set to an ICP basket (manual company type A/B/C) is never
moved, whatever the party check says (owner 2026-12-04: Kantar, Ipsos, GfK,
Schlesinger are Survey Fieldwork, not vendors).
"""
import re
from datetime import datetime

from pymongo.errors import DuplicateKeyError
from typing import Any, Dict, Iterable, List, Optional

from .company_fit import (BASKET_FOR_TYPE, COLLECTION, _WEBMAIL, _company_ors, company_key,
                          normalise_domain)

VENDOR_RELATIONSHIPS = ("vendor", "both")
_SUFFIX = re.compile(r"[,.]?\s+(inc|llc|ltd|limited|pvt|private|gmbh|ab|bv|sa|plc|corp|co|group|"
                     r"corporation|company)\.?$", re.I)


def norm_company(name: str) -> str:
    """'Prodege, LLC' and 'Prodege' -> 'prodege'."""
    n = re.sub(r"\s+", " ", (name or "").strip().lower())
    prev = None
    while prev != n:
        prev, n = n, _SUFFIX.sub("", n).strip(" ,.")
    return n


def _email_domain(email: str) -> str:
    d = (email or "").rsplit("@", 1)[-1].strip().lower() if "@" in (email or "") else ""
    return "" if d in _WEBMAIL else d


# ---------------------------------------------------------------------------
# moving people between Sales > Leads and Vendor > Leads
# ---------------------------------------------------------------------------
def _vendor_lead_doc(lead: Dict[str, Any], now: datetime, reason: str) -> Dict[str, Any]:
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
        "notes": f"Moved from Sales > Leads on {now:%Y-%m-%d} ({reason.replace('_', ' ')})",
        "source": "sales_leads",
        "source_lead_id": str(lead["_id"]),
        "source_collection": "leads_enriched",
        "transferred_from_ai_database": True,
        "created_at": now,
        "updated_at": now,
    }


def _move_lead(db, lead: Dict[str, Any], reason: str, now: datetime) -> None:
    vendors = db["vendor_leads"]
    email = (lead.get("email") or "").strip().lower()
    existing = vendors.find_one({"email": email}, {"_id": 1}) if email else None
    vid = existing["_id"] if existing else vendors.insert_one(_vendor_lead_doc(lead, now, reason)).inserted_id
    db["leads_enriched"].update_one({"_id": lead["_id"]}, {"$set": {
        "transferred_to_vendor_leads": True, "transferred_at": now,
        "vendor_lead_id": str(vid), "vendor_move_reason": reason}})


def move_company_leads(db, name: str, domain: str) -> int:
    """Move every lead at this company to Vendor > Leads. -> leads moved."""
    ors = _company_ors(name, domain)
    if not ors:
        return 0
    now = datetime.utcnow()
    moved = 0
    cache: Dict[str, bool] = {}
    for lead in db["leads_enriched"].find({"$or": ors, "transferred_to_vendor_leads": {"$ne": True}}):
        # a person whose own company was put in A/B/C by the owner stays, even
        # when a shared website matched (Schlesinger people with website
        # sago.com were moved when Sago was marked vendor, 2026-12-04)
        if _icp_set_by_person(db, lead, cache):
            continue
        _move_lead(db, lead, "company_is_vendor", now)
        moved += 1
    return moved


def _icp_set_by_person(db, lead: Dict[str, Any], cache: Dict[str, bool]) -> bool:
    """True when a person put this lead's company in basket A/B/C."""
    name = lead.get("company_name") or lead.get("company") or ""
    dom = normalise_domain(lead.get("company_domain") or "") or _email_domain(lead.get("email") or "")
    keys = [k for k in {company_key(name, dom), company_key(name)} if k]
    out = False
    for k in keys:
        if k not in cache:
            doc = db[COLLECTION].find_one({"_id": k}, {"type": 1, "source": 1}) or {}
            cache[k] = doc.get("source") == "manual" and doc.get("type") in BASKET_FOR_TYPE
        out = out or cache[k]
    return out


def _owner_segment(db, domain: str, cache: Dict[str, str]) -> str:
    """The owner's reviewed role for a company domain: 'client', 'vendor',
    'both' or ''. email_automation.company_roles holds the owner's company
    review (2026-12-02 onwards) and outranks the automatic party check."""
    if not domain:
        return ""
    if domain not in cache:
        seg = ((db["company_roles"].find_one({"domain": domain}, {"segment": 1}) or {})
               .get("segment") or "").lower()
        cache[domain] = "both" if "both" in seg else "vendor" if "vendor" in seg else \
            "client" if "client" in seg else ""
    return cache[domain]


def _lead_domain(lead: Dict[str, Any]) -> str:
    return normalise_domain(lead.get("company_domain") or "") or _email_domain(lead.get("email") or "")


def sync_vendor_marked(db, apply: bool = True, limit: int = 5000) -> Dict[str, int]:
    """Move every Sales lead marked vendor (party check, or company_relationship)
    that is still on Sales > Leads. Run every 30 minutes by the scheduler.

    Never moved: a person at a company the owner reviewed as Client or Both
    (company_roles), and a person a human already placed (party_type_how starts
    with 'owner'), e.g. Google research buyers kept in Sales on 2026-12-05 while
    Google's service senders are vendors."""
    q = {"$or": [{"party_type": "vendor"}, {"company_relationship": "vendor"}],
         "transferred_to_vendor_leads": {"$ne": True}, "superseded_by": {"$exists": False},
         "junk": {"$exists": False}}
    now = datetime.utcnow()
    cache: Dict[str, bool] = {}
    seg_cache: Dict[str, str] = {}
    stats = {"moved": 0, "skipped_icp_set_by_person": 0, "skipped_status_set_by_person": 0,
             "skipped_owner_client": 0, "skipped_placed_by_person": 0}
    for lead in db["leads_enriched"].find(q).limit(limit):
        if _icp_set_by_person(db, lead, cache):
            stats["skipped_icp_set_by_person"] += 1
            continue
        if lead.get("lead_status_source") == "human" and lead.get("lead_status") in ("Positive", "Needs Human"):
            stats["skipped_status_set_by_person"] += 1
            continue
        if str(lead.get("party_type_how") or "").lower().startswith("owner"):
            stats["skipped_placed_by_person"] += 1
            continue
        if _owner_segment(db, _lead_domain(lead), seg_cache) in ("client", "both"):
            stats["skipped_owner_client"] += 1
            continue
        if apply:
            _move_lead(db, lead, "marked_vendor", now)
        stats["moved"] += 1
    return stats


def sync_owner_clients_back(db, apply: bool = True) -> Dict[str, int]:
    """People in Vendor > Leads whose company the owner reviewed as Client go
    back to Sales > Leads (owner 2026-12-05: "follow my ruling"). Companies
    reviewed as Both stay in both modules. Run with sync_vendor_marked."""
    stats = {"returned": 0, "created": 0, "domains": 0}
    for r in db["company_roles"].find({"segment": {"$regex": "client", "$options": "i"}},
                                      {"domain": 1, "segment": 1}):
        seg = (r.get("segment") or "").lower()
        dom = normalise_domain(r.get("domain") or "")
        if "both" in seg or "vendor" in seg or not dom or dom in _WEBMAIL:
            continue
        if not db["vendor_leads"].find_one(
                {"email": {"$regex": f"@{re.escape(dom)}$", "$options": "i"}}, {"_id": 1}):
            continue
        out = move_company_back(db, "", [dom], apply=apply)
        stats["domains"] += 1
        for k, v in out.items():
            stats[k] = stats.get(k, 0) + v
    return stats


def move_company_back(db, name: str, domains: Iterable[str] = (), apply: bool = True) -> Dict[str, int]:
    """A company is not a vendor after all: its people go from Vendor > Leads
    back to Sales > Leads. A person who came from a Sales lead gets that lead
    back; one who came from the mail pool gets a new Sales lead (no outreach
    enrollment). The vendor_leads record is archived to vendor_leads_moved_back."""
    domains = [normalise_domain(d) for d in domains if d]
    ors: List[Dict[str, Any]] = []
    n = norm_company(name)
    if n and len(n) >= 2:
        ors.append({"company": {"$regex": f"^\\s*{re.escape(n)}\\b", "$options": "i"}})
    for d in domains:
        ors.append({"email": {"$regex": f"@{re.escape(d)}$", "$options": "i"}})
    if not ors:
        return {"returned": 0, "created": 0}
    L, V = db["leads_enriched"], db["vendor_leads"]
    now = datetime.utcnow()
    stats = {"returned": 0, "created": 0}
    for v in list(V.find({"$or": ors})):
        email = (v.get("email") or "").strip().lower()
        lead = None
        if v.get("source_lead_id"):
            try:
                from bson import ObjectId
                lead = L.find_one({"_id": ObjectId(v["source_lead_id"])}, {"_id": 1})
            except Exception:
                lead = None
        if not lead and email:
            lead = L.find_one({"email": email}, {"_id": 1})
        if apply:
            back = {"$unset": {"transferred_to_vendor_leads": "", "transferred_at": "", "vendor_lead_id": "",
                               "vendor_move_reason": "", "company_relationship": ""},
                    "$set": {"party_type": "potential_client", "party_type_how": "owner: not a vendor",
                             "moved_back_from_vendor_leads_at": now, "updated_at": now}}
            if lead:
                L.update_one({"_id": lead["_id"]}, back)
            elif email:
                doc = {
                    "name": v.get("name"), "first_name": v.get("first_name"),
                    "last_name": v.get("last_name"), "email": email, "title": v.get("title"),
                    "company_name": v.get("company") or name, "company_domain": _email_domain(email),
                    "phone": v.get("phone"), "linkedin_url": v.get("linkedin_url"),
                    "source": "mail_pool", "mail_two_way": True, "party_type": "potential_client",
                    "party_type_how": "owner: not a vendor", "moved_back_from_vendor_leads_at": now,
                    "created_at": v.get("created_at") or now, "updated_at": now}
                # linkedin_url and email are unique (sparse) indexes: a blank
                # value must be left out, not stored as ""
                try:
                    L.insert_one({k: val for k, val in doc.items() if val not in (None, "")})
                except DuplicateKeyError:
                    stats["skipped_duplicate"] = stats.get("skipped_duplicate", 0) + 1
                    continue
            db["vendor_leads_moved_back"].insert_one({**v, "moved_back_at": now})
            V.delete_one({"_id": v["_id"]})
        stats["returned" if lead else "created"] += 1
    return stats


# ---------------------------------------------------------------------------
# the All Vendors list
# ---------------------------------------------------------------------------
def vendor_companies(db, search: str = "") -> List[Dict[str, Any]]:
    """One row per vendor company that is not (yet) a panel or billing vendor:
    every company with people in Vendor > Leads, plus every company marked
    vendor in party_relationships."""
    rows: Dict[str, Dict[str, Any]] = {}
    by_domain: Dict[str, str] = {}

    def row_for(key: str, name: str) -> Dict[str, Any]:
        if key not in rows:
            rows[key] = {"_id": f"company:{key}", "source_id": key, "vendor_type": "company",
                         "display_name": name, "domain": "", "domains": [], "email": "",
                         "contact_person": "", "phone": "", "status": "active", "contacts": 0,
                         "relationship": None, "created_at": None}
        return rows[key]

    def add_domain(row: Dict[str, Any], key: str, d: str) -> None:
        if d and d not in row["domains"]:
            row["domains"].append(d)
            by_domain.setdefault(d, key)

    # people in Vendor > Leads, by company
    pipeline = [{"$group": {
        "_id": {"$toLower": {"$trim": {"input": {"$ifNull": ["$company", ""]}}}},
        "name": {"$first": "$company"}, "contacts": {"$sum": 1},
        "email": {"$first": "$email"}, "person": {"$first": "$name"},
        "emails": {"$push": "$email"}, "created_at": {"$min": "$created_at"}}},
        {"$sort": {"contacts": -1}}]
    for g in db["vendor_leads"].aggregate(pipeline, allowDiskUse=True):
        doms = {_email_domain(e) for e in (g.get("emails") or []) if e}
        doms.discard("")
        key = norm_company(g["_id"]) or (sorted(doms)[0] if doms else "")
        if not key:
            continue
        # a company with no name but a domain another company already has joins it
        if not norm_company(g["_id"]) and any(d in by_domain for d in doms):
            key = by_domain[next(d for d in doms if d in by_domain)]
        row = row_for(key, (g.get("name") or "").strip() or key)
        row["contacts"] += g["contacts"]
        if not row["email"]:
            row["email"], row["contact_person"] = g.get("email") or "", g.get("person") or ""
        row["created_at"] = row["created_at"] or g.get("created_at")
        for d in sorted(doms):
            add_domain(row, key, d)

    # companies marked vendor
    for r in db["party_relationships"].find(
            {"relationship": {"$in": list(VENDOR_RELATIONSHIPS)}, "key": {"$type": "string"}}):
        k = r["key"].strip().lower()
        if "@" in k:
            continue
        if "." in k:
            d = normalise_domain(k)
            parent = next((p for p in by_domain if d != p and d.endswith("." + p)), None)
            key = by_domain.get(d) or (by_domain[parent] if parent else None) \
                or norm_company(r.get("name") or "") or d
            row = row_for(key, r.get("name") or d)
            add_domain(row, key, d)
        else:
            key = norm_company(r.get("name") or k)
            row = row_for(key, r.get("name") or k)
        row["relationship"] = r.get("relationship")
        # the name the company was marked vendor under beats one derived from
        # a mail domain ("luc.id" -> "Luc" showed instead of Lucid, 2026-12-04)
        if r.get("name"):
            row["display_name"] = r["name"]

    out = []
    for row in rows.values():
        row["domains"].sort(key=lambda x: (len(x), x))
        row["domain"] = row["domains"][0] if row["domains"] else ""
        if search and search.lower() not in f"{row['display_name']} {' '.join(row['domains'])}".lower():
            continue
        out.append(row)
    return out
