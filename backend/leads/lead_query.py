"""
The pieces of a leads_enriched list query that Sales > Leads and Lead Import
share: which records are hidden, the search box, the status filter, sorting and
paging. No database is opened here; every function takes the collection.
"""
from typing import Any, Dict, List, Optional, Tuple

from pymongo import ASCENDING, DESCENDING

from .icp_check import LABEL, parse_icp

UNITS = tuple(LABEL)  # sfw, cogentix, bimwave

# Table column key -> field it sorts on. A whitelist, so a request can never
# sort on an arbitrary path.
SORT_FIELDS = {
    "lead": "name", "email": "email", "company": "company_name",
    "icp": "classification_basket", "fit": "fit_tier", "persona": "persona_label",
    "reply": "mail_pool.last_contact_at", "status": "lead_status", "stage": "stage",
    "title": "title", "seniority": "seniority_level", "department": "department",
    "industry": "company_industry", "source": "source", "email_status": "email_status",
    "location": "location", "country": "country", "phone": "phone",
    "domain": "company_domain", "website": "company_website", "linkedin": "linkedin_url",
    "created": "created_at", "updated": "updated_at", "classified": "classified_at",
    "business": "business",
}


def hidden_clause() -> Dict[str, Any]:
    """Records no list shows. A lead moved to Vendor > Leads is a company selling
    to us, not a prospect; a superseded record is the same person's old address
    (scripts/merge_moved_people.py); junk is bounced, never replied, never staged
    (scripts/junk_cleanup.py)."""
    return {"transferred_to_vendor_leads": {"$ne": True}, "superseded_by": {"$exists": False},
            "junk": {"$exists": False}}


def apply_search(query: Dict[str, Any], search: Optional[str]) -> None:
    if search:
        query.setdefault("$and", []).append({"$or": [
            {"name": {"$regex": search, "$options": "i"}},
            {"title": {"$regex": search, "$options": "i"}},
            {"industry": {"$regex": search, "$options": "i"}},
            {"company_name": {"$regex": search, "$options": "i"}},
            {"company_domain": {"$regex": search, "$options": "i"}},
            {"email": {"$regex": search, "$options": "i"}},
        ]})


def unit_key(value: Any) -> str:
    """The stored Business unit (any spelling) as sfw | cogentix | bimwave, or "" when not set."""
    key = parse_icp(value)
    return key if key in UNITS else ""


def apply_business(query: Dict[str, Any], unit: Optional[str]) -> None:
    """unit: sfw | cogentix | bimwave | none (not set) | blank (everyone)."""
    if unit == "none":
        query["business"] = {"$nin": [LABEL[k] for k in UNITS]}
    elif unit:
        query["business"] = LABEL[unit]


def apply_lead_status(query: Dict[str, Any], status: Optional[str]) -> None:
    """Match what the Sales > Leads badge shows: a lead nobody has set a status
    on reads as "Nurture" when it sits in basket E, otherwise "Neutral"."""
    if not status:
        return
    unset = {"lead_status": {"$in": [None, ""]}}
    if status == "Nurture":
        query.setdefault("$and", []).extend([unset, {"classification_basket": "E"},
                                              {"company_relationship": {"$ne": "vendor"}}])
    elif status == "Neutral":
        query.setdefault("$and", []).append({"$or": [
            {"lead_status": "Neutral"},
            {"$and": [unset, {"classification_basket": {"$ne": "E"}}]},
            {"$and": [unset, {"company_relationship": "vendor"}]},
        ]})
    else:
        query["lead_status"] = status


def fetch_page(col, query: Dict[str, Any], sort_by: Optional[str], sort_order: Optional[str], page: int, limit: int,
               default_sort: str = "classified_at") -> Tuple[List[dict], int]:
    """(one page of records with _id as text, total matching)."""
    total = col.count_documents(query)
    skip = (page - 1) * limit
    sort_field = SORT_FIELDS.get(sort_by or "")
    if sort_field:
        # Blank values ("", null, missing, "Unknown") sort last in both
        # directions: otherwise A to Z on Company opens on a page of blanks.
        direction = ASCENDING if sort_order == "asc" else DESCENDING
        leads = list(col.aggregate([
            {"$match": query},
            {"$addFields": {"_blank": {"$cond": [
                {"$in": [{"$ifNull": [f"${sort_field}", ""]}, ["", "Unknown"]]}, 1, 0]}}},
            {"$sort": {"_blank": ASCENDING, sort_field: direction, "_id": direction}},
            {"$skip": skip},
            {"$limit": limit},
            {"$project": {"_blank": 0}},
        ], allowDiskUse=True, collation={"locale": "en", "strength": 1}))
    else:
        leads = list(col.find(query).sort([(default_sort, DESCENDING), ("_id", DESCENDING)]).skip(skip).limit(limit))
    for lead in leads:
        lead["_id"] = str(lead["_id"])
    return leads, total
