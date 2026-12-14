"""
The lead routes the screens use: Sales > Leads, Sales > Contacts and the lead
page.
"""

import asyncio
import logging
import os
from datetime import datetime
from typing import Any, Dict, Optional

from dotenv import load_dotenv
from fastapi import APIRouter, Body, Depends, HTTPException, Query

from .models import CompanySize, Department, LeadFilterParams, Persona, Region, SeniorityLevel
from .service import get_enriched_lead_by_id, get_lead_email_body, get_leads, leads_enriched_collection

load_dotenv()

logger = logging.getLogger(__name__)

# Session auth on every /leads/* route.
#
# This router shipped with NO authentication of any kind — the third instance
# of the same defect after finance (TOR-03) and deliverability. It is the worst
# of the three, because /leads is not just readable but destructively writable:
#
#   GET    /leads                     every lead: name, title, company,
#                                     LinkedIn URL, email — publicly readable
#   DELETE /leads/all                 wipe the entire lead database
#   DELETE /leads/ai-database/clear   same, by another name
#   DELETE /leads/by-source/{source}  wipe a whole acquisition source
#   DELETE /leads/{lead_id}           delete any single lead
#
# Verified unauthenticated against production on 2026-09-01: an anonymous
# DELETE /leads/<bogus-id> from the internet reached the handler body and
# returned 400 "Invalid lead ID format" rather than 401.
#
# All 76 frontend call sites already send the session header (the one that
# looked bare uses an AUTH() helper), so gating breaks nothing.
LEADS_AUTH_ENABLED = os.getenv("LEADS_AUTH_ENABLED", "true").lower() in ("1", "true", "yes")
_leads_deps = []
if LEADS_AUTH_ENABLED:
    try:
        from ..session_state import verify_session as _verify_session
    except ImportError:
        from session_state import verify_session as _verify_session
    _leads_deps.append(Depends(_verify_session))
    logger.info("[leads] session auth enabled on /leads/*")
else:
    logger.error(
        "[leads] session auth DISABLED - the entire lead database is publicly "
        "readable AND deletable. Unset LEADS_AUTH_ENABLED to restore the gate."
    )

router = APIRouter(prefix="/leads", tags=["Leads"], dependencies=_leads_deps)


@router.get("")
async def get_leads_endpoint(
    seniority_level: Optional[SeniorityLevel] = None,
    department: Optional[Department] = None,
    persona: Optional[Persona] = None,
    company_size: Optional[CompanySize] = None,
    industry: Optional[str] = None,
    region: Optional[Region] = None,
    min_confidence: Optional[float] = None,
    lead_stage: Optional[str] = None,
    source: Optional[str] = None,
    search: Optional[str] = None,
    fit_tier: Optional[int] = None,
    basket: Optional[str] = None,
    business: Optional[str] = Query(None, pattern="^(sfw|cogentix|bimwave|none|)$", description="Business unit; none = not set"),
    bounce_recovery_status: Optional[str] = None,
    qualified_only: bool = Query(False, description="If true, show only Gmail contacts + outreach-replied leads"),
    lead_status: Optional[str] = Query(None, description="Filter by lead status: Positive, Negative, Neutral"),
    view: Optional[str] = Query(None, pattern="^(leads|contacts|ai_database)$",
                                description="Disjoint record lists: leads | contacts | ai_database"),
    include_stale: bool = Query(False, description="view=leads: also show leads with no mail activity in 60 days"),
    sort_by: Optional[str] = Query(None, description="Table column key to sort on"),
    sort_order: Optional[str] = Query(None, pattern="^(asc|desc)$"),
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200)
):
    """
    GET /leads
    Retrieve enriched leads with filtering and pagination.
    
    Args:
        source: Filter by source (google_search, csv_import, gmail, etc.). 
                Supports comma-separated values for multiple sources.
        qualified_only: When true, restrict results to Gmail contacts and
                        outreach-replied leads (used by the Sales Leads page).
        lead_status: Filter by lead status (Positive, Negative, Neutral).
    """
    filters = LeadFilterParams(
        seniority_level=seniority_level,
        department=department,
        persona=persona,
        company_size=company_size,
        industry=industry,
        region=region,
        min_confidence=min_confidence,
        lead_stage=lead_stage,
        source=source,
        search=search,
        fit_tier=fit_tier,
        basket=basket,
        business=business,
        bounce_recovery_status=bounce_recovery_status,
        qualified_only=qualified_only,
        lead_status=lead_status,
        view=view,
        include_stale=include_stale,
        sort_by=sort_by,
        sort_order=sort_order,
        page=page,
        limit=limit
    )

    leads, total = get_leads(filters)
    
    return {
        "leads": leads,
        "total": total,
        "page": page,
        "limit": limit,
        "pages": (total + limit - 1) // limit
    }


