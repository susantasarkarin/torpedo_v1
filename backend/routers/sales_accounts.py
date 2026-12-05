"""
Sales Accounts Router
Manages accounts specifically for the Sales module (separate from Finance/Operations)
"""

from fastapi import APIRouter, HTTPException, Body, Query
from pydantic import BaseModel
from typing import List, Optional, Any, Dict
from bson import ObjectId
from datetime import datetime
import logging


logger = logging.getLogger(__name__)

# Shared MongoDB serialization (ObjectId/datetime -> JSON) — consolidated
# from per-router copies into backend/utils.py.
from utils import serialize_doc, serialize_docs
from db import legacy, finance

router = APIRouter(prefix="/sales", tags=["Sales Accounts"])

# MongoDB connection (db.py handles; shared client pair)
# Sales accounts stored in email_automation database (same as leads, contacts)
db = legacy()
accounts_collection = db["sales_accounts"]

# Joined-in modules for the account 360 view.
finance_db = finance()
customers_collection = finance_db["customers"]
invoices_collection = finance_db["invoices"]
estimates_collection = finance_db["estimates"]

# Operations lives in the same email_automation database.
projects_collection = db["projects"]
clients_collection = db["clients"]
contacts_collection = db["contacts"]
leads_collection = db["leads_enriched"]

# ========================
# Pydantic Models
# ========================

class SalesAccountCreate(BaseModel):
    account_name: str
    company_name: Optional[str] = None
    industry: Optional[str] = None
    website: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    country: Optional[str] = None
    notes: Optional[str] = None
    status: Optional[str] = "active"  # active, inactive, prospect
    # Company details (auto-filled from leads)
    employee_count: Optional[str] = None
    employee_count_range: Optional[str] = None
    revenue_range: Optional[str] = None
    company_type: Optional[str] = None
    company_linkedin_url: Optional[str] = None
    # Links to other modules
    linked_operations_client_id: Optional[str] = None
    linked_finance_customer_id: Optional[str] = None
    created_from_lead_id: Optional[str] = None
    contact_ids: Optional[List[str]] = []

class SalesAccountUpdate(BaseModel):
    account_name: Optional[str] = None
    company_name: Optional[str] = None
    industry: Optional[str] = None
    website: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    country: Optional[str] = None
    notes: Optional[str] = None
    status: Optional[str] = None
    employee_count: Optional[str] = None
    employee_count_range: Optional[str] = None
    revenue_range: Optional[str] = None
    company_type: Optional[str] = None
    company_linkedin_url: Optional[str] = None
    linked_operations_client_id: Optional[str] = None
    linked_finance_customer_id: Optional[str] = None
    contact_ids: Optional[List[str]] = None

# ========================
# Sales Accounts Endpoints
# ========================

@router.get("/accounts")
def get_all_sales_accounts(
    status: Optional[str] = Query(None, description="Filter by status"),
    search: Optional[str] = Query(None, description="Search by name/company"),
    limit: int = Query(0, ge=0, le=1000, description="Chunk size (0 = all, for legacy callers)"),
    skip: int = Query(0, ge=0, description="Records to skip (chunked loading)"),
):
    """Get sales accounts. Pass limit/skip to load in chunks."""
    try:
        query = {}
        if status:
            query["status"] = status
        if search:
            query["$or"] = [
                {"account_name": {"$regex": search, "$options": "i"}},
                {"company_name": {"$regex": search, "$options": "i"}},
                {"email": {"$regex": search, "$options": "i"}}
            ]

        cursor = accounts_collection.find(query).sort("created_at", -1)
        if skip:
            cursor = cursor.skip(skip)
        if limit:
            cursor = cursor.limit(limit)
        rows = [serialize_doc(acc) for acc in cursor]
        _annotate_parents(rows)
        return rows
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ========================
# Parent company + offices
# ========================
# Owner 2026-12-05: one parent account per company (e.g. Ipsos) with its
# country offices as linked accounts. The link lives on the CRM spine:
# crm_db.accounts.parent_account_id. The Accounts page groups offices under
# their parent, and a parent's page rolls up its offices' RFQs, invoices,
# projects and people.

