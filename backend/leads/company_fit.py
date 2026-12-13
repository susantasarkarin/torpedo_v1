"""
What a company is: its type, and whether it is our client or vendor.

    mr_agency   market research / fieldwork / panel firm  -> SFW      (basket A)
    brand       consumer-facing company that buys research -> Cogentix (basket B)
    aec         architecture / engineering / construction  -> BIMwave  (basket C)
    other       none of the above                          -> no cold campaign

Stored in email_automation.company_types. A type is set by a person (never
overwritten) or comes from the well-known names in SEED. Types found by the
old website / Google / AI lookup stay as they are; nothing looks up new ones
(removed 2026-12-13). The cold mail bucket comes from the record's ICP, not
from here. A company in party_relationships as client or vendor is never
cold-mailed, whatever its type.

COMPANY_FIT_ENFORCE=false stops the check before each send.
"""
import logging
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

TYPES = ("mr_agency", "brand", "aec", "other")
BASKET_FOR_TYPE = {"mr_agency": "A", "brand": "B", "aec": "C"}
BUSINESS_FOR_BASKET = {"A": "sfw", "B": "cogentix", "C": "bimwave"}
TYPE_FOR_BUSINESS = {"sfw": "mr_agency", "cogentix": "brand", "bimwave": "aec"}
EXCLUDED_RELATIONSHIPS = ("client", "vendor", "both")
MAX_ATTEMPTS = 3
RETRY_DAYS = 7

COLLECTION = "company_types"

# Well-known market-research / fieldwork / panel firms. Matched on the
# normalised company name (whole words) or the email/web domain root.
# Only names that cannot be anyone else ("Lucid" is also a car maker, "Sago"
# a food) -- the LinkedIn lookup settles the rest.
SEED: Dict[str, str] = {
    "ipsos": "mr_agency", "kantar": "mr_agency", "nielsen": "mr_agency", "nielseniq": "mr_agency",
    "gfk": "mr_agency", "toluna": "mr_agency", "cint": "mr_agency",
    "lucidhq": "mr_agency", "purespectrum": "mr_agency", "yougov": "mr_agency",
    "hansa research": "mr_agency", "market xcel": "mr_agency", "marketxcel": "mr_agency",
    "iqvia": "mr_agency", "circana": "mr_agency", "schlesinger": "mr_agency",
    "pureprofile": "mr_agency", "borderless access": "mr_agency", "savanta": "mr_agency",
    "rakuten insight": "mr_agency", "macromill": "mr_agency", "intage": "mr_agency",
    "hall and partners": "mr_agency", "dooblo": "mr_agency",
    "accenture": "other", "tata consultancy services": "other", "infosys": "other",
    "wipro": "other", "cognizant": "other", "capgemini": "other", "deloitte": "other",
}

# LinkedIn's own industry names (and close wording in an About text) -> type.
# Checked in this order: research before brand, because "Marketing Services"
# research shops also mention brands.
_INDUSTRY_RULES: List[Tuple[str, Tuple[str, ...]]] = [
    ("mr_agency", ("market research", "marketing research", "consumer research", "survey research",
                   "fieldwork", "field work", "panel provider", "online panel", "data collection",
                   "opinion research", "polling", "consumer insights agency", "research agency",
                   "sample provider", "respondent", "mystery shopping", "qualitative research",
                   "quantitative research", "research consultancy", "research consultants",
                   "insights agency", "insight agency", "research and insights")),
    ("aec", ("architecture and planning", "architecture & planning", "architecture", "architects",
             "civil engineering", "construction", "building construction", "structural engineering",
             "mep", "bim", "building information modeling", "building information modelling",
             "real estate development", "real estate", "property developer", "property development",
             "real estate developer", "interior design", "building materials", "land surveying",
             "urban planning")),
    ("brand", ("consumer goods", "consumer products", "fmcg", "cpg", "food and beverage",
               "food & beverage", "food production", "beverage", "retail", "apparel", "fashion",
               "cosmetics", "personal care", "beauty", "banking", "financial services", "insurance",
               "telecommunications", "telecom", "automotive", "pharmaceutical", "healthcare",
               "hospital", "consumer electronics", "broadcast media", "media production", "entertainment",
               "hospitality", "airlines", "e-commerce", "ecommerce", "restaurants",
               "advertising services", "marketing and advertising", "luxury goods", "sporting goods",
               "tobacco", "wine and spirits", "dairy")),
    ("other", ("it services", "information technology", "software development", "computer software",
               "staffing", "recruiting", "human resources", "outsourcing", "education", "higher education",
               "government", "non-profit", "nonprofit", "legal services", "law practice", "accounting",
               "management consulting", "business consulting", "logistics", "manufacturing",
               "oil and gas", "mining", "utilities", "defense")),
]

