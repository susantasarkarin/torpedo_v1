"""
CANONICAL LEAD INGESTION MODULE
================================
Single entry point for ALL lead sources.
Every lead from Gmail, CSV, or Web Search MUST pass through ingest_lead().

NO EXCEPTIONS. NO BYPASSES.
"""

import re
import logging
from datetime import datetime
from typing import Optional, Dict, Any, Tuple, List
from bson import ObjectId
from pymongo import ASCENDING, UpdateOne
from pymongo.errors import DuplicateKeyError, BulkWriteError
from dotenv import load_dotenv


load_dotenv()
logger = logging.getLogger(__name__)

# Database handles come from backend/db.py (shared pool, no own client).
from db import legacy
_db = legacy()
leads_raw = _db['leads_raw']
leads_enriched = _db['leads_enriched']  # Also update enriched collection for full display
ingestion_log = _db['ingestion_log']

# Ensure unique index on email (THE deduplication key for email-based leads)
try:
    leads_raw.create_index([("email", ASCENDING)], unique=True, sparse=True)
    logger.info("Unique index on email created/verified")
except Exception as e:
    logger.warning(f"Could not create email index: {e}")

# Ensure unique index on linkedin_url for leads without email (sparse to allow NULLs)
try:
    leads_raw.create_index([("linkedin_url", ASCENDING)], unique=True, sparse=True)
    logger.info("Unique index on linkedin_url created/verified")
except Exception as e:
    logger.warning(f"Could not create linkedin_url index: {e}")


def log_ingestion_event(email: str, source: str, action: str, lead_id: str = None, error: str = None):
    """Log ingestion events for monitoring and debugging."""
    try:
        ingestion_log.insert_one({
            'email': email,
            'source': source,
            'action': action,  # 'inserted', 'updated', 'skipped', 'error'
            'lead_id': lead_id,
            'error': error,
            'timestamp': datetime.utcnow()
        })
    except Exception as e:
        logger.warning(f"Could not log ingestion event: {e}")


# =============================================================================
# CANONICAL LEAD SCHEMA
# =============================================================================

REQUIRED_FIELDS = {'email'}
ENRICHMENT_REQUIRED_FIELDS = {'first_name', 'company'}  # If missing, trigger enrichment

VALID_SOURCES = {'gmail', 'websearch', 'csv', 'website_form', 'manual'}   # website_form: contact forms on the company sites (web_tracking/leads.py); manual: added on Sales > Contacts (leads/router.py create_manual_contact)
VALID_CLASSIFICATIONS = {'client', 'vendor', 'irrelevant', 'unknown', 'pending'}
VALID_BRACKETS = {'lead', 'contact', 'account'}
UNKNOWN_COMPANY_VALUES = {'unknown', 'n/a', 'na', '-', '--', 'not available', 'none'}


def is_unknown_company(value: Any) -> bool:
    """Return True when company value is a placeholder like 'unknown' or empty."""
    if value is None:
        return True
    v = str(value).strip().lower()
    return v in UNKNOWN_COMPANY_VALUES or v == ''


def determine_lead_bracket(lead_data: Dict[str, Any]) -> str:
    """
    Categorize a lead into a bracket based on data completeness.
    
    Rules:
    - 'contact': Has first_name + company + title/position (fully developed person record)
    - 'account': Has company data but no individual person details (company-level record)
    - 'lead': Everything else (raw/minimal entries needing enrichment)
    
    Returns: 'lead', 'contact', or 'account'
    """
    has_first_name = bool(lead_data.get('first_name'))
    has_last_name = bool(lead_data.get('last_name'))
    has_company = bool(lead_data.get('company') or lead_data.get('company_name'))
    has_title = bool(lead_data.get('title'))
    has_email = bool(lead_data.get('email'))
    has_linkedin = bool(lead_data.get('linkedin_url'))
    
    # Contact: person with enough identity data
    # Need at least name + company, or name + title, or name + linkedin
    if has_first_name and (has_company or has_title or has_linkedin):
        return 'contact'
    
    # Account: has company data but no person details
    if has_company and not has_first_name and not has_email:
        return 'account'
    
    # Default: lead (raw entry needing development)
    return 'lead'


def normalize_email(email: str) -> Optional[str]:
    """
    Normalize email: lowercase, trim, validate format.
    Returns None if invalid.
    """
    if not email:
        return None
    
    email = email.lower().strip()
    
    # Basic email validation
    if not re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', email):
        return None
    
    return email


def normalize_payload(payload: Dict[str, Any], source: str, source_detail: str, icp_segment: Optional[str] = None) -> Dict[str, Any]:
    """
    Normalize incoming payload to canonical schema.
    Email is optional when linkedin_url is present (e.g. web/LinkedIn search leads).
    icp_segment: optional ICP slug (e.g. 'bimwave') to tag this lead at ingestion time.
    """
    email = normalize_email(payload.get('email', ''))
    linkedin_url = (payload.get('linkedin_url') or payload.get('linkedin') or '').strip() or None

    if not email and not linkedin_url:
        raise ValueError("Lead must have at least one identifier: email or linkedin_url")

    # Extract and clean name fields
    first_name = (payload.get('first_name') or '').strip() or None
    last_name = (payload.get('last_name') or '').strip() or None
    
    # If we have a full name but not first/last, try to split
    if not first_name and payload.get('name'):
        name = payload.get('name', '').strip()
        parts = name.split(' ', 1)
        first_name = parts[0] if parts else None
        last_name = parts[1] if len(parts) > 1 else None
    
    now = datetime.utcnow()
    company_raw = (payload.get('company') or payload.get('company_name') or '').strip()
    company_clean = None if is_unknown_company(company_raw) else company_raw

    return {
        'email': email,
        'first_name': first_name,
        'last_name': last_name,
        'name': payload.get('name', '').strip() or f"{first_name or ''} {last_name or ''}".strip() or None,
        'company': company_clean,
        'company_domain': (payload.get('company_domain') or '').strip() or None,
        'title': (payload.get('title') or payload.get('job_title') or '').strip() or None,
        'phone': (payload.get('phone') or '').strip() or None,
        'linkedin_url': linkedin_url,
        'location': (payload.get('location') or '').strip() or None,
        'source': source if source in VALID_SOURCES else 'unknown',
        'source_detail': source_detail,
        'classification': 'pending',
        'classification_confidence': 0.0,
        'classification_status': 'AwaitingEnrichment',  # Gate: classifier only runs after enrichment
        'classification_attempts': 0,
        'enrichment_status': 'needed',  # Triggers the enrichment job immediately
        'lead_bracket': 'lead',  # Will be recalculated after enrichment
        'icp_segment': icp_segment or None,
        # an ICP passed in here comes from the search job that found the lead
        # (import_leads(icp_segment=...) is only called by search jobs)
        'icp_source': 'search' if icp_segment else None,
        'stage': 'already_contacted' if source == 'gmail' else None,
        # Email content fields (from mail_pool_extractor)
        'subject': (payload.get('subject') or '').strip() or None,
        # inbound correspondents (website enquiries) are never cold-outreach targets (_auto_enroll_in_outreach)
        'cold_outreach_blocked': True if payload.get('cold_outreach_blocked') else None,
        'notes': (payload.get('notes') or '').strip() or None,
        'created_at': now,
        'updated_at': now,
    }


def needs_enrichment(lead: Dict[str, Any]) -> bool:
    """
    Check if lead needs enrichment.
    Returns True if any enrichment-required field is missing.
    """
    for field in ENRICHMENT_REQUIRED_FIELDS:
        if not lead.get(field):
            return True
    return False