def _crm_accounts():
    from app.services import crm_service
    return crm_service._col("accounts")


def _live_spine_filter() -> Dict[str, Any]:
    return {"deleted_at": None, "status": {"$nin": ["merged", "deleted"]}}


def _annotate_parents(rows: List[Dict[str, Any]]) -> None:
    """Add parent_* and office_count to Sales Accounts rows (by crm_account_id)."""
    crm_ids = [r.get("crm_account_id") for r in rows if r.get("crm_account_id")]
    if not crm_ids:
        return
    col = _crm_accounts()
    oids = [ObjectId(x) for x in crm_ids if ObjectId.is_valid(str(x))]
    parent_of = {str(d["_id"]): d.get("parent_account_id")
                 for d in col.find({"_id": {"$in": oids}}, {"parent_account_id": 1})}
    office_count: Dict[str, int] = {}
    for d in col.aggregate([
        {"$match": {**_live_spine_filter(), "parent_account_id": {"$in": [str(x) for x in crm_ids]}}},
        {"$group": {"_id": "$parent_account_id", "n": {"$sum": 1}}},
    ]):
        office_count[str(d["_id"])] = d["n"]
    parent_ids = {p for p in parent_of.values() if p}
    parent_rows = {str(d.get("crm_account_id")): d for d in accounts_collection.find(
        {"crm_account_id": {"$in": list(parent_ids)}}, {"account_name": 1, "crm_account_id": 1})}
    parent_names = {str(d["_id"]): d.get("name") for d in col.find(
        {"_id": {"$in": [ObjectId(p) for p in parent_ids if ObjectId.is_valid(p)]}}, {"name": 1})}
    for r in rows:
        cid = str(r.get("crm_account_id") or "")
        p = parent_of.get(cid)
        if p:
            r["parent_crm_account_id"] = p
            r["parent_account_name"] = (parent_rows.get(p) or {}).get("account_name") or parent_names.get(p)
            if parent_rows.get(p):
                r["parent_sales_account_id"] = str(parent_rows[p]["_id"])
        r["office_count"] = office_count.get(cid, 0)


def _account_group(crm_account_id: Optional[str]) -> List[Dict[str, Any]]:
    """The spine account and its live offices (children by parent_account_id)."""
    if not crm_account_id:
        return []
    col = _crm_accounts()
    proj = {"name": 1, "domain": 1, "root_domain": 1, "website": 1, "parent_account_id": 1}
    out = []
    if ObjectId.is_valid(str(crm_account_id)):
        me = col.find_one({"_id": ObjectId(str(crm_account_id))}, proj)
        if me:
            out.append(me)
    out += list(col.find({**_live_spine_filter(), "parent_account_id": str(crm_account_id)}, proj))
    return out


def _group_domains(group: List[Dict[str, Any]]) -> List[str]:
    doms = []
    for a in group:
        for f in ("root_domain", "domain", "website"):
            v = (a.get(f) or "").strip().lower()
            v = v.split("://")[-1].split("/")[0]
            v = v[4:] if v.startswith("www.") else v
            if v and "." in v and v not in doms:
                doms.append(v)
    return doms

@router.get("/accounts/{account_id}")
def get_sales_account(account_id: str):
    """Get a single sales account by ID"""
    try:
        account = accounts_collection.find_one({"_id": ObjectId(account_id)})
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")
        return serialize_doc(account)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/accounts")