_INDUSTRY_LINE = re.compile(r"Industr(?:y|ies)\s*[:\-–]?\s*([A-Za-z&,/ \-]{3,60})", re.I)

# Titles that never buy what any of our three businesses sell.
_NON_BUYER_TITLE = re.compile(
    r"\b(recruit\w*|talent acquisition|hr\b|human resources|payroll|accountant|accounts (?:payable|receivable)|"
    r"intern|internship|student|trainee|legal counsel|paralegal|receptionist|driver|security guard)\b", re.I)

_SUFFIXES = re.compile(r"\b(inc|incorporated|llc|ltd|limited|plc|corp|corporation|co|company|pvt|private|"
                       r"gmbh|sa|ag|bv|group|holdings|india|global|international|the)\b\.?", re.I)
_PLATFORM_DOMAINS = {"linkedin.com", "in.linkedin.com", "gmail.com", "yahoo.com", "outlook.com",
                     "hotmail.com", "google.com"}


# Competitors are never targets (owner, 2026-10-22: "ignore all
# competitors"): a BIM / CAD outsourcing firm sells what BIMwave sells; a
# panel, sample or fieldwork provider sells what Survey Fieldwork sells.
# (Cogentix's competitors -- research agencies -- are already a different
# type.) Matched on the company NAME and the HEAD of its own text (LinkedIn
# industry, page title/description) -- body text of a big AEC firm mentions
# "BIM services" too, and that does not make AECOM a competitor.
COMPETITOR_NAME = {
    "bimwave": re.compile(r"\b(bim|cad|revit|drafting|scan ?to ?bim)\b", re.I),
    "sfw": re.compile(r"\b(panel|panels|sample|fieldwork|field work|data collection)\b", re.I),
}
COMPETITOR_TEXT = {
    "bimwave": re.compile(r"\b(bim|cad|revit)\s+(services|outsourcing|modell?ing services|drafting|"
                          r"consult\w* services|coordination services)|\bcad drafting|\bdrafting services|"
                          r"\bscan[ -]to[ -]bim|\bbim outsourcing", re.I),
    "sfw": re.compile(r"\b(panel provider|online panel|survey panel|sample provider|online sample|"
                      r"sample company|fieldwork (services|agency|company)|data collection (services|company)|"
                      r"respondent recruitment|panel company)\b", re.I),
}
COMPETITOR_SEED = {
    "sfw": {"dynata", "toluna", "cint", "lucidhq", "purespectrum", "pureprofile", "borderless access",
            "rakuten insight", "macromill", "schlesinger", "market cube", "innovatemr", "prodege",
            "quest mindshare", "mfour", "survey fieldwork", "surveyfieldwork"},
    "bimwave": {"bimheroes", "bim heroes", "pinnacle infotech", "pinnacleinfotech", "bimwave",
                "bimwave solutions", "bimwavesolutions"},
}


def competitor_of(name: str, head: str = "", domain: str = "") -> List[str]:
    """Which of our businesses this company competes with."""
    n = normalise_name(name)
    root = normalise_domain(domain).split(".")[0]
    out = []
    for biz in ("bimwave", "sfw"):
        if (n in COMPETITOR_SEED[biz] or root in COMPETITOR_SEED[biz]
                or COMPETITOR_NAME[biz].search(name or "") or COMPETITOR_TEXT[biz].search(head or "")):
            out.append(biz)
    return out


def _head(doc: Dict[str, Any]) -> str:
    return " | ".join(t for t in (doc.get("skrapp_text") or "", doc.get("linkedin_text") or "",
                                  (doc.get("website_text") or "").split(" || ")[0]) if t)


# ---------------------------------------------------------------------------
# pure helpers
# ---------------------------------------------------------------------------
def enforce() -> bool:
    return os.getenv("COMPANY_FIT_ENFORCE", "true").lower() != "false"


def normalise_name(name: str) -> str:
    n = (name or "").lower().replace("&", " and ")
    n = re.sub(r"[^a-z0-9 ]", " ", n)
    n = _SUFFIXES.sub(" ", n)
    return " ".join(n.split())