def deduplicate_and_merge(existing: Dict[str, Any], new_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Merge new data into existing lead.
    Rule: Never overwrite non-null with null.
    """
    merged = existing.copy()
    
    for key, new_val in new_data.items():
        if key in ('_id', 'created_at'):
            continue  # Never overwrite these
        
        if key == 'updated_at':
            merged[key] = new_val
            continue
        
        existing_val = merged.get(key)
        
        # Only update if new value is non-null AND (existing is null OR key is 'source_detail')
        if new_val is not None and (existing_val is None or key == 'source_detail'):
            merged[key] = new_val
    
    return merged


# =============================================================================
# SYNC TO LEADS_ENRICHED (For frontend display)
# =============================================================================

_SEGMENT_BY_ROLE = {"Client": "client", "Vendor": "vendor", "Both (Client & Vendor)": "both", "Internal / Test": "internal"}
_ROLE_CACHE: Dict[str, Any] = {"at": 0.0, "map": {}}


def company_role(domain: str) -> Optional[str]:
    """The owner-reviewed role of a company domain (email_automation.company_roles,
    loaded 2026-12-03 from the owner's file: Client / Vendor / Both (Client & Vendor)
    / Internal / Test), or None. Cached for 10 minutes."""
    import time
    domain = (domain or "").strip().lower().lstrip("@")
    if not domain:
        return None
    if time.time() - _ROLE_CACHE["at"] > 600:
        try:
            from db import legacy
            _ROLE_CACHE["map"] = {d["domain"]: d.get("segment") for d in
                                  legacy()["company_roles"].find({}, {"domain": 1, "segment": 1}) if d.get("domain")}
            _ROLE_CACHE["at"] = time.time()
        except Exception as e:
            logger.warning("company_roles lookup failed: %s", e)
    return _ROLE_CACHE["map"].get(domain)


def _apply_company_role(normalized: Dict[str, Any]) -> None:
    """A person at a company the owner marked Client / Vendor / Both / Internal is
    labelled and never a cold-outreach target (enrollment honours
    cold_outreach_blocked)."""
    email = normalized.get("email") or ""
    domain = email.split("@", 1)[1] if "@" in email else (normalized.get("company_domain") or "")
    role = company_role(domain)
    if role and role in _SEGMENT_BY_ROLE:
        normalized["cold_outreach_blocked"] = True
        normalized["owner_segment"] = role
        normalized["segment"] = _SEGMENT_BY_ROLE[role]
        normalized["segment_how"] = "company_roles"


def _build_enriched_doc(lead_data: Dict[str, Any], raw_lead_id: str) -> Dict[str, Any]:
    """Build the leads_enriched upsert document (shared by sync_to_enriched
    and the bulk ingestion fast path). None values stripped; includes the
    rule-based ICP basket fields."""
    if True:  # indentation kept aligned with original body for a clean diff
        # Clean "Unknown" placeholders left by AI classifier
        _last = (lead_data.get('last_name') or '').strip()
        if _last.lower() == 'unknown':
            _last = ''
        _first = (lead_data.get('first_name') or '').strip()
        _name_raw = (lead_data.get('name') or '').strip()
        if _name_raw.lower().endswith(' unknown'):
            _name_raw = _name_raw[:-8].strip()
        _clean_name = _name_raw or f"{_first} {_last}".strip() or None
        _clean_title = lead_data.get('title')
        if _clean_title and _clean_title.strip().lower() == 'unknown':
            _clean_title = None

        # Build enriched lead document
        enriched_doc = {
            'raw_lead_id': raw_lead_id,
            'icp_segment': lead_data.get('icp_segment'),
            'icp_source': lead_data.get('icp_source'),
            # Personal Info
            'name': _clean_name,
            'first_name': _first or None,
            'last_name': _last or None,
            'email': lead_data.get('email'),
            'email_status': lead_data.get('email_status', 'Unknown'),
            'email_source': lead_data.get('email_source'),
            # Gates outreach_qualification.check_email — below 0.5 an email is
            # treated as an unconfirmed guess regardless of email_status.
            # Dropped silently before this field existed, so nothing here
            # blocked a guess produced by _discover_and_apply_email_pattern.
            'email_pattern_confidence': lead_data.get('email_pattern_confidence'),
            'title': _clean_title,
            'linkedin_url': lead_data.get('linkedin_url'),
            'location': lead_data.get('location') or lead_data.get('inferred_location'),
            # Metadata
            'added_on': lead_data.get('created_at') or datetime.utcnow(),
            'source': lead_data.get('source'),
            'snippet': lead_data.get('source_detail'),
            'stage': lead_data.get('stage'),
            # AI Classification
            'seniority_level': lead_data.get('seniority_level'),
            'buying_role': lead_data.get('buying_role'),
            'department': lead_data.get('department'),
            'persona': lead_data.get('persona'),
            'gender': lead_data.get('gender'),
            'company_size': lead_data.get('company_size'),
            'region': lead_data.get('region'),
            'confidence_score': lead_data.get('confidence_score', 0.0),
            # Company Info
            'company_name': lead_data.get('company_name') or lead_data.get('company'),
            'company_domain': lead_data.get('company_domain'),
            'company_website': lead_data.get('company_website'),
            'company_employee_count': lead_data.get('company_employee_count'),
            'company_employee_count_range': lead_data.get('company_employee_count_range'),
            'company_founded': lead_data.get('company_founded'),
            'company_industry': lead_data.get('company_industry'),
            'company_type': lead_data.get('company_type'),
            'company_headquarters': lead_data.get('company_headquarters'),
            'company_revenue_range': lead_data.get('company_revenue_range'),
            'company_linkedin_url': lead_data.get('company_linkedin_url'),
            # Timestamps
            'classified_at': lead_data.get('classified_at') or datetime.utcnow(),
            'updated_at': datetime.utcnow(),
            # Lead bracket categorization
            'lead_bracket': lead_data.get('lead_bracket', 'lead'),
            # Email content context
            'subject': lead_data.get('subject'),  # Source email subject line
            'notes': lead_data.get('notes'),  # Source email body (first 2000 chars)
        }
        
        # Remove None values to avoid overwriting with nulls
        enriched_doc = {k: v for k, v in enriched_doc.items() if v is not None}

        # The company's type, when known, decides the basket; an unknown
        # company is queued for a LinkedIn lookup (leads/company_fit.py).
        basket_input = dict(lead_data)
        try:
            from leads.company_fit import lookup as _company_lookup
            _ct = _company_lookup(enriched_doc.get('company_name') or '',
                                  enriched_doc.get('company_domain') or '',
                                  mailable=bool(lead_data.get('email')))
            if _ct and _ct.get('type'):
                basket_input['company_icp_type'] = _ct['type']
                enriched_doc['company_icp_type'] = _ct['type']
        except Exception as _ct_err:
            logger.debug(f"company type lookup skipped: {_ct_err}")

        # Merge ICP basket classification (rule-based, no AI needed)
        enriched_doc.update(compute_icp_basket(basket_input))

        return enriched_doc


def sync_to_enriched(lead_data: Dict[str, Any], raw_lead_id: str) -> Optional[str]:
    """
    Sync a classified lead to leads_enriched collection.
    This is required because the frontend reads from leads_enriched.
    Uses email as primary dedup key; falls back to linkedin_url for no-email leads.

    Returns the enriched lead ID if successful, None otherwise.
    """
    try:
        # Determine dedup key: prefer email, fall back to linkedin_url
        _email = lead_data.get('email')
        _linkedin = lead_data.get('linkedin_url')
        if not _email and not _linkedin:
            logger.warning("sync_to_enriched: lead has neither email nor linkedin_url - skipping")
            return None

        enriched_doc = _build_enriched_doc(lead_data, raw_lead_id)
        # Owner-reviewed company role (see _apply_company_role); only when set,
        # so an update never wipes a label or block already on the record.
        for _k in ("segment", "segment_how", "owner_segment", "cold_outreach_blocked"):
            if lead_data.get(_k):
                enriched_doc[_k] = lead_data[_k]

        # Upsert key: email (primary) or linkedin_url (fallback for no-email leads).
        # IMPORTANT: When a lead was originally stored by linkedin_url (no email) and
        # now has an email after enrichment, we must find the existing record first to
        # avoid creating duplicates. Try linkedin_url first when both are present.
        existing_by_linkedin = None
        if _email and _linkedin:
            existing_by_linkedin = leads_enriched.find_one({'linkedin_url': _linkedin}, {'_id': 1})

        if existing_by_linkedin:
            # Update the existing linkedin-keyed record with the new email
            dedup_filter = {'_id': existing_by_linkedin['_id']}
        elif _email:
            dedup_filter = {'email': _email}
        else:
            dedup_filter = {'linkedin_url': _linkedin}

        result = leads_enriched.update_one(
            dedup_filter,
            {'$set': enriched_doc, '$setOnInsert': {'created_at': datetime.utcnow()}},
            upsert=True
        )

        # Get the enriched lead ID
        if result.upserted_id:
            return str(result.upserted_id)
        else:
            existing = leads_enriched.find_one(dedup_filter)
            if existing:
                return str(existing['_id'])

        return None

    except Exception as e:
        logger.error(f"Failed to sync to leads_enriched: {e}")
        return None



def compute_icp_basket(lead: Dict[str, Any]) -> Dict[str, Any]:
    """
    Rule-based 5-basket ICP classification.
    Primary: uses existing icp_segment field (set by enrichment pipeline).
    Fallback: keyword/industry scoring.
    Returns dict with basket/tier/persona fields ready for $set.
    """
    import re as _re

    def _n(v):
        return (v or "").lower().strip()

    title        = _n(lead.get("title"))
    dept         = _n(lead.get("department"))
    seniority    = _n(lead.get("seniority_level"))
    # persona/buying_role: check multiple fields
    buying_role  = _n(
        lead.get("buying_role") or lead.get("persona") or ""
    )
    industry     = _n(lead.get("company_industry") or lead.get("industry") or "")
    revenue_raw  = _n(lead.get("company_revenue_range") or "")
    existing_seg = _n(lead.get("icp_segment") or "")
    full_text    = " ".join([
        title, dept, industry,
        _n(lead.get("company") or lead.get("company_name") or ""),
    ])

    def _revenue_gte(rev, min_m):
        nums = _re.findall(r"\d+", rev.replace(",", ""))
        if not nums:
            return False
        low = int(nums[0])
        if "billion" in rev:
            low *= 1000
        return low >= min_m

    # "C-Level" is how the data actually arrives — include it alongside c-suite
    HIGH_TITLES = {
        "vp", "vice president", "c-suite", "c-level", "ceo", "cto", "cfo", "coo",
        "cmo", "cro", "chro", "cio", "cpo", "director", "svp", "evp",
        "president", "owner", "founder", "co-founder", "partner",
        "managing director", "md", "head of", "head,",
    }
    MID_TITLES = {"manager", "senior", "principal", "lead", "specialist"}

    def _is_high():
        combined = title + " " + seniority
        return any(t in combined for t in HIGH_TITLES)

    def _is_mid():
        combined = title + " " + seniority
        return any(t in combined for t in MID_TITLES)

    def _is_dm():
        # Check buying_role AND persona field (data stores "Decision Maker")
        combined = buying_role + " " + _n(lead.get("persona") or "")
        return any(k in combined for k in (
            "decision maker", "economic buyer", "decision", "influencer", "champion"
        ))

    # â”€â”€ PRIMARY PATH: use existing icp_segment if present â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    SEG_TO_BASKET = {
        "survey_fieldwork": ("A", "Survey Fieldwork", ["survey_fieldwork"]),
        "cogentix":         ("B", "Cogentix Research", ["cogentix"]),
        "bimwave":          ("C", "BIMwave", ["bimwave"]),
        "dual_fit":         ("D", "Dual Fit: SFW + Cogentix", ["survey_fieldwork", "cogentix"]),
    }
    # The COMPANY decides (leads/company_fit.py). A search job's ICP tag
    # (icp_source "search") only says which search found the person -- an
    # Ipsos researcher turned up by the BIMwave search was basket C and got
    # BIM pitches -- so it is a hint below, never the answer.
    company_type = _n(lead.get("company_icp_type"))
    seg_from_search = _n(lead.get("icp_source")) == "search"
    TYPE_TO_BASKET = {
        "mr_agency": ("A", "Survey Fieldwork", ["survey_fieldwork"]),
        "brand":     ("B", "Cogentix Research", ["cogentix"]),
        "aec":       ("C", "BIMwave", ["bimwave"]),
        "other":     ("E", "Nurture / Unqualified", ["nurture"]),
    }
    if company_type in TYPE_TO_BASKET:
        basket_code, basket_name, icp_tags = TYPE_TO_BASKET[company_type]
    elif existing_seg and existing_seg in SEG_TO_BASKET and not seg_from_search:
        basket_code, basket_name, icp_tags = SEG_TO_BASKET[existing_seg]
    else:
        # â”€â”€ FALLBACK: keyword scoring â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
        MR_IND   = ["market research", "research agency", "consumer insights",
                    "data collection", "panel services", "fieldwork", "survey research"]
        MR_DEPT  = ["research", "insights", "field services", "sampling"]
        MR_KW    = ["panel", "fieldwork", "survey", "cati", "cawi", "tracker",
                    "quantitative", "sample", "respondent", "omnibus"]

        BRAND_IND  = ["fmcg", "consumer goods", "retail", "healthcare", "pharma",
                      "media", "advertising", "marketing and advertising",
                      "financial services", "brand consulting", "cpg",
                      "insurance", "telecom", "food & beverage", "beverage",
                      "beauty", "personal care", "apparel", "consumer electronics"]
        BRAND_DEPT = ["marketing", "brand", "consumer insights", "strategy",
                      "product", "growth", "communications"]
        BRAND_KW   = ["brand health", "ad effectiveness", "concept testing", "nps",
                      "brand tracking", "brand equity", "awareness", "purchase intent"]

        AEC_IND  = ["architecture", "construction", "engineering", "real estate",
                    "interior design", "infrastructure", "bim"]
        AEC_DEPT = ["architecture", "engineering", "project management",
                    "construction", "design", "bim"]
        AEC_KW   = ["revit", "bim", "ifc", "aec", "autocad", "navisworks",
                    "civil engineering", "structural", "mechanical engineering"]

        def _match_ind(ind_val, kw_list):
            """Bidirectional match: keyword in industry OR industry in keyword.

            Both sides must be substantial. `"" in kw` is always True in
            Python, so an empty industry used to match every keyword in every
            list — a lead with no industry scored the full +4 on ALL THREE
            ICPs at once, tied, and fell to whichever came first in the
            tie-break. That is the entire explanation for basket D: 99.8% of
            the 11.3K "Dual Fit" leads have no industry and no department, so
            "fits survey-fieldwork AND brand" only ever meant "we know nothing
            about this person". With this guard they score 0 and land in E,
            which is what unqualified is for.
            """
            ind_val = (ind_val or "").strip()
            if len(ind_val) < 4:
                return False
            return any((kw in ind_val or ind_val in kw) for kw in kw_list if len(kw) >= 4)

        def _score_sfw():
            s = 0
            if _match_ind(industry, MR_IND):          s += 4
            if any(k in full_text for k in MR_KW):    s += 2
            if any(d in dept for d in MR_DEPT):        s += 3
            return s

        def _score_brand():
            s = 0
            if _match_ind(industry, BRAND_IND):        s += 4
            if any(k in full_text for k in BRAND_KW):  s += 2
            if any(d in dept for d in BRAND_DEPT):     s += 3
            return s

        def _score_aec():
            s = 0
            if _match_ind(industry, AEC_IND):          s += 4
            if any(k in full_text for k in AEC_KW):    s += 2
            if any(d in dept for d in AEC_DEPT):       s += 3
            return s

        THRESHOLD = 4
        sfw_s   = _score_sfw()
        brand_s = _score_brand()
        aec_s   = _score_aec()
        # the search hint counts, but alone never clears THRESHOLD
        if seg_from_search:
            if existing_seg in ("survey_fieldwork", "sfw"):
                sfw_s += 2
            elif existing_seg == "cogentix":
                brand_s += 2
            elif existing_seg == "bimwave":
                aec_s += 2

        # ── ONE PERSON, ONE ICP, ONE BASKET ──────────────────────────────
        # This used to emit basket D ("Dual Fit") whenever a lead cleared the
        # threshold for BOTH survey-fieldwork and brand. That is not a rare
        # edge case here: the two keyword sets overlap structurally (e.g.
        # "consumer insights" is an MR industry AND a brand department, and
        # _match_ind matches bidirectionally), so D became 11,291 of 20,639
        # classified leads — 55%. A "dual fit" that describes the majority of
        # the database is not a classification, it is a tie nobody resolved.
        #
        # Now: score all three and take the single best. A person belongs to
        # one ICP and receives from one brand.
        #
        # A tie between two ICPs that BOTH clear the threshold is not something
        # to break by list order — picking one at random-but-deterministic is
        # how a dry run proposed moving 10,790 leads into BIMwave on the
        # strength of no evidence at all. If the scoring genuinely cannot
        # separate two ICPs, the honest answer is that this lead is not
        # classified, so it goes to Nurture where a human or better data can
        # resolve it. Ties below the threshold were never qualified anyway.
        scores = [("C", aec_s, "BIMwave", ["bimwave"]),
                  ("A", sfw_s, "Survey Fieldwork", ["survey_fieldwork"]),
                  ("B", brand_s, "Cogentix Research", ["cogentix"])]
        best_score = max(s[1] for s in scores)
        winners = [s for s in scores if s[1] == best_score]

        if best_score < THRESHOLD or len(winners) > 1:
            basket_code, basket_name, icp_tags = "E", "Nurture / Unqualified", ["nurture"]
        else:
            basket_code, _, basket_name, icp_tags = winners[0]

    # â”€â”€ FIT TIER: seniority + persona signals â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    high = _is_high()
    dm   = _is_dm()

    if high and dm and _revenue_gte(revenue_raw, 50):
        fit_tier, fit_label = 1, "Hot"
    elif high and (dm or _revenue_gte(revenue_raw, 10)):
        fit_tier, fit_label = 2, "Warm"
    elif high or dm or _is_mid():
        fit_tier, fit_label = 2, "Warm"
    else:
        fit_tier, fit_label = 3, "Cold"

    # â”€â”€ PERSONA LABEL â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    ctx = title + " " + dept + " " + seniority + " " + buying_role
    if any(k in ctx for k in ("ceo", "cto", "cfo", "coo", "cmo", "cro",
                               "svp", "evp", "president", "c-suite", "c-level")):
        persona_label = "Executive Sponsor"
    elif "research" in dept or "insights" in dept:
        persona_label = "Research Buyer"
    elif "marketing" in dept or "brand" in dept:
        persona_label = "Brand Strategist"
    elif any(d in dept for d in ("architecture", "engineering", "construction", "bim", "design")):
        persona_label = "AEC Operator"
    elif "influencer" in buying_role or "champion" in buying_role:
        persona_label = "Influencer / Recommender"
    elif high:
        persona_label = "Executive Sponsor"
    elif dm:
        persona_label = "Decision Maker"
    else:
        persona_label = "Influencer / Recommender"

    return {
        "icp_tags": icp_tags,
        "classification_basket": basket_code,
        "classification_basket_name": basket_name,
        "fit_tier": fit_tier,
        "fit_tier_label": fit_label,
        "persona_label": persona_label,
        "classification_confidence": "High" if (company_type in TYPE_TO_BASKET
                                                or (existing_seg and not seg_from_search)) else "Medium",
        "classified_at": datetime.utcnow(),
    }


# =============================================================================
# AI CLASSIFICATION (Wrapper)
# =============================================================================

def classify_lead_ai(lead: Dict[str, Any]) -> Tuple[str, float, Optional[Dict[str, Any]]]:
    """
    Call AI classification for a lead.
    Returns (classification, confidence, full_result_dict).
    
    The full_result_dict contains all enrichment fields:
    - seniority_level, department, persona, buying_role, gender
    - company_size, region, inferred_location
    - company_name, company_domain, company_website, etc.
    """
    try:
        from .ai_classifier import classify_lead as ai_classify, LeadRaw
        
        # Build LeadRaw object for classifier
        lead_obj = LeadRaw(
            name=lead.get('name') or '',
            title=lead.get('title') or '',
            linkedin_url=lead.get('linkedin_url') or '',
            snippet=lead.get('source_detail') or '',
            source=lead.get('source') or 'unknown',
            location=lead.get('location'),
            email=lead.get('email'),
            company_name=lead.get('company'),
        )
        
        result, log = ai_classify(lead_obj, source='ingestion')
        
        if result:
            # Map classifier output to simple classification
            # The classifier returns persona/department - we simplify to client/vendor/irrelevant
            persona = getattr(result, 'persona', None)
            if persona and persona.value in ('Decision Maker', 'Champion', 'Influencer'):
                classification = 'client'
            elif persona and persona.value == 'Blocker':
                classification = 'vendor'
            else:
                classification = 'unknown'
            
            # Extract all enrichment fields from the AI result
            full_result = {
                'first_name': result.first_name,
                'last_name': result.last_name,
                'predicted_email': result.predicted_email,
                'seniority_level': result.seniority_level.value if result.seniority_level else None,
                'department': result.department.value if result.department else None,
                'persona': result.persona.value if result.persona else None,
                'buying_role': result.buying_role.value if result.buying_role else None,
                'gender': result.gender.value if result.gender else None,
                'company_size': result.company_size.value if result.company_size else None,
                'region': result.region.value if result.region else None,
                'inferred_location': result.inferred_location,
                'company_name': result.company_name,
                'company_domain': result.company_domain,
                'company_website': result.company_website,
                'company_employee_count': result.company_employee_count,
                'company_employee_count_range': result.company_employee_count_range,
                'company_founded': result.company_founded,
                'company_industry': result.company_industry,
                'company_type': result.company_type,
                'company_headquarters': result.company_headquarters,
                'company_revenue_range': result.company_revenue_range,
                'company_linkedin_url': result.company_linkedin_url,
                'confidence_score': result.confidence_score,
            }
            
            return classification, result.confidence_score, full_result
        
        return 'unknown', 0.0, None
        
    except Exception as e:
        logger.error(f"AI classification failed: {e}")
        return 'unknown', 0.0, None


# =============================================================================
# MAIN INGESTION FUNCTION
# =============================================================================

def _strip_guessed_email_if_unverified(normalized: Dict[str, Any]) -> None:
    """
    For websearch leads: strip the email if the domain has no CSV-verified
    email pattern.  This prevents Google-Search-guessed emails from entering
    the system.  The email field is set to None and email_status to
    'pending_pattern' so pattern discovery (CSV / Skrapp) can fill it later.
    """
    email = normalized.get('email')
    if not email:
        return

    # An unparseable or template value is strictly worse than an unverified
    # guess, but this used to `return` on it — "no domain" was read as "nothing
    # to check" rather than "this is not an email", so the guard that exists to
    # strip guesses waved through the most broken values of all. That is how
    # 192 leads ended up with a literal `firstname.lastname` or a bare local
    # part like `hunter.evans` in the email field.
    from .system_addresses import is_malformed_address, is_placeholder_address

    if is_malformed_address(email) or is_placeholder_address(email):
        logger.info(f"Stripping non-address email {email!r} (unusable value)")
        normalized['email'] = None
        normalized['email_status'] = 'pending_pattern'
        normalized['guessed_email'] = email
        return

    domain = email.split('@')[1]

    try:
        from .email_pattern_system import get_pattern_system
        ps = get_pattern_system()
        existing = ps.patterns_collection.find_one(
            {"domain": domain},
            {"confidence": 1, "high_bounce_risk": 1},
        )
        if existing:
            # Strip if domain has known bounce problems regardless of confidence
            if existing.get("high_bounce_risk"):
                pass  # Fall through to strip
            elif existing.get("confidence", 0) >= 0.65:
                return  # Good pattern — keep the email
    except Exception:
        pass  # If pattern system unavailable, strip to be safe

    # No verified pattern — strip the guessed email
    logger.info(f"Stripping guessed email {email} (no verified pattern for {domain})")
    normalized['email'] = None
    normalized['email_status'] = 'pending_pattern'
    # Preserve the guessed email for reference
    normalized['guessed_email'] = email


def _store_csv_email_pattern(normalized: Dict[str, Any]) -> None:
    """
    For CSV leads with a valid email: analyse existing leads for the domain
    and store/update the email pattern.  This builds the verified-pattern DB
    that websearch and Skrapp leads can lean on later.
    """
    email = normalized.get('email')
    if not email or '@' not in email:
        return
    domain = email.split('@')[1]
    if domain in PERSONAL_EMAIL_PROVIDERS:
        return
    try:
        from .email_pattern_system import get_pattern_system
        ps = get_pattern_system()
        # Only run CSV analysis — do NOT guess/discover
        pattern = ps._analyze_patterns_from_known_emails(domain)
        if pattern:
            ps._store_pattern(pattern)
            logger.debug(f"CSV email pattern stored for {domain}: {pattern.get('pattern')}")
    except Exception as e:
        logger.debug(f"CSV pattern analysis skipped for {domain}: {e}")


def _discover_and_apply_email_pattern(normalized: Dict[str, Any]) -> None:
    """
    For leads without an email: run the full tiered EmailPatternSystem
    (DB pattern -> CSV-derived pattern -> website scrape -> Skrapp -> Hunter
    -> Claude web search for this specific person -> last-resort
    firstname.lastname guess) and record whatever confidence comes back.

    This used to construct "{first}.{last}@{domain}" directly with no
    EmailPatternSystem involvement at all whenever Skrapp had no result —
    bypassing render_pattern_email's malformed/placeholder guards AND never
    writing email_pattern_confidence, so the outreach qualification gate
    (which rejects confidence < 0.5) had nothing to check and every blind
    guess from this path — called from 6 places including the bulk backfill
    endpoints — passed straight through as "verified enough".
    """
    domain = normalized.get('company_domain')
    if not domain or domain in PERSONAL_EMAIL_PROVIDERS:
        return
    if normalized.get('email') or not normalized.get('first_name'):
        return

    try:
        from .email_pattern_system import get_pattern_system
        ps = get_pattern_system()
        first = normalized.get('first_name') or ''
        last = normalized.get('last_name') or ''

        built_email, confidence, source = ps.build_email_with_source(
            first, last, domain, company_name=normalized.get('company_name', ''),
        )
        if built_email:
            normalized['email'] = built_email
            normalized['email_status'] = 'Predicted'
            normalized['email_pattern_confidence'] = confidence
            normalized['email_source'] = source

        # Propagate a confidently-discovered domain-wide pattern to other
        # leads at the same company that are still missing an email.
        pattern_doc = ps._lookup_database(domain)
        if pattern_doc and pattern_doc.get('confidence', 0) >= 0.5:
            ps.apply_pattern_to_domain_leads(domain, pattern_doc['pattern'])

    except Exception as e:
        logger.debug(f"Email pattern discovery skipped for {domain}: {e}")


_torpedo_db_cached = None


def _get_torpedo_db():
    """Cached torpedo (outreach) DB handle from the shared pool (db.py)."""
    global _torpedo_db_cached
    if _torpedo_db_cached is None:
        from db import outreach
        _torpedo_db_cached = outreach()
    return _torpedo_db_cached


def _auto_enroll_in_outreach(lead_data: Dict[str, Any], enriched_id: str) -> None:
    """
    Auto-enroll a newly classified lead into the matching active cold-outreach
    campaign, if one exists.  Basket E (Nurture) leads are skipped.
    """
    basket = lead_data.get('classification_basket')
    email = lead_data.get('email')
    if not basket or basket == 'E' or not email:
        return

    # Inbound correspondents (anyone who has emailed us) are never cold-outreach
    # targets — cold-templating an existing correspondent is worse than silence.
    # The mail-desk sets this flag; such leads go to the warm/ queue instead.
    if lead_data.get('cold_outreach_blocked'):
        return

    try:
        _torpedo_db = _get_torpedo_db()
        campaigns_col = _torpedo_db['outreach_campaigns_v2']
        outreach_leads = _torpedo_db['outreach_leads_v2']
        suppression = _torpedo_db['outreach_bounce_suppression']

        email_lower = email.lower().strip()

        # Check suppression
        if suppression.find_one({'email': email_lower}):
            return

        BASKET_BUSINESS_MAP = {'A': 'sfw', 'B': 'cogentix', 'C': 'bimwave'}

        # The company must be what the campaign sells to (leads/company_fit.py);
        # an unknown company waits for its LinkedIn lookup, which re-baskets
        # its leads for the periodic enrollment sync.
        from leads import company_fit as _company_fit
        if _company_fit.enforce() and basket in BASKET_BUSINESS_MAP:
            _verdict, _why = _company_fit.check(
                BASKET_BUSINESS_MAP[basket],
                lead_data.get('company_name') or lead_data.get('company') or '',
                lead_data.get('company_domain') or email_lower.split('@')[-1],
                lead_data.get('title') or '')
            if _verdict != 'fit':
                logger.info("Enrollment skipped for %s: %s", email_lower, _why)
                return

        # ── ONE PERSON, ONE BRAND ────────────────────────────────────────────
        # The dedup below used to be per-campaign ({email, campaign_id}), which
        # never blocked the SAME person being enrolled into a DIFFERENT brand.
        # A lead's basket is not stable across runs — it is recomputed as
        # enrichment fills in industry/department/seniority — so a lead
        # classified A today and B tomorrow accumulated an enrollment in each,
        # and nothing ever removed the first. Measured 2026-08-06 in prod:
        # 41,746 enrollment rows across 18,682 distinct people (2.2 each);
        # 9,747 people enrolled in all three campaigns, of which 8,037 (82%)
        # came from this drift rather than the dual-fit path. 2,402 addresses
        # had already received cold email from all three brands.
        #
        # Rule: if this person is already enrolled in ANY active campaign, do
        # not add another brand. The first enrollment wins; re-classification
        # does not get to introduce a second sender.
        existing = outreach_leads.find_one({
            'email': email_lower,
            'campaign_id': {'$in': [c['campaign_id'] for c in
                                    campaigns_col.find({'is_active': True},
                                                       {'campaign_id': 1})]},
        })
        if existing:
            logger.info(
                "Enrollment skipped for %s: already enrolled in campaign %s "
                "(basket %s); not adding basket %s as a second brand.",
                email_lower, existing.get('campaign_id'),
                existing.get('classification_basket'), basket)
            return

        if basket == 'D':
            # Dual Fit means SFW + Cogentix — the two market-research lines.
            # See the basket's own name: "Dual Fit: SFW + Cogentix"
            # (compute_icp_basket, and icp_config SEG_TO_BASKET['dual_fit']).
            # This list previously included 'bimwave', so a market-research
            # dual fit also received BIM/AEC outsourcing pitches. Basket D is
            # 11,291 of 20,639 classified leads (55%), so that single wrong
            # list entry was the largest single source of off-target sends.
            # A genuine AEC fit is basket C and is reached by the path below.
            SEQUENCE_DURATION_DAYS = 12
            DUAL_FIT_GAP_DAYS = 21
            sequence_window = SEQUENCE_DURATION_DAYS + DUAL_FIT_GAP_DAYS
            now = datetime.utcnow()
            campaigns_found = []
            for biz in ['sfw', 'cogentix']:
                c = campaigns_col.find_one({'business': biz, 'is_active': True})
                if c:
                    campaigns_found.append((biz, c))
            for seq_idx, (biz, campaign) in enumerate(campaigns_found):
                cid = campaign['campaign_id']
                if outreach_leads.find_one({'email': email_lower, 'campaign_id': cid}):
                    continue
                from datetime import timedelta
                start_offset = timedelta(days=seq_idx * sequence_window)
                _basket = {'sfw': 'A', 'cogentix': 'B', 'bimwave': 'C'}.get(biz, 'A')
                outreach_leads.insert_one({
                    'lead_id': enriched_id,
                    'campaign_id': cid,
                    'email': email_lower,
                    'name': lead_data.get('name', ''),
                    'first_name': lead_data.get('first_name') or (lead_data.get('name') or '').split()[0] if lead_data.get('name') else '',
                    'company_name': lead_data.get('company_name') or lead_data.get('company', ''),
                    'title': lead_data.get('title', ''),
                    'company_industry': lead_data.get('company_industry', ''),
                    'seniority_level': lead_data.get('seniority_level', ''),
                    'classification_basket': 'D',
                    'lead_service_type': {'sfw': 'data_services', 'cogentix': 'consumer_insights', 'bimwave': 'bimwave'}.get(biz, 'data_services'),
                    'personalization_level': 'medium',
                    'workflow_status': 'not_started' if seq_idx == 0 else 'pending_scheduled',
                    'current_step': 0,
                    'next_send_at': now + start_offset,
                    'dual_fit': True,
                    'dual_fit_sequence_index': seq_idx + 1,
                    'enrolled_at': now,
                    'created_at': now,
                    'updated_at': now,
                    # Carry forward for pre-send bounce-risk guard
                    'email_source': lead_data.get('email_source'),
                })
            return

        # Regular basket (A/B/C)
        biz = BASKET_BUSINESS_MAP.get(basket)
        if not biz:
            return
        campaign = campaigns_col.find_one({'business': biz, 'is_active': True})
        if not campaign:
            logger.debug(f"No active campaign for basket {basket} ({biz}) — skipping auto-enrollment")
            return
        cid = campaign['campaign_id']

        # Already enrolled in THIS campaign? (the cross-campaign guard above
        # already covers the other-brand case)
        if outreach_leads.find_one({'email': email_lower, 'campaign_id': cid}):
            return

        now = datetime.utcnow()
        outreach_leads.insert_one({
            'lead_id': enriched_id,
            'campaign_id': cid,
            'email': email_lower,
            'name': lead_data.get('name', ''),
            'first_name': lead_data.get('first_name') or (lead_data.get('name') or '').split()[0] if lead_data.get('name') else '',
            'company_name': lead_data.get('company_name') or lead_data.get('company', ''),
            'title': lead_data.get('title', ''),
            'company_industry': lead_data.get('company_industry', ''),
            'seniority_level': lead_data.get('seniority_level', ''),
            'classification_basket': basket,
            'lead_service_type': {'A': 'data_services', 'B': 'consumer_insights', 'C': 'bimwave'}.get(basket, 'data_services'),
            'personalization_level': 'medium',
            'workflow_status': 'not_started',
            'current_step': 0,
            'next_send_at': now,
            'enrolled_at': now,
            'created_at': now,
            'updated_at': now,
            # Carry forward for pre-send bounce-risk guard
            'email_source': lead_data.get('email_source'),
        })
        logger.info(f"Auto-enrolled {email_lower} into campaign {cid} (basket {basket})")

    except Exception as e:
        logger.debug(f"Auto-enrollment skipped for {email}: {e}")


def _reject_non_person_email(normalized: Dict[str, Any]) -> Optional[str]:
    """Keep shared and automated mailboxes out of every lead source.

    info@, contactus@, sales@ and noreply@ arrive from Gmail extraction and
    from web/Google search alike, and each one became a nameless "lead" that
    was ICP-classified and mailed. When the record also carries a LinkedIn
    profile the person is real and only the address is junk, so the address
    is dropped and the person kept. Otherwise there is nobody behind it and
    the record is skipped. Returns the skip reason, or None to continue.
    """
    email = normalized.get('email')
    if not email:
        return None
    from .system_addresses import rejection_reason

    reason = rejection_reason(email)
    if reason not in ('role_address', 'system_address'):
        return None
    if normalized.get('linkedin_url'):
        logger.info(f"Dropping {reason} {email!r}, keeping LinkedIn person")
        normalized['email'] = None
        return None
    return reason


def _raw_insert_doc(normalized: Dict[str, Any]) -> Dict[str, Any]:
    """The leads_raw document to insert. leads_raw has a sparse UNIQUE index on
    linkedin_url: a sparse index skips documents WITHOUT the field but still
    indexes an explicit null, so after one email-only lead every further one hit
    E11000 and was dropped as a "race condition" (1,705 Gmail leads since
    2026-08-29). Leave the field out instead of storing null."""
    return {k: v for k, v in normalized.items() if not (k == 'linkedin_url' and v is None)}


def ingest_lead(
    payload: Dict[str, Any],
    source: str,
    source_detail: str,
    skip_classification: bool = False,
    icp_segment: Optional[str] = None,
) -> Dict[str, Any]:
    """
    CANONICAL LEAD INGESTION FUNCTION
    ==================================
    ALL lead sources MUST call this function.
    
    Pipeline:
    1. normalize_payload
    2. Strip guessed emails (websearch) / Store CSV email pattern
    3. deduplicate_by_email
    4. Discover email pattern via Skrapp if needed
    5. Determine lead bracket
    6. insert_into_leads_raw
    7. ALWAYS run rule-based ICP basket classification + sync to leads_enriched
    8. Auto-enroll into matching cold outreach campaign
    
    NOTE: AI classification (Gemini) is NO LONGER run at import time.
          It can still be triggered manually via bulk-classify.
    
    Args:
        payload: Raw lead data from source
        source: 'gmail' | 'websearch' | 'csv'
        source_detail: Additional context (e.g., 'email_extraction', 'linkedin_search')
        skip_classification: Legacy param (AI classification disabled at import regardless)
        icp_segment: Optional ICP slug to tag this lead
    
    Returns:
        {
            'success': bool,
            'action': 'inserted' | 'updated' | 'skipped',
            'lead_id': str | None,
            'email': str,
            'error': str | None
        }
    """
    result = {
        'success': False,
        'action': None,
        'lead_id': None,
        'email': None,
        'error': None
    }
    
    try:
        # Step 1: Normalize payload
        normalized = normalize_payload(payload, source, source_detail, icp_segment=icp_segment)
        result['email'] = normalized['email']

        # Strict rule: skip records where company was explicitly provided as a garbage placeholder.
        # Do NOT skip leads with no company info (e.g. LinkedIn CSE results).
        input_company = payload.get('company') or payload.get('company_name')
        if input_company and is_unknown_company(input_company):
            result['success'] = True
            result['action'] = 'skipped'
            result['error'] = 'unknown_company'
            logger.info("Lead skipped: unknown company value")
            return result

        non_person = _reject_non_person_email(normalized)
        if non_person:
            result['success'] = True
            result['action'] = 'skipped'
            result['error'] = non_person
            return result
        result['email'] = normalized['email']
        _apply_company_role(normalized)

        # Step 2a: For CSV leads — store the email pattern from known emails
        if source == 'csv' and normalized.get('email'):
            _store_csv_email_pattern(normalized)

        # Step 2b: For websearch leads — strip guessed emails unless verified
        if source == 'websearch' and normalized.get('email'):
            _strip_guessed_email_if_unverified(normalized)

    except ValueError as e:
        result['error'] = str(e)
        logger.warning(f"Lead rejected: {e}")
        return result
    
    try:
        # Step 3: Check for existing lead (dedup by email, or linkedin_url for no-email leads)
        if normalized['email']:
            existing = leads_raw.find_one({'email': normalized['email']})
        else:
            existing = leads_raw.find_one({'linkedin_url': normalized['linkedin_url']})
        
        if existing:
            # Merge data (never overwrite non-null with null)
            merged = deduplicate_and_merge(existing, normalized)
            merged['updated_at'] = datetime.utcnow()

            # Conditional enrichment status
            if needs_enrichment(merged):
                merged['enrichment_status'] = 'needed'
            else:
                merged['enrichment_status'] = 'skipped'

            # Recalculate bracket after merging
            merged['lead_bracket'] = determine_lead_bracket(merged)
            
            # Update existing lead
            leads_raw.update_one(
                {'_id': existing['_id']},
                {'$set': merged}
            )
            result['email'] = merged.get('email') or normalized.get('email')
            
            # ALWAYS sync to leads_enriched with ICP basket (rule-based, no AI)
            enriched_id = sync_to_enriched(merged, str(existing['_id']))
            if enriched_id:
                leads_raw.update_one(
                    {'_id': existing['_id']},
                    {'$set': {'enriched_lead_id': enriched_id}}
                )
                # Auto-enroll into outreach if basket is A-D and has email
                _auto_enroll_in_outreach(merged, enriched_id)
            
            result['success'] = True
            result['action'] = 'updated'
            result['lead_id'] = str(existing['_id'])
            
        else:
            # New lead
            
            # Conditional enrichment status
            if needs_enrichment(normalized):
                normalized['enrichment_status'] = 'needed'
            else:
                normalized['enrichment_status'] = 'skipped'

            # Step 4: Discover email pattern via Skrapp if lead has no email
            if not normalized.get('email') and normalized.get('company_domain'):
                _discover_and_apply_email_pattern(normalized)

            # Step 5: Determine lead bracket
            normalized['lead_bracket'] = determine_lead_bracket(normalized)
            
            # Step 6: Insert into leads_raw
            insert_result = leads_raw.insert_one(_raw_insert_doc(normalized))

            # Step 7: ALWAYS sync to leads_enriched with ICP basket (rule-based, no AI)
            enriched_id = sync_to_enriched(normalized, str(insert_result.inserted_id))
            if enriched_id:
                leads_raw.update_one(
                    {'_id': insert_result.inserted_id},
                    {'$set': {'enriched_lead_id': enriched_id}}
                )
                # Step 8: Auto-enroll into outreach if basket is A-D and has email
                _auto_enroll_in_outreach(normalized, enriched_id)

            result['success'] = True
            result['action'] = 'inserted'
            result['lead_id'] = str(insert_result.inserted_id)
            result['email'] = normalized.get('email')

            # Mirror new leads into the canonical CRM spine (best-effort)
            try:
                from app.services.spine_connector import mirror_lead_to_spine
                crm_lead_id = mirror_lead_to_spine(normalized, source=source,
                                                   source_id=result['lead_id'])
                if crm_lead_id:
                    leads_raw.update_one(
                        {'_id': insert_result.inserted_id},
                        {'$set': {'crm_lead_id': crm_lead_id}}
                    )
            except Exception as _spine_err:
                logger.debug(f"spine mirror skipped: {_spine_err}")

        # Log the ingestion event
        _log_email = result.get('email') or normalized.get('linkedin_url') or 'unknown'
        log_ingestion_event(
            email=_log_email,
            source=source,
            action=result['action'],
            lead_id=result['lead_id']
        )
        logger.info(f"Lead {result['action']}: {_log_email} (source={source})")
        
    except DuplicateKeyError:
        # Race condition — another process inserted this lead
        result['action'] = 'skipped'
        result['success'] = True
        _dup_id = (normalized.get('email') or normalized.get('linkedin_url') or
                   payload.get('email') or payload.get('linkedin_url') or 'unknown')
        log_ingestion_event(
            email=_dup_id,
            source=source,
            action='skipped',
            error='duplicate_key_race_condition'
        )
        logger.info(f"Lead skipped (race condition): {_dup_id}")
        
    except Exception as e:
        result['error'] = str(e)
        log_ingestion_event(
            email=normalized.get('email') or payload.get('email', 'unknown'),
            source=source,
            action='error',
            error=str(e)
        )
        logger.error(f"Lead ingestion failed: {e}")
    
    return result


def ingest_leads_batch(
    payloads: List[Dict[str, Any]],
    source: str,
    source_detail: str,
    skip_classification: bool = False,
    icp_segment: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Batch ingestion for multiple leads.
    
    Returns:
        {
            'total': int,
            'inserted': int,
            'updated': int,
            'skipped': int,
            'errors': int,
            'results': List[dict]
        }
    """
    results = {
        'total': len(payloads),
        'inserted': 0,
        'updated': 0,
        'skipped': 0,
        'errors': 0,
        'results': []
    }
    
    for payload in payloads:
        result = ingest_lead(payload, source, source_detail, skip_classification, icp_segment=icp_segment)
        results['results'].append(result)
        
        if result['action'] == 'inserted':
            results['inserted'] += 1
        elif result['action'] == 'updated':
            results['updated'] += 1
        elif result['action'] == 'skipped':
            results['skipped'] += 1
        
        if result['error']:
            results['errors'] += 1
    
    return results


# =============================================================================
# SKIP PATTERNS FOR EMAIL EXTRACTION
# =============================================================================

SKIP_EMAIL_PATTERNS = [
    'noreply', 'no-reply', 'donotreply', 'mailer-daemon', 'postmaster',
    'bounce', 'notifications', 'alert', 'system', 'auto', 'newsletter',
    'unsubscribe', 'feedback', 'support@', 'info@', 'hello@', 'contact@'
]

INTERNAL_DOMAINS = ['surveyfieldwork.com', 'cogentixresearch.com', 'bimwavesolutions.com']  # BIM added 2026-10-24 (CRM audit)

# Personal email providers — don't derive company name from these
PERSONAL_EMAIL_PROVIDERS = {
    'gmail.com', 'yahoo.com', 'hotmail.com', 'outlook.com', 'aol.com',
    'icloud.com', 'mail.com', 'protonmail.com', 'zoho.com', 'yandex.com',
    'live.com', 'msn.com', 'me.com', 'mac.com', 'comcast.net',
    'att.net', 'verizon.net', 'sbcglobal.net', 'cox.net',
    'rediffmail.com', 'ymail.com', 'rocketmail.com',
}


def should_skip_email(email: str) -> bool:
    """Check if email should be skipped (system emails, internal, etc.)"""
    if not email:
        return True
    
    email_lower = email.lower()
    
    # Skip system emails
    for pattern in SKIP_EMAIL_PATTERNS:
        if pattern in email_lower:
            return True
    
    # Skip internal domains
    domain = email_lower.split('@')[-1] if '@' in email_lower else ''
    if domain in INTERNAL_DOMAINS:
        return True
    
    return False


def _extract_name_parts(email_address: str, display_name: str = ""):
    """
    Extract first_name, last_name from display name or email address.
    Returns (full_name, first_name, last_name).
    """
    # Priority 1: Display name
    if display_name and display_name.strip():
        name = display_name.strip().strip('"').strip("'")
        # Remove email in angle brackets: "John Smith <john@example.com>"
        name = re.sub(r'\s*<[^>]+>\s*', '', name)
        # Remove email in parentheses: "John Smith (john@example.com)"
        name = re.sub(r'\s*\([^)]+\)\s*', '', name)
        name = name.strip()

        if name:
            parts = name.split()
            if len(parts) >= 2:
                return name, parts[0], " ".join(parts[1:])
            return name, parts[0] if parts else "", ""

    # Priority 2: Parse email local part (before @)
    local_part = email_address.split('@')[0] if '@' in email_address else email_address

    # Try common separators: john.smith, john_smith, john-smith
    for sep in ['.', '_', '-']:
        if sep in local_part:
            parts = local_part.split(sep)
            if len(parts) >= 2:
                first = parts[0].capitalize()
                last = ' '.join(p.capitalize() for p in parts[1:])
                return f"{first} {last}", first, last

    # Last resort: use local part as first name
    return local_part.capitalize(), local_part.capitalize(), ""


def _extract_company_from_domain(domain: str):
    """
    Derive company name from email domain.
    Returns company name string or empty string for personal providers.
    """
    if not domain:
        return ""

    domain_lower = domain.lower()

    # Don't derive company from personal providers
    if domain_lower in PERSONAL_EMAIL_PROVIDERS:
        return ""

    # Extract company from domain: "acme.com" -> "Acme", "acme.co.uk" -> "Acme"
    parts = domain_lower.split('.')
    # Remove TLDs
    tld_parts = {'com', 'org', 'net', 'co', 'io', 'uk', 'us', 'in', 'au', 'de', 'fr', 'ca', 'ai', 'app', 'dev'}
    company_parts = [p for p in parts if p not in tld_parts]

    if company_parts:
        # Take first meaningful part, capitalize properly
        raw = company_parts[0]
        # Handle multi-word company names with hyphens
        return ' '.join(word.capitalize() for word in raw.split('-'))

    return ""


def _parse_signature_fields(body: str):
    """
    Parse email body/signature for title, phone, LinkedIn URL, location and company.
    Returns dict with extracted fields.
    """
    info = {}
    if not body:
        return info

    # Only look at the last ~30 lines (signature area)
    lines = body.strip().split('\n')
    signature_area = '\n'.join(lines[-30:]) if len(lines) > 30 else body

    # Title patterns
    title_patterns = [
        r'(?:title|position|role|designation)\s*[:\-]\s*([^\n]+)',
        # "John Smith | VP of Sales | Acme Corp" — grab middle segment
        r'^[A-Z][a-z]+\s+[A-Z][a-z]+\s*[|–\-]\s*([^|–\-\n]+)\s*[|–\-]',
    ]
    for pat in title_patterns:
        m = re.search(pat, signature_area, re.IGNORECASE | re.MULTILINE)
        if m:
            info['title'] = m.group(1).strip()
            break

    # Phone patterns
    phone_patterns = [
        r'(?:phone|tel|mobile|cell|direct|office|fax)\s*[:\-]?\s*(\+?[\d\s\-\(\)\.]{7,20})',
        r'(\+\d{1,3}[\s\-]?\(?\d{1,4}\)?[\s\-]?\d{3,4}[\s\-]?\d{3,4})',
    ]
    for pat in phone_patterns:
        m = re.search(pat, signature_area, re.IGNORECASE)
        if m:
            phone = re.sub(r'[^\d+\-\(\)\s]', '', m.group(1)).strip()
            if len(re.sub(r'[^\d]', '', phone)) >= 7:
                info['phone'] = phone
                break

    # LinkedIn
    linkedin_match = re.search(
        r'(?:https?://)?(?:www\.)?linkedin\.com/in/([a-zA-Z0-9\-]+)',
        signature_area, re.IGNORECASE
    )
    if linkedin_match:
        info['linkedin_url'] = f"https://linkedin.com/in/{linkedin_match.group(1)}"

    # Company from signature: "Company Name" on a standalone line or after "|"
    company_patterns = [
        r'(?:company|organization|org)\s*[:\-]\s*([^\n]+)',
    ]
    for pat in company_patterns:
        m = re.search(pat, signature_area, re.IGNORECASE)
        if m:
            info['company'] = m.group(1).strip()
            break

    # Location
    location_patterns = [
        r'(?:location|address|city|based in)\s*[:\-]\s*([^\n]+)',
    ]
    for pat in location_patterns:
        m = re.search(pat, signature_area, re.IGNORECASE)
        if m:
            info['location'] = m.group(1).strip()
            break

    return info


def extract_lead_from_email(email_doc: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Extract lead payload from an email document.
    Returns None if email should be skipped.
    
    Extracts:
    - email, first_name, last_name, name
    - company_name (from domain or signature)
    - company_domain
    - title, phone, linkedin_url (from signature)
    """
    from_email = email_doc.get('from_email', '')
    from_name = email_doc.get('from_name', '')
    
    if should_skip_email(from_email):
        return None
    
    # Extract domain
    domain = from_email.split('@')[-1].lower() if '@' in from_email else ''
    
    # Extract name parts (first, last)
    full_name, first_name, last_name = _extract_name_parts(from_email, from_name)
    
    # Extract company from domain
    company_name = _extract_company_from_domain(domain)
    
    # Parse email body/signature for additional fields
    body = email_doc.get('body_text', email_doc.get('body', email_doc.get('snippet', '')))
    sig_info = _parse_signature_fields(body) if body else {}
    
    # Prefer signature company over domain-derived company
    if sig_info.get('company'):
        company_name = sig_info['company']
    
    payload = {
        'email': from_email,
        'name': full_name,
        'first_name': first_name,
        'last_name': last_name,
        'company_name': company_name,
        'company_domain': domain,
        'title': sig_info.get('title', ''),
        'phone': sig_info.get('phone', ''),
        'linkedin_url': sig_info.get('linkedin_url', ''),
        'location': sig_info.get('location', ''),
        'source_email_id': str(email_doc.get('_id', '')),
    }

    return payload


# =============================================================================
# BULK INGESTION FAST PATH (large CSV imports)
# =============================================================================

def ingest_leads_bulk(
    payloads: List[Dict[str, Any]],
    source: str,
    source_detail,  # str applied to all rows, or List[str] aligned with payloads
    icp_segment: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Set-based ingestion for large imports. Same canonical semantics as
    ingest_lead for NEW leads, but ~7 round trips per chunk instead of
    10-14 per lead. Rows matching an existing lead fall back to ingest_lead
    so merge behaviour stays identical.

    Intentional differences vs the per-row path:
    - Skrapp email-pattern discovery for email-less leads is deferred to the
      background enrichment job (they keep enrichment_status='needed')
    - CSV email patterns are analysed once per unique domain, not per row
    - The CRM spine mirror runs in bulk (spine_connector.mirror_leads_bulk)
    """
    out = {'total': len(payloads), 'inserted': 0, 'updated': 0,
           'skipped': 0, 'errors': 0, 'results': []}

    # --- Normalize + filter (pure CPU) -----------------------------------
    pairs = []  # (normalized, original_payload)
    for row_idx, payload in enumerate(payloads):
        try:
            input_company = payload.get('company') or payload.get('company_name')
            if input_company and is_unknown_company(input_company):
                out['skipped'] += 1
                continue
            detail = (source_detail[row_idx] if isinstance(source_detail, list)
                      else source_detail)
            normalized = normalize_payload(payload, source, detail,
                                           icp_segment=icp_segment)
            if _reject_non_person_email(normalized):
                out['skipped'] += 1
                continue
            if source == 'websearch' and normalized.get('email'):
                _strip_guessed_email_if_unverified(normalized)
            pairs.append((normalized, payload, detail))
        except ValueError as e:
            out['errors'] += 1
            out['results'].append({'success': False, 'action': None,
                                   'lead_id': None, 'error': str(e)})
        except Exception as e:
            out['errors'] += 1
            logger.warning(f"bulk normalize failed: {e}")

    # --- In-batch dedupe (email primary, linkedin fallback) --------------
    seen_keys = set()
    unique_pairs = []
    for normalized, payload, detail in pairs:
        key = normalized.get('email') or normalized.get('linkedin_url')
        if key in seen_keys:
            out['skipped'] += 1
            continue
        seen_keys.add(key)
        unique_pairs.append((normalized, payload, detail))

    # --- Prefetch existing leads (two $in queries) ------------------------
    emails = [n['email'] for n, _, _ in unique_pairs if n.get('email')]
    linkedins = [n['linkedin_url'] for n, _, _ in unique_pairs
                 if not n.get('email') and n.get('linkedin_url')]
    existing_emails = ({d['email'] for d in leads_raw.find(
        {'email': {'$in': emails}}, {'email': 1})} if emails else set())
    existing_linkedins = ({d['linkedin_url'] for d in leads_raw.find(
        {'linkedin_url': {'$in': linkedins}}, {'linkedin_url': 1})}
        if linkedins else set())

    new_pairs, existing_pairs = [], []
    for normalized, payload, detail in unique_pairs:
        is_existing = ((normalized.get('email') and normalized['email'] in existing_emails) or
                       (not normalized.get('email') and
                        normalized.get('linkedin_url') in existing_linkedins))
        (existing_pairs if is_existing else new_pairs).append((normalized, payload, detail))

    # --- Existing leads: classic per-row merge path (identical semantics) -
    for _, payload, detail in existing_pairs:
        r = ingest_lead(payload, source, detail, icp_segment=icp_segment)
        if r.get('success') and r.get('action') == 'updated':
            out['updated'] += 1
        elif r.get('success'):
            out['skipped'] += 1
        else:
            out['errors'] += 1

    if not new_pairs:
        return out

    # --- CSV email patterns: once per unique business domain --------------
    if source == 'csv':
        seen_domains = set()
        for normalized, _, _ in new_pairs:
            email = normalized.get('email') or ''
            domain = email.split('@')[1] if '@' in email else None
            if domain and domain not in seen_domains:
                seen_domains.add(domain)
                _store_csv_email_pattern(normalized)

    # --- Finalize docs + one insert_many ----------------------------------
    docs = []
    for normalized, _, _ in new_pairs:
        normalized['enrichment_status'] = ('needed' if needs_enrichment(normalized)
                                           else 'skipped')
        normalized['lead_bracket'] = determine_lead_bracket(normalized)
        docs.append(normalized)

    ok_docs = []
    try:
        for d in docs:   # ids set here so the inserted copies and docs share them (used below)
            d.setdefault('_id', ObjectId())
        result = leads_raw.insert_many([_raw_insert_doc(d) for d in docs], ordered=False)
        ok_docs = docs
    except BulkWriteError as e:
        failed_idx = {we['index'] for we in (e.details or {}).get('writeErrors', [])}
        ok_docs = [d for i, d in enumerate(docs) if i not in failed_idx]
        out['skipped'] += len(failed_idx)  # duplicate-key races

    # --- leads_enriched: one bulk_write of upserts -------------------------
    enriched_filters = []
    enriched_ops = []
    enriched_docs = []
    for d in ok_docs:
        e_doc = _build_enriched_doc(d, str(d['_id']))
        flt = ({'email': d['email']} if d.get('email')
               else {'linkedin_url': d['linkedin_url']})
        enriched_filters.append(flt)
        enriched_docs.append(e_doc)
        enriched_ops.append(UpdateOne(
            flt,
            {'$set': e_doc, '$setOnInsert': {'created_at': datetime.utcnow()}},
            upsert=True))

    enriched_ids = {}
    if enriched_ops:
        try:
            bres = leads_enriched.bulk_write(enriched_ops, ordered=False)
            for idx, eid in (bres.upserted_ids or {}).items():
                enriched_ids[int(idx)] = eid
        except BulkWriteError as e:
            logger.warning(f"bulk enriched sync partial failure: {e.details}")
        # rows that matched an existing enriched doc instead of upserting
        for i in range(len(ok_docs)):
            if i not in enriched_ids:
                found = leads_enriched.find_one(enriched_filters[i], {'_id': 1})
                if found:
                    enriched_ids[i] = found['_id']

    # --- Backfill enriched_lead_id on leads_raw: one bulk_write ------------
    backfill = [UpdateOne({'_id': ok_docs[i]['_id']},
                          {'$set': {'enriched_lead_id': str(eid)}})
                for i, eid in enriched_ids.items()]
    if backfill:
        try:
            leads_raw.bulk_write(backfill, ordered=False)
        except BulkWriteError as e:
            logger.warning(f"bulk backfill partial failure: {e.details}")

    # --- Auto-enroll qualifying leads (subset; client now cached) ----------
    for i, d in enumerate(ok_docs):
        if i in enriched_ids:
            try:
                _auto_enroll_in_outreach({**d, **enriched_docs[i]},
                                         str(enriched_ids[i]))
            except Exception as enroll_err:
                logger.debug(f"bulk auto-enroll skipped: {enroll_err}")

    # --- Ingestion log: one insert_many ------------------------------------
    try:
        log_docs = [{
            'email': d.get('email') or d.get('linkedin_url') or 'unknown',
            'source': source,
            'action': 'inserted',
            'lead_id': str(d['_id']),
            'error': None,
            'timestamp': datetime.utcnow(),
        } for d in ok_docs]
        if log_docs:
            ingestion_log.insert_many(log_docs, ordered=False)
    except Exception as log_err:
        logger.warning(f"bulk ingestion log failed: {log_err}")

    # --- CRM spine mirror: bulk (best-effort) -------------------------------
    try:
        from app.services.spine_connector import mirror_leads_bulk
        mirror_leads_bulk([(d, str(d['_id'])) for d in ok_docs], source)
    except Exception as spine_err:
        logger.debug(f"bulk spine mirror skipped: {spine_err}")

    out['inserted'] = len(ok_docs)
    return out