def create_sales_account(account: SalesAccountCreate):
    """Create a new sales account"""
    try:
        account_data = account.dict()
        account_data["created_at"] = datetime.utcnow()
        account_data["updated_at"] = datetime.utcnow()
        
        result = accounts_collection.insert_one(account_data)
        account_data["_id"] = str(result.inserted_id)

        # Mirror into the canonical CRM spine (best-effort, non-fatal)
        try:
            from app.services.spine_connector import mirror_sales_account_to_spine
            spine_id = mirror_sales_account_to_spine(
                account_data.get("company_name") or account_data.get("account_name"),
                source_id=account_data["_id"],
                extra={"industry": account_data.get("industry")},
            )
            if spine_id:
                accounts_collection.update_one(
                    {"_id": ObjectId(account_data["_id"])},
                    {"$set": {"crm_account_id": spine_id}})
                account_data["crm_account_id"] = spine_id
        except Exception:
            pass

        return account_data
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.put("/accounts/{account_id}")
def update_sales_account(account_id: str, account: SalesAccountUpdate):
    """Update a sales account"""
    try:
        update_data = {k: v for k, v in account.dict().items() if v is not None}
        update_data["updated_at"] = datetime.utcnow()
        
        result = accounts_collection.update_one(
            {"_id": ObjectId(account_id)},
            {"$set": update_data}
        )
        
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Account not found")
        
        updated = accounts_collection.find_one({"_id": ObjectId(account_id)})
        return serialize_doc(updated)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.delete("/accounts/{account_id}")