def normalise_domain(domain: str) -> str:
    d = re.sub(r"^(https?://)?(www\.)?", "", (domain or "").strip().lower()).split("/")[0]
    if "@" in d:
        d = d.split("@")[-1]
    return "" if (not d or "." not in d or d in _PLATFORM_DOMAINS or d.endswith(".linkedin.com")) else d


def company_key(name: str, domain: str = "") -> str:
    """The store key: the company's domain when we have a real one, else its
    normalised name. '' when there is nothing to key on."""
    d = normalise_domain(domain)
    if d:
        return d
    n = normalise_name(name)
    return f"name:{n}" if len(n) >= 2 else ""


def seed_type(name: str, domain: str = "") -> Optional[str]:
    n = f" {normalise_name(name)} "
    root = normalise_domain(domain).split(".")[0]
    for k, t in SEED.items():
        if f" {k} " in n or (root and root == k.replace(" ", "")):
            return t
    return None


def decide(type_doc: Optional[Dict[str, Any]], business: str, title: str = "") -> Tuple[str, str]:
    """-> (verdict, reason). verdict: fit | mismatch | excluded | unknown."""
    want = TYPE_FOR_BUSINESS.get((business or "").lower())
    if not want:
        return "fit", "campaign has no company-type rule"
    if type_doc and type_doc.get("relationship") in EXCLUDED_RELATIONSHIPS:
        return "excluded", f"company is our {type_doc['relationship']}"
    if type_doc and business.lower() in competitor_of(type_doc.get("name") or "", _head(type_doc),
                                                       type_doc.get("domain") or ""):
        return "excluded", f"company is a {business} competitor"
    ctype = (type_doc or {}).get("type")
    if ctype not in TYPES:
        return "unknown", "company type not known yet"
    if ctype != want:
        return "mismatch", f"company is {ctype}, campaign {business} needs {want}"
    if title and _NON_BUYER_TITLE.search(title):
        return "mismatch", f"title '{title[:60]}' does not buy {business}"
    return "fit", f"company is {ctype}"


# ---------------------------------------------------------------------------
# store
# ---------------------------------------------------------------------------
def _db(client=None):
    if client is None:
        from database import get_client
        client = get_client()
    return client["email_automation"]


def _relationship(db, name: str, domain: str) -> Optional[str]:
    keys = [k for k in (normalise_domain(domain), (name or "").strip().lower()) if k]
    if not keys:
        return None
    r = db["party_relationships"].find_one({"key": {"$in": keys},
                                            "relationship": {"$in": list(EXCLUDED_RELATIONSHIPS)}},
                                           {"relationship": 1})
    return (r or {}).get("relationship")


def lookup(name: str, domain: str = "", client=None) -> Optional[Dict[str, Any]]:
    """The company's type document, or None."""
    key = company_key(name, domain)
    if not key:
        return None
    db = _db(client)
    col = db[COLLECTION]
    doc = col.find_one({"_id": key})
    if not doc and normalise_domain(domain) and name:
        # a lead without a domain may have queued it under its name
        doc = col.find_one({"_id": company_key(name)})
    rel = _relationship(db, name, domain)
    if doc and doc.get("type") in TYPES:
        return {**doc, "relationship": rel} if rel else doc
    st = seed_type(name, domain)
    now = datetime.utcnow()
    if st:
        col.update_one({"_id": key}, {"$set": {"type": st, "source": "seed", "name": name,
                                                "domain": normalise_domain(domain), "at": now}},
                       upsert=True)
        return {"_id": key, "type": st, "source": "seed", "relationship": rel,
                "name": name, "domain": normalise_domain(domain)}
    return {"_id": key, "relationship": rel} if rel else None


def check(business: str, name: str, domain: str = "", title: str = "", client=None) -> Tuple[str, str]:
    """(verdict, reason) for sending this campaign to someone at this company."""
    try:
        doc = lookup(name, domain, client=client)
    except Exception as e:  # the store being down is not a verdict on the lead
        logger.warning("company_fit lookup failed for %r: %s", name, e)
        return "unknown", f"company lookup failed: {e}"[:200]
    return decide(doc, business, title)