@router.get("/{lead_id}")
async def get_lead_by_id_endpoint(lead_id: str):
    """
    GET /leads/{lead_id}
    Get a single enriched lead by ID with all details.
    """
    lead = get_enriched_lead_by_id(lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    return {"lead": lead}


@router.post("/manual-contact")
async def create_manual_contact(data: dict = Body(...)):
    """
    POST /leads/manual-contact
    A contact added by hand on Sales > Contacts. It goes through ingest_lead
    like every other source (dedupe, leads_raw, leads_enriched) and then gets
    its pipeline stage through the PUT below, which links or creates the Sales
    Account. Never cold-emailed: someone we added by hand is already in touch.

    The Contacts page used to POST to /contacts/ (email_automation.contacts),
    a different collection from the one it lists (leads_enriched), so a new
    contact never appeared and edits/deletes of listed ones failed.
    """
    stage = data.pop("stage", None) or "discovery_call"
    if not (data.get("email") or "").strip():
        raise HTTPException(status_code=400, detail="Email is required")
    out = await _add_manual_contact(data, stage, "contacts_page")
    if out.get("error"):
        raise HTTPException(status_code=400, detail=f"Contact not added: {out['error']}")
    return {"success": True, **out}


_CONTACT_IMPORT_STAGES = {"discovery_call", "presentation", "rfq_pricing", "negotiation", "won",
                          "lost", "onboarding", "project_execution", "payment", "retention"}


_CONTACT_IMPORT_MAX = 2000


async def _add_manual_contact(data: dict, stage: str, source_detail: str) -> dict:
    """One hand-entered or imported contact into leads_enriched at a pipeline
    stage: ingest_lead (dedupe by email, leads_raw, leads_enriched), then the
    stage through update_lead_by_id_endpoint (links or creates the Sales
    Account). cold_outreach_blocked: never a cold-outreach target.
    Returns {"action", "contact", "account_created"} or {"error"}."""
    from leads.canonical_ingestion import ingest_lead

    payload = {**data, "cold_outreach_blocked": True}
    res = await asyncio.to_thread(ingest_lead, payload, "manual", source_detail)
    if not res.get("success") or not res.get("lead_id"):
        return {"error": res.get("error") or res.get("action") or "not saved"}
    extra = {k: v for k, v in data.items() if v not in (None, "") and k != "email"}
    out = await update_lead_by_id_endpoint(res["lead_id"], {**extra, "stage": stage, "cold_outreach_blocked": True})
    return {"action": res.get("action"), "contact": out.get("lead"), "account_created": out.get("account_created")}


@router.post("/import/contacts")
async def import_contacts(data: dict = Body(...)):
    """
    POST /leads/import/contacts  {"contacts": [{email, first_name, ...}], "stage": "discovery_call"}
    Sales > Contacts > Import. Each row goes in like a hand-added contact, so
    imported people appear on the Contacts page. It used to POST to
    /upload-csv/ (email_automation.contacts lists), which the page never shows.
    """
    rows = data.get("contacts") or []
    stage = data.get("stage") or "discovery_call"
    if stage not in _CONTACT_IMPORT_STAGES:
        raise HTTPException(status_code=400, detail=f"Unknown contact stage: {stage}")
    if not isinstance(rows, list) or not rows:
        raise HTTPException(status_code=400, detail="No contacts to import")
    if len(rows) > _CONTACT_IMPORT_MAX:
        raise HTTPException(status_code=400, detail=f"At most {_CONTACT_IMPORT_MAX} contacts per import; split the file")
    counts = {"inserted": 0, "updated": 0, "skipped": 0, "failed": 0, "accounts_created": 0}
    errors = []
    for i, row in enumerate(rows, start=1):
        row = {k: (v.strip() if isinstance(v, str) else v) for k, v in (row or {}).items() if k != "stage"}
        if not row.get("email"):
            counts["skipped"] += 1
            errors.append({"row": i, "error": "no email"})
            continue
        try:
            out = await _add_manual_contact(row, stage, "contacts_import")
        except Exception as e:  # one bad row must not stop the file
            logger.warning("contacts import row %s failed: %s", i, e)
            out = {"error": str(e)[:200]}
        if out.get("error"):
            counts["skipped" if out["error"] in ("unknown_company", "duplicate", "skipped") else "failed"] += 1
            errors.append({"row": i, "email": row.get("email"), "error": out["error"]})
            continue
        counts["inserted" if out.get("action") == "inserted" else "updated"] += 1
        if out.get("account_created"):
            counts["accounts_created"] += 1
    done = counts["inserted"] + counts["updated"]
    return {"success": True, **counts, "total": len(rows), "errors": errors[:200],
            "message": f"{done} of {len(rows)} contacts imported ({counts['inserted']} new, "
                       f"{counts['updated']} already known), {counts['skipped'] + counts['failed']} not imported"}


@router.put("/{lead_id}")
async def update_lead_by_id_endpoint(lead_id: str, data: dict = Body(...)):
    """
    PUT /leads/{lead_id}
    Update an enriched lead by ID. Handles stage changes for pipeline management.
    When moving to contacts (discovery_call+), automatically creates a Sales Account if needed.
    """
    from bson import ObjectId
    from database import get_client
    
    # Contact stages that trigger account creation
    CONTACT_STAGES = ["discovery_call", "presentation", "rfq_pricing", "negotiation", 
                      "won", "lost", "onboarding", "project_execution", "payment", "retention"]
    
    # Validate lead_id
    try:
        obj_id = ObjectId(lead_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid lead ID format")
    
    # Check if lead exists in enriched collection
    existing_lead = leads_enriched_collection.find_one({"_id": obj_id})
    if not existing_lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    
    # Remove _id from update data if present
    if "_id" in data:
        del data["_id"]
    
    # Add updated timestamp
    data["updated_at"] = datetime.utcnow().isoformat()
    
    # Check if we're moving to a contact stage (create account if so)
    new_stage = data.get("stage")
    old_stage = existing_lead.get("stage")
    account_created = None
    
    if new_stage and new_stage in CONTACT_STAGES and old_stage not in CONTACT_STAGES:
        # Moving from leads to contacts - create Sales Account if company doesn't have one
        company_name = existing_lead.get("company_name")
        company_domain = existing_lead.get("company_domain")
        
        if company_name or company_domain:
            mongo_client = get_client()
            accounts_collection = mongo_client["email_automation"]["sales_accounts"]
            
            # Check if account already exists for this company
            account_query = {}
            if company_domain:
                account_query = {"$or": [
                    {"website": {"$regex": company_domain, "$options": "i"}},
                    {"company_name": {"$regex": f"^{company_name}$", "$options": "i"}} if company_name else {}
                ]}
            elif company_name:
                account_query = {"company_name": {"$regex": f"^{company_name}$", "$options": "i"}}
            
            existing_account = accounts_collection.find_one(account_query) if account_query else None
            
            if not existing_account:
                # Create new Sales Account from lead's company data
                account_data = {
                    "account_name": company_name or company_domain,
                    "company_name": company_name,
                    "industry": existing_lead.get("company_industry"),
                    "website": existing_lead.get("company_website") or (f"https://{company_domain}" if company_domain else None),
                    "address": existing_lead.get("company_headquarters"),
                    "status": "prospect",
                    "employee_count": existing_lead.get("company_employee_count"),
                    "employee_count_range": existing_lead.get("company_employee_count_range"),
                    "revenue_range": existing_lead.get("company_revenue_range"),
                    "company_type": existing_lead.get("company_type"),
                    "company_linkedin_url": existing_lead.get("company_linkedin_url"),
                    "created_at": datetime.utcnow(),
                    "updated_at": datetime.utcnow(),
                    "created_from_lead_id": lead_id,
                    "contact_ids": [lead_id]  # Link this contact to the account
                }
                
                result = accounts_collection.insert_one(account_data)
                account_data["_id"] = str(result.inserted_id)
                account_created = account_data
                
                # Store account_id in lead data
                data["account_id"] = str(result.inserted_id)
            else:
                # Link contact to existing account
                account_id = str(existing_account["_id"])
                data["account_id"] = account_id
                
                # Add this contact to the account's contact_ids if not already there
                if lead_id not in existing_account.get("contact_ids", []):
                    accounts_collection.update_one(
                        {"_id": existing_account["_id"]},
                        {"$addToSet": {"contact_ids": lead_id}, "$set": {"updated_at": datetime.utcnow()}}
                    )
    
    # Update the lead
    result = leads_enriched_collection.update_one(
        {"_id": obj_id},
        {"$set": data}
    )
    
    if result.modified_count > 0:
        # Fetch and return updated lead
        updated_lead = get_enriched_lead_by_id(lead_id)
        response = {"success": True, "lead": updated_lead, "message": "Lead updated successfully"}
        if account_created:
            response["account_created"] = account_created
            response["message"] = "Lead updated and Sales Account created successfully"
        return response
    else:
        return {"success": True, "lead": get_enriched_lead_by_id(lead_id), "message": "No changes made"}


@router.post("/{lead_id}/move-to-contacts")
async def move_lead_to_contacts_endpoint(lead_id: str, payload: dict = Body(None)):
    """
    POST /leads/{lead_id}/move-to-contacts
    Moves an enriched lead into the Contacts pipeline by setting its stage.
    Also creates/links a Sales Account when transitioning into contact stages.
    """
    import re
    from bson import ObjectId
    from database import get_client

    CONTACT_STAGES = ["discovery_call", "presentation", "rfq_pricing", "negotiation",
                      "won", "lost", "onboarding", "project_execution", "payment", "retention"]

    # Validate lead_id
    try:
        obj_id = ObjectId(lead_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid lead ID format")

    stage = (payload or {}).get("stage") or "discovery_call"

    existing_lead = leads_enriched_collection.find_one({"_id": obj_id})
    if not existing_lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    old_stage = existing_lead.get("stage")
    account_created = None
    update_data = {
        "stage": stage,
        "updated_at": datetime.utcnow().isoformat(),
    }

    if stage in CONTACT_STAGES and old_stage not in CONTACT_STAGES:
        company_name = existing_lead.get("company_name") or existing_lead.get("companyName")
        company_domain = existing_lead.get("company_domain") or existing_lead.get("companyDomain")

        if company_name or company_domain:
            mongo_client = get_client()
            accounts_collection = mongo_client["email_automation"]["sales_accounts"]

            account_conditions = []
            if company_domain:
                account_conditions.append({"website": {"$regex": re.escape(company_domain), "$options": "i"}})
            if company_name:
                account_conditions.append({"company_name": {"$regex": f"^{re.escape(company_name)}$", "$options": "i"}})

            if len(account_conditions) == 1:
                account_query = account_conditions[0]
            elif len(account_conditions) > 1:
                account_query = {"$or": account_conditions}
            else:
                account_query = None

            existing_account = accounts_collection.find_one(account_query) if account_query else None

            if not existing_account:
                account_data = {
                    "account_name": company_name or company_domain,
                    "company_name": company_name,
                    "industry": existing_lead.get("company_industry") or existing_lead.get("companyIndustry"),
                    "website": existing_lead.get("company_website") or existing_lead.get("companyWebsite") or (f"https://{company_domain}" if company_domain else None),
                    "address": existing_lead.get("company_headquarters") or existing_lead.get("companyHeadquarters"),
                    "status": "prospect",
                    "employee_count": existing_lead.get("company_employee_count") or existing_lead.get("companyEmployeeCount"),
                    "employee_count_range": existing_lead.get("company_employee_count_range") or existing_lead.get("companyEmployeeCountRange"),
                    "revenue_range": existing_lead.get("company_revenue_range") or existing_lead.get("companyRevenueRange"),
                    "company_type": existing_lead.get("company_type") or existing_lead.get("companyType"),
                    "company_linkedin_url": existing_lead.get("company_linkedin_url") or existing_lead.get("companyLinkedinUrl"),
                    "created_at": datetime.utcnow(),
                    "updated_at": datetime.utcnow(),
                    "created_from_lead_id": lead_id,
                    "contact_ids": [lead_id],
                }
                result = accounts_collection.insert_one(account_data)
                account_data["_id"] = str(result.inserted_id)
                account_created = account_data
                update_data["account_id"] = str(result.inserted_id)
            else:
                account_id = str(existing_account["_id"])
                update_data["account_id"] = account_id
                if lead_id not in existing_account.get("contact_ids", []):
                    accounts_collection.update_one(
                        {"_id": existing_account["_id"]},
                        {"$addToSet": {"contact_ids": lead_id}, "$set": {"updated_at": datetime.utcnow()}},
                    )

    leads_enriched_collection.update_one({"_id": obj_id}, {"$set": update_data})
    updated = get_enriched_lead_by_id(lead_id)
    response = {"success": True, "lead": updated, "message": "Lead moved to Contacts successfully"}
    if account_created:
        response["account_created"] = account_created
        response["message"] = "Lead moved to Contacts and Sales Account created successfully"
    return response


@router.delete("/{lead_id}")
async def delete_lead_by_id_endpoint(lead_id: str):
    """
    DELETE /leads/{lead_id}
    Delete an enriched lead by ID.
    """
    from bson import ObjectId
    
    # Validate lead_id
    try:
        obj_id = ObjectId(lead_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid lead ID format")
    
    # Check if lead exists
    existing_lead = leads_enriched_collection.find_one({"_id": obj_id})
    if not existing_lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    
    # Delete the lead
    result = leads_enriched_collection.delete_one({"_id": obj_id})
    
    if result.deleted_count > 0:
        return {"success": True, "message": "Lead deleted successfully"}
    else:
        raise HTTPException(status_code=500, detail="Failed to delete lead")


@router.get("/enriched/{lead_id}")
async def get_enriched_lead_endpoint(lead_id: str):
    """
    GET /leads/enriched/{lead_id}
    Get a single enriched lead by ID with all details.
    """
    lead = get_enriched_lead_by_id(lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    return {"lead": lead}


@router.get("/enriched/{lead_id}/emails/{email_id}")
async def get_enriched_lead_email_endpoint(lead_id: str, email_id: str):
    """
    GET /leads/enriched/{lead_id}/emails/{email_id}
    Body of one email in this lead's conversation, for the lead page viewer.
    """
    lead = get_enriched_lead_by_id(lead_id, include_emails=False)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    email = get_lead_email_body(lead.get("email"), email_id)
    if not email:
        raise HTTPException(status_code=404, detail="Email not found for this lead")
    return {"email": email}


ICP_CHOICE_TYPE = {"A": "mr_agency", "B": "brand", "C": "aec", "E": "other", "vendor": "other"}


@router.patch("/{lead_id}/icp")
async def update_lead_icp_endpoint(lead_id: str, data: dict = Body(...)):
    """
    PATCH /leads/{lead_id}/icp  {"segment": "A" | "B" | "C" | "E" | "vendor"}

    A person corrects the ICP. It is the COMPANY's ICP, so every lead at the
    company moves with it, and it is stored as a manual company type that the
    automatic lookup never replaces. "vendor" records the company as our vendor
    (never cold-mailed) and moves its people to Vendor > Leads.
    """
    from bson import ObjectId
    from . import company_fit

    segment = data.get("segment")
    if segment not in ICP_CHOICE_TYPE:
        raise HTTPException(status_code=400, detail=f"segment must be one of: {', '.join(ICP_CHOICE_TYPE)}")
    try:
        obj_id = ObjectId(lead_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid lead ID format")
    lead = leads_enriched_collection.find_one(
        {"_id": obj_id}, {"company_name": 1, "company": 1, "company_domain": 1, "email": 1})
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    name = (lead.get("company_name") or lead.get("company") or "").strip()
    domain = company_fit.normalise_domain(lead.get("company_domain") or "")
    if not domain and "@" in (lead.get("email") or ""):
        d = company_fit.normalise_domain(lead["email"].rsplit("@", 1)[1])
        domain = "" if d in company_fit._WEBMAIL else d
    if not name and not domain:
        raise HTTPException(status_code=400, detail="Lead has no company name or domain to set the ICP on")

    rel = company_fit.set_relationship(name, domain, "vendor" if segment == "vendor" else None)
    result = company_fit.set_type(name, domain, ICP_CHOICE_TYPE[segment], source="manual",
                                  evidence=f"ICP set to {segment} by a person on lead {lead_id}")
    moved = 0
    if segment == "vendor":
        # vendors live in the Vendor module, not Sales > Leads
        from .vendor_module import move_company_leads
        moved = move_company_leads(leads_enriched_collection.database, name, domain)
    # the ICP column is what the check before a cold mail reads, so it moves with the company
    from .icp_check import NO_FIT, icp_label
    ids = [d["_id"] for d in leads_enriched_collection.find(
        {"$or": company_fit._company_ors(name, domain) + [{"_id": obj_id}]}, {"_id": 1})]
    icp = {"A": "sfw", "B": "cogentix", "C": "bimwave", "E": NO_FIT}.get(segment)
    if icp:
        leads_enriched_collection.update_many({"_id": {"$in": ids}}, {"$set": {
            "business": icp_label(icp), "business_how": "set by a person", "business_by": "lead page",
            "business_at": datetime.utcnow()}})
    return {"success": True, "segment": segment, "company": name or domain,
            "relationship": rel, "leads_updated": result.get("rebasketed", 0),
            "moved_to_vendor_leads": moved}


@router.patch("/{lead_id}/status")
async def update_lead_status_endpoint(lead_id: str, data: dict = Body(...)):
    """
    PATCH /leads/{lead_id}/status
    Update the lead_status field (Positive / Negative / Neutral / Needs Human).
    Negative leads are excluded from all outreach communications.

    A status set here is a human decision: reply triage never overwrites it.
    Positive starts (or resumes) the nurture track; Negative stops it.
    """
    from bson import ObjectId

    VALID_STATUSES = {"Positive", "Negative", "Neutral", "Needs Human"}
    new_status = data.get("lead_status")
    if new_status not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail=f"lead_status must be one of: {', '.join(sorted(VALID_STATUSES))}")

    try:
        obj_id = ObjectId(lead_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid lead ID format")

    result = leads_enriched_collection.update_one(
        {"_id": obj_id},
        {"$set": {"lead_status": new_status, "lead_status_source": "human",
                  "needs_human_review": new_status == "Needs Human",
                  "updated_at": datetime.utcnow().isoformat()}},
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Lead not found")

    nurture = None
    try:
        from sales import nurture as _nurture
        if new_status == "Positive":
            nurture = "resumed" if _nurture.resume_nurture(lead_id) else (
                "started" if _nurture.start_nurture(lead_id, started_by="human") else None)
        elif new_status == "Negative":
            nurture = "stopped" if _nurture.stop_nurture(lead_id, "marked Negative by a person") else None
    except Exception as e:
        logger.warning(f"nurture hook failed for lead {lead_id}: {e}")

    return {"success": True, "lead_id": lead_id, "lead_status": new_status, "nurture": nurture}


@router.put("/enriched/{lead_id}")
async def update_enriched_lead_endpoint(lead_id: str, data: dict = Body(...)):
    """
    PUT /leads/enriched/{lead_id}
    Update an enriched lead by ID.
    """
    from bson import ObjectId
    
    # Validate lead_id
    try:
        obj_id = ObjectId(lead_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid lead ID format")
    
    # Check if lead exists
    existing_lead = leads_enriched_collection.find_one({"_id": obj_id})
    if not existing_lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    
    # Remove _id from update data if present
    if "_id" in data:
        del data["_id"]
    
    # Add updated timestamp
    data["updated_at"] = datetime.utcnow().isoformat()
    
    # Update the lead
    result = leads_enriched_collection.update_one(
        {"_id": obj_id},
        {"$set": data}
    )
    
    if result.modified_count > 0:
        # Fetch and return updated lead
        updated_lead = get_enriched_lead_by_id(lead_id)
        return {"success": True, "lead": updated_lead, "message": "Lead updated successfully"}
    else:
        return {"success": True, "lead": get_enriched_lead_by_id(lead_id), "message": "No changes made"}


@router.post("/import/from-rfqs")
async def import_leads_from_rfqs():
    """
    POST /leads/import/from-rfqs
    Scans email_automation.rfqs for unique contacts and creates leads.
    For each unique email found in RFQs it records:
      - name, email, company (from the RFQ)
      - rfq_ids: list of linked RFQ IDs
      - last_email_date: last inbound/outbound email timestamp (from torpedo_gmail)
      - conversation_summary: latest RFQ subject/description as AI summary placeholder
    Returns import stats.
    """
    from database import get_client
    from .canonical_ingestion import ingest_lead
    rfqs = get_client()["email_automation"]["rfqs"]
    mail = get_client()["torpedo_gmail"]["email_metadata"]

    # 1. Aggregate unique contacts from RFQs
    pipeline = [
        {"$match": {"contact_email": {"$exists": True, "$ne": None, "$ne": ""}}},
        {"$group": {
            "_id": {"$toLower": "$contact_email"},
            "name": {"$first": "$contact_name"},
            "company": {"$first": "$company_name"},
            "rfq_ids": {"$push": {"$ifNull": ["$rfq_id", {"$toString": "$_id"}]}},
            "latest_subject": {"$last": "$subject"},
            "latest_description": {"$last": "$description"},
            "latest_date": {"$max": "$created_at"},
        }},
        {"$limit": 2000},
    ]
    rfq_contacts = list(rfqs.aggregate(pipeline))

    # 2. Build email → last_email_date map from torpedo_gmail
    all_emails = [c["_id"] for c in rfq_contacts if c["_id"]]
    email_dates: Dict[str, Any] = {}
    if all_emails:
        gmail_pipeline = [
            {"$match": {"from_email": {"$in": all_emails}}},
            {"$group": {
                "_id": "$from_email",
                "last_date": {"$max": "$date"},
            }},
        ]
        for row in mail.aggregate(gmail_pipeline):
            email_dates[row["_id"]] = row["last_date"]

    # 3. Ingest each unique contact
    inserted = 0
    updated = 0
    skipped = 0
    errors = 0

    for contact in rfq_contacts:
        email = contact["_id"]
        if not email or "@" not in email:
            skipped += 1
            continue

        last_date = email_dates.get(email) or contact.get("latest_date")
        days_since: Optional[int] = None
        if last_date:
            try:
                if isinstance(last_date, str):
                    from dateutil import parser as _dateparser
                    last_date = _dateparser.parse(last_date)
                delta = datetime.utcnow() - last_date.replace(tzinfo=None) if hasattr(last_date, "replace") else None
                if delta:
                    days_since = delta.days
            except Exception:
                pass

        lead_payload = {
            "email": email,
            "name": contact.get("name") or "",
            "company": contact.get("company") or "",
            "company_name": contact.get("company") or "",
            "source": "rfq",
            "source_detail": "import_from_rfqs",
            "rfq_ids": contact.get("rfq_ids", [])[:20],
            "last_email_date": last_date.isoformat() if hasattr(last_date, "isoformat") else str(last_date) if last_date else None,
            "days_since_last_contact": days_since,
            "conversation_summary": contact.get("latest_subject") or contact.get("latest_description") or "",
        }

        try:
            result = ingest_lead(
                payload=lead_payload,
                source="rfq",
                source_detail="import_from_rfqs",
            )
            if result["success"]:
                if result["action"] == "inserted":
                    inserted += 1
                else:
                    updated += 1
            else:
                skipped += 1
        except Exception:
            errors += 1

    return {
        "success": True,
        "total_rfq_contacts": len(rfq_contacts),
        "inserted": inserted,
        "updated": updated,
        "skipped": skipped,
        "errors": errors,
    }