def delete_sales_account(account_id: str):
    """Delete a sales account"""
    try:
        result = accounts_collection.delete_one({"_id": ObjectId(account_id)})
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="Account not found")
        return {"message": "Account deleted successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# ========================
# Account Linking Endpoints
# ========================

@router.post("/accounts/{account_id}/link-operations-client")
def link_operations_client(account_id: str, client_id: str = Body(..., embed=True)):
    """Link a sales account to an operations client"""
    try:
        result = accounts_collection.update_one(
            {"_id": ObjectId(account_id)},
            {"$set": {
                "linked_operations_client_id": client_id,
                "updated_at": datetime.utcnow()
            }}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Account not found")
        return {"message": "Operations client linked successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/accounts/{account_id}/link-finance-customer")
def link_finance_customer(account_id: str, customer_id: str = Body(..., embed=True)):
    """Link a sales account to a finance customer"""
    try:
        result = accounts_collection.update_one(
            {"_id": ObjectId(account_id)},
            {"$set": {
                "linked_finance_customer_id": customer_id,
                "updated_at": datetime.utcnow()
            }}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Account not found")
        return {"message": "Finance customer linked successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.delete("/accounts/{account_id}/unlink-operations-client")
def unlink_operations_client(account_id: str):
    """Unlink operations client from sales account"""
    try:
        result = accounts_collection.update_one(
            {"_id": ObjectId(account_id)},
            {"$set": {
                "linked_operations_client_id": None,
                "updated_at": datetime.utcnow()
            }}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Account not found")
        return {"message": "Operations client unlinked successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.delete("/accounts/{account_id}/unlink-finance-customer")
def unlink_finance_customer(account_id: str):
    """Unlink finance customer from sales account"""
    try:
        result = accounts_collection.update_one(
            {"_id": ObjectId(account_id)},
            {"$set": {
                "linked_finance_customer_id": None,
                "updated_at": datetime.utcnow()
            }}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Account not found")
        return {"message": "Finance customer unlinked successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ========================
# Account 360 Overview
# ========================

def _num(doc: Dict[str, Any], *keys: str) -> float:
    """
    First numeric value among `keys`.

    Finance documents came in from several importers and disagree on field
    names (total vs total_amount vs grand_total), so read tolerantly rather
    than silently reporting 0 for half the rows.
    """
    for key in keys:
        value = doc.get(key)
        if value is None:
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return 0.0


def _account_contacts(account: Dict[str, Any], domains: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """
    Contacts for an account. Sales Leads (leads_enriched) is the one source of
    people (owner 2026-12-05):

      1. account.contact_ids       -> leads_enriched (manually attached)
      2. leads_enriched.company_domain in the account's (and its offices')
         domains; people moved to Vendor Leads are left out
      3. the legacy email_automation.contacts lookups (kept for old rows)

    Deduplicated by lowercased email.
    """
    found: Dict[str, Dict[str, Any]] = {}

    def _add(doc: Dict[str, Any], origin: str) -> None:
        email = (doc.get("email") or "").strip().lower()
        key = email or str(doc.get("_id"))
        if key in found:
            return
        name = (
            doc.get("name")
            or " ".join(filter(None, [doc.get("firstName"), doc.get("lastName")])).strip()
            or " ".join(filter(None, [doc.get("first_name"), doc.get("last_name")])).strip()
            or email
        )
        found[key] = {
            "_id": str(doc.get("_id")),
            "name": name,
            "email": email,
            "phone": doc.get("phone"),
            "designation": doc.get("designation") or doc.get("title"),
            "linkedin": doc.get("linkedin") or doc.get("linkedin_url"),
            "country": doc.get("country") or doc.get("location"),
            "last_seen_date": doc.get("last_seen_date") or doc.get("last_email_date"),
            "company": doc.get("company_name"),
            "source": origin,
        }

    for cid in account.get("contact_ids", []) or []:
        try:
            doc = leads_collection.find_one({"_id": ObjectId(cid)})
        except Exception:
            continue
        if doc:
            _add(doc, "linked")

    if domains:
        for doc in leads_collection.find(
            {"company_domain": {"$in": domains}, "transferred_to_vendor_leads": {"$ne": True}},
            {"name": 1, "first_name": 1, "last_name": 1, "email": 1, "phone": 1, "title": 1,
             "linkedin_url": 1, "location": 1, "last_email_date": 1, "company_name": 1},
        ).sort("last_email_date", -1).limit(500):
            _add(doc, "sales_leads")

    company = account.get("company_name") or account.get("account_name") or ""
    normalized = account.get("normalized_name")

    if normalized:
        country = (account.get("country") or "").strip().lower()
        rel_key = f"{normalized}|{country}"
        for doc in contacts_collection.find(
            {f"account_relationships.{rel_key}": {"$exists": True}}
        ).limit(500):
            _add(doc, "email_pipeline")

    if company:
        for doc in contacts_collection.find(
            {"company": {"$regex": f"^{company.strip()}$", "$options": "i"}}
        ).limit(500):
            _add(doc, "company_match")

    return list(found.values())


@router.get("/accounts/{account_id}/overview")
def get_account_overview(account_id: str):
    """
    Account 360: the account plus everything hanging off it — contacts, RFQs
    from the CRM spine, the finance rollup, and operations projects.

    Every section is independently fault-tolerant: one module being down or
    unlinked degrades that panel to empty with a reason, rather than 500-ing
    the whole page.
    """
    try:
        oid = ObjectId(account_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid account id")
    # Either this page's own id or the CRM-spine account id — RFQs and other
    # spine records only know the latter, and link here with it.
    account = accounts_collection.find_one({"_id": oid}) or accounts_collection.find_one(
        {"crm_account_id": {"$in": [account_id, oid]}})

    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    overview: Dict[str, Any] = {
        "account": serialize_doc(account),
        "contacts": [],
        "rfqs": {"items": [], "stats": {}},
        "finance": {"linked": False},
        "operations": {"linked": False},
    }

    # --- Parent + offices (CRM spine) ------------------------------------
    crm_account_id = account.get("crm_account_id")
    group: List[Dict[str, Any]] = []
    try:
        group = _account_group(crm_account_id)
        rows = [overview["account"]]
        _annotate_parents(rows)
        office_rows = {str(d.get("crm_account_id")): d for d in accounts_collection.find(
            {"crm_account_id": {"$in": [str(a["_id"]) for a in group[1:]]}}, {"account_name": 1, "crm_account_id": 1})}
        overview["offices"] = [{
            "crm_account_id": str(a["_id"]), "name": a.get("name"),
            "sales_account_id": str(office_rows[str(a["_id"])]["_id"]) if str(a["_id"]) in office_rows else None,
        } for a in group[1:]]
    except Exception as e:
        logger.warning(f"Account {account_id}: office lookup failed: {e}")
        overview["offices"] = []
    group_ids = [str(a["_id"]) for a in group] or ([str(crm_account_id)] if crm_account_id else [])

    # --- Contacts -------------------------------------------------------
    try:
        overview["contacts"] = _account_contacts(account, _group_domains(group))
    except Exception as e:
        logger.warning(f"Account {account_id}: contact rollup failed: {e}")
        overview["contacts_error"] = str(e)

    # --- RFQs (CRM spine) -----------------------------------------------
    # sales_accounts rows carry crm_account_id once the spine reconcile has
    # run; without it there is no key to query opportunities by. A parent's
    # RFQs include its offices'.
    try:
        if group_ids:
            from app.services import spine_rfq

            items = []
            total = 0
            for gid in group_ids:
                part = spine_rfq.list_rfqs(account_id=gid, limit=200)
                items += part["rfqs"]
                total += part.get("total") or 0
            listing = {"rfqs": items, "total": total}
            by_state: Dict[str, int] = {}
            value_open = 0.0
            value_won = 0.0
            for r in items:
                state = r.get("state", "open")
                by_state[state] = by_state.get(state, 0) + 1
                amount = r.get("final_value") or 0
                try:
                    amount = float(amount)
                except (TypeError, ValueError):
                    amount = 0.0
                if state == "open":
                    value_open += amount
                elif state == "won":
                    value_won += amount

            overview["rfqs"] = {
                "items": items,
                "total": listing["total"],
                "stats": {
                    "by_state": by_state,
                    "open_value": value_open,
                    "won_value": value_won,
                },
            }
        else:
            overview["rfqs"]["reason"] = (
                "Account is not linked to the CRM spine yet — it gets a "
                "crm_account_id on the next spine reconcile."
            )
    except Exception as e:
        logger.warning(f"Account {account_id}: RFQ rollup failed: {e}")
        overview["rfqs"]["error"] = str(e)

    # --- Finance --------------------------------------------------------
    # Finance customers link to the spine by crm_account_id; the manual
    # linked_finance_customer_id still counts. A parent includes its offices'.
    customer_ids: List[str] = []
    try:
        customers = []
        manual = account.get("linked_finance_customer_id")
        if manual and ObjectId.is_valid(str(manual)):
            c0 = customers_collection.find_one({"_id": ObjectId(str(manual))})
            if c0:
                customers.append(c0)
        if group_ids:
            customers += list(customers_collection.find(
                {"crm_account_id": {"$in": group_ids}, "is_deleted": {"$ne": True}}))
        seen_c = set()
        customers = [c for c in customers if not (str(c["_id"]) in seen_c or seen_c.add(str(c["_id"])))]
        customer_ids = [str(c["_id"]) for c in customers]
        customer = customers[0] if customers else None

        if customer:
            invoices = list(
                invoices_collection.find({"customer_id": {"$in": customer_ids}, "is_deleted": {"$ne": True}})
                .sort("invoice_date", -1)
                .limit(200)
            )
            estimates = list(
                estimates_collection.find({"customer_id": {"$in": customer_ids}})
                .sort("created_at", -1)
                .limit(100)
            )

            billed = sum(_num(i, "total_amount", "total", "grand_total", "amount") for i in invoices)
            outstanding = sum(_num(i, "balance_due", "balance", "due_amount") for i in invoices)

            overview["finance"] = {
                "linked": True,
                "customer": serialize_doc(customer),
                "customers": [{"_id": str(c["_id"]), "name": c.get("name")} for c in customers],
                "invoices": serialize_docs(invoices),
                "estimates": serialize_docs(estimates),
                "totals": {
                    "invoice_count": len(invoices),
                    "estimate_count": len(estimates),
                    "lifetime_billed": billed,
                    "outstanding": outstanding,
                    "collected": billed - outstanding,
                },
            }
        else:
            overview["finance"]["reason"] = "No finance customer is linked to this account yet."
    except Exception as e:
        logger.warning(f"Account {account_id}: finance rollup failed: {e}")
        overview["finance"]["error"] = str(e)

    # --- Operations -----------------------------------------------------
    # Projects link by finance customer (finance_customer_id / customer_id) or
    # by the RFQ they came from (opportunity_id). email_automation.clients,
    # the old operations-client link, is empty.
    try:
        opp_ids = [str(r.get("_id")) for r in overview["rfqs"].get("items", []) if r.get("_id")]
        ors: List[Dict[str, Any]] = []
        if customer_ids:
            ors += [{"finance_customer_id": {"$in": customer_ids}}, {"customer_id": {"$in": customer_ids}}]
        if opp_ids:
            ors.append({"opportunity_id": {"$in": opp_ids}})
        projects = list(projects_collection.find(
            {"$or": ors, "is_deleted": {"$ne": True}}).sort("projectLaunchDate", -1).limit(200)) if ors else []

        if projects:
            for p in projects:
                p.setdefault("name", p.get("projectName"))
                p.setdefault("status", p.get("projectStatus") or p.get("lifecycle_status"))
                p.setdefault("created_at", p.get("projectLaunchDate") or p.get("createdAt"))
            by_status: Dict[str, int] = {}
            for p in projects:
                key = p.get("status") or "unknown"
                by_status[key] = by_status.get(key, 0) + 1

            overview["operations"] = {
                "linked": True,
                "client": None,
                "projects": serialize_docs(projects),
                "totals": {
                    "project_count": len(projects),
                    "by_status": by_status,
                },
            }
        else:
            overview["operations"]["reason"] = "No projects found for this account's RFQs or finance customers."
    except Exception as e:
        logger.warning(f"Account {account_id}: operations rollup failed: {e}")
        overview["operations"]["error"] = str(e)

    return overview


# ========================
# Account Contacts Endpoints
# ========================

@router.get("/accounts/{account_id}/contacts")
def get_account_contacts(account_id: str):
    """Get all contacts (leads) linked to a sales account"""
    try:
        account = accounts_collection.find_one({"_id": ObjectId(account_id)})
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")
        
        contact_ids = account.get("contact_ids", [])
        if not contact_ids:
            return {"account_id": account_id, "contacts": [], "total": 0}
        
        # Fetch contacts from leads_enriched collection
        leads_collection = db["leads_enriched"]
        contacts = []
        for cid in contact_ids:
            try:
                contact = leads_collection.find_one({"_id": ObjectId(cid)})
                if contact:
                    contacts.append(serialize_doc(contact))
            except Exception:
                pass
        
        return {
            "account_id": account_id,
            "account_name": account.get("account_name"),
            "contacts": contacts,
            "total": len(contacts)
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/accounts/{account_id}/contacts/{contact_id}")
def add_contact_to_account(account_id: str, contact_id: str):
    """Add a contact (lead) to a sales account"""
    try:
        # Verify account exists
        account = accounts_collection.find_one({"_id": ObjectId(account_id)})
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")
        
        # Verify contact exists
        leads_collection = db["leads_enriched"]
        contact = leads_collection.find_one({"_id": ObjectId(contact_id)})
        if not contact:
            raise HTTPException(status_code=404, detail="Contact not found")
        
        # Add contact to account
        accounts_collection.update_one(
            {"_id": ObjectId(account_id)},
            {"$addToSet": {"contact_ids": contact_id}, "$set": {"updated_at": datetime.utcnow()}}
        )
        
        # Update contact with account_id
        leads_collection.update_one(
            {"_id": ObjectId(contact_id)},
            {"$set": {"account_id": account_id, "updated_at": datetime.utcnow()}}
        )
        
        return {"message": "Contact added to account successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/accounts/{account_id}/contacts/{contact_id}")
def remove_contact_from_account(account_id: str, contact_id: str):
    """Remove a contact from a sales account"""
    try:
        result = accounts_collection.update_one(
            {"_id": ObjectId(account_id)},
            {"$pull": {"contact_ids": contact_id}, "$set": {"updated_at": datetime.utcnow()}}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Account not found")
        
        # Remove account_id from contact
        leads_collection = db["leads_enriched"]
        leads_collection.update_one(
            {"_id": ObjectId(contact_id)},
            {"$unset": {"account_id": ""}, "$set": {"updated_at": datetime.utcnow()}}
        )
        
        return {"message": "Contact removed from account successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