def set_type(name: str, domain: str, ctype: str, source: str = "manual", evidence: str = "",
             client=None) -> Dict[str, Any]:
    """Record a company's type (manual overrides are never replaced by a lookup)
    and re-basket that company's leads."""
    if ctype not in TYPES:
        raise ValueError(f"type must be one of {TYPES}")
    db = _db(client)
    key = company_key(name, domain)
    now = datetime.utcnow()
    db[COLLECTION].update_one({"_id": key}, {"$set": {
        "type": ctype, "source": source, "evidence": evidence[:300], "status": "done",
        "name": name, "domain": normalise_domain(domain), "at": now}}, upsert=True)
    return {"rebasketed": rebasket_company(db, name, domain, ctype)}


def _company_ors(name: str, domain: str) -> List[Dict[str, Any]]:
    """leads_enriched clauses matching every lead at this company."""
    ors: List[Dict[str, Any]] = []
    d = normalise_domain(domain)
    if d:
        ors.append({"company_domain": d})
    if name and len(name.strip()) >= 2:
        rx = {"$regex": f"^\\s*{re.escape(name.strip())}\\s*$", "$options": "i"}
        ors += [{"company_name": rx}, {"company": rx}]
    return ors


def set_relationship(name: str, domain: str, relationship: Optional[str],
                     client=None) -> Optional[str]:
    """Record that this company is our vendor/client (None clears what was set
    here), as a person said on a lead's ICP. A company with a relationship is
    never cold-mailed (decide()). The relationship now in force is copied onto
    the company's leads as company_relationship for the ICP column."""
    if relationship is not None and relationship not in EXCLUDED_RELATIONSHIPS:
        raise ValueError(f"relationship must be one of {EXCLUDED_RELATIONSHIPS}")
    db = _db(client)
    col = db["party_relationships"]
    keys = [k for k in (normalise_domain(domain), (name or "").strip().lower()) if k]
    now = datetime.utcnow()
    for k in keys:
        if relationship:
            col.update_one({"key": k}, {"$set": {"key": k, "relationship": relationship, "name": name,
                                                 "source": "leads_icp", "at": now}}, upsert=True)
        else:
            col.delete_many({"key": k, "source": "leads_icp"})
    rel = _relationship(db, name, domain)
    ors = _company_ors(name, domain)
    if ors:
        upd = {"$set": {"company_relationship": rel}} if rel else {"$unset": {"company_relationship": ""}}
        db["leads_enriched"].update_many({"$or": ors}, upd)
    return rel


def rebasket_company(db, name: str, domain: str, ctype: str) -> int:
    """Put every lead at this company in the basket its type gives (E when the
    company fits no campaign). The periodic enrollment sync picks them up."""
    basket = BASKET_FOR_TYPE.get(ctype, "E")
    names = {"A": "Survey Fieldwork", "B": "Cogentix Research", "C": "BIMwave", "E": "Nurture / Unqualified"}
    tags = {"A": ["survey_fieldwork"], "B": ["cogentix"], "C": ["bimwave"], "E": ["nurture"]}
    ors = _company_ors(name, domain)
    if not ors:
        return 0
    seg = {"A": "survey_fieldwork", "B": "cogentix", "C": "bimwave"}.get(basket)
    r = db["leads_enriched"].update_many({"$or": ors}, {"$set": {
        "company_icp_type": ctype, "classification_basket": basket,
        "classification_basket_name": names[basket], "icp_tags": tags[basket],
        "icp_segment": seg, "classification_confidence": "High",
        "classified_by": "company_fit", "classified_at": datetime.utcnow()}})
    # The AI pass's REVIEW means "the title alone could not tell"; the company
    # now tells. A person-level REJECT stays.
    bucket = {"A": "SFW", "B": "COGENTIX_RESEARCH", "C": "BIM"}.get(basket)
    if bucket:
        db["leads_enriched"].update_many({"$or": ors, "outreach_bucket": "REVIEW"},
                                         {"$set": {"outreach_bucket": bucket}})
    return r.modified_count


_WEBMAIL = {"gmail.com", "yahoo.com", "yahoo.co.in", "outlook.com", "hotmail.com", "live.com",
            "icloud.com", "aol.com", "rediffmail.com", "protonmail.com", "zoho.com", "gmx.com",
            "yandex.com", "mail.com", "msn.com", "me.com", "ymail.com"}


def ensure_indexes(client=None) -> None:
    db = _db(client)
    db[COLLECTION].create_index([("status", 1), ("priority", -1), ("queued_at", 1)])
    db["leads_enriched"].create_index("company_domain")
