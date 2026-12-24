"""
Finance Router - Complete CRUD endpoints for the Finance Module
Handles: Customers, Vendors, Items, Invoices, Bills, Purchase Orders, Expenses, Payments
"""

from fastapi import APIRouter, Depends, HTTPException, Body, Path, Query, UploadFile, File, Request
from fastapi.responses import StreamingResponse, Response
from pymongo import MongoClient
from bson import ObjectId
from datetime import datetime, timedelta
from typing import List, Dict, Any, Optional
import os
import csv
import io
import logging
from dotenv import load_dotenv

def _get_pooled_client():
    """The process-wide pooled MongoClient (backend/database.py)."""
    from database import get_client
    return get_client()


logger = logging.getLogger(__name__)

# Shared MongoDB serialization (ObjectId/datetime -> JSON) — consolidated from
# per-router copies into backend/utils.py.
from utils import serialize_doc, serialize_docs
import finance_ledger as ledger

# RBAC imports for permission enforcement
try:
    from ..rbac.decorators import require_permission, require_any_permission
    from ..rbac.permissions import Permissions
except ImportError:
    try:
        from rbac.decorators import require_permission, require_any_permission
        from rbac.permissions import Permissions
    except ImportError:
        # Fallback: RBAC not available, create no-op decorators
        def require_permission(perm):
            def decorator(func):
                return func
            return decorator
        def require_any_permission(*perms):
            def decorator(func):
                return func
            return decorator
        class Permissions:
            FINANCE_INVOICE_READ = "finance.invoice.read"
            FINANCE_INVOICE_CREATE = "finance.invoice.create"
            FINANCE_INVOICE_UPDATE = "finance.invoice.update"
            FINANCE_INVOICE_DELETE = "finance.invoice.delete"
            FINANCE_BILL_READ = "finance.bill.read"
            FINANCE_BILL_CREATE = "finance.bill.create"
            FINANCE_BILL_UPDATE = "finance.bill.update"
            FINANCE_BILL_DELETE = "finance.bill.delete"
            FINANCE_PAYMENT_READ = "finance.payment.read"
            FINANCE_PAYMENT_CREATE = "finance.payment.create"
            ADMIN_ALL = "admin.*"

load_dotenv()

# ----------------------------
# Router Setup
# ----------------------------
# Session auth on every /finance/* route.
#
# This shipped OFF behind FINANCE_AUTH_ENABLED while several finance pages sent
# no Authorization header (PaymentsPage, VendorsPage, PurchaseOrdersPage,
# ItemsPage, ExpensesPage). Verified 2026-09-01: all twelve finance pages now go
# through utils/api.js `authFetch`, and the three remaining raw fetches
# (Finance.jsx dashboard, ClientsPage delete, RFQ customer list) set the header
# themselves. The migration is done, so the gate is ON by default (TOR-03).
#
# The env var remains as an escape hatch: FINANCE_AUTH_ENABLED=false restores
# the old open behaviour with a restart, no redeploy. Do not leave it off — the
# whole ledger, including customer PII, is world-readable in that state.
FINANCE_AUTH_ENABLED = os.getenv("FINANCE_AUTH_ENABLED", "true").lower() in ("1", "true", "yes")

_finance_deps = []
if FINANCE_AUTH_ENABLED:
    from session_state import verify_session
    _finance_deps.append(Depends(verify_session))
    logger.info("[finance] session auth enabled on /finance/*")
else:
    logger.error(
        "[finance] session auth DISABLED - /finance/* is publicly readable, "
        "including customer PII. Unset FINANCE_AUTH_ENABLED to restore the gate."
    )

router = APIRouter(prefix="/finance", tags=["Finance"], dependencies=_finance_deps)

# ----------------------------
# MongoDB Connection
# ----------------------------
MONGO_URI = os.getenv("MONGO_URI")
# Shared pooled client (TOR-12): this module built its own
# MongoClient at import time. 101 modules did, each with a pool of
# up to 100 connections on a 2 GB box shared with mongod.
client = _get_pooled_client()
finance_db = client["finance_db"]

# Collections
customers_collection = finance_db["customers"]
vendors_collection = finance_db["vendors"]
items_collection = finance_db["items"]
estimates_collection = finance_db["estimates"]
invoices_collection = finance_db["invoices"]
bills_collection = finance_db["bills"]
purchase_orders_collection = finance_db["purchase_orders"]
expenses_collection = finance_db["expenses"]
payments_received_collection = finance_db["payments_received"]
payments_made_collection = finance_db["payments_made"]

# Sources that mark a customer record as auto-imported rather than a real
# client. Several pipelines mine mailboxes and RFQs for company/person names
# and write them straight into finance_db.customers, which is what filled the
# Operations > Clients list with lead names. Counts observed on prod
# 2026-08-08 (2,317 customers total, of which only 55 carry no source):
#   mail_pool_ai ................. 1,404
#   rfq_auto_import ................ 477   (crm_promote.py RFQ-sender promotion)
#   mail_segregation_auto_import ... 381
#   contact_autosync ................. 0   (legacy POST /contacts/ path, removed)
# Records are kept, never deleted, and remain visible under the default
# ?origin=all for finance and CRM lookups. `$nin` also matches documents with
# no `source` field at all, so genuine clients are always included.
# Sources of records that are real billing customers (None = no source:
# entered by hand or imported from the books).
BILLING_SOURCES = [None, "rfq_won", "manual", "zoho_import"]

NON_CLIENT_SOURCES = [
    "mail_pool_ai",
    "rfq_auto_import",
    "mail_segregation_auto_import",
    "contact_autosync",
]

# email_automation DB for contacts linking
email_automation_db = client["email_automation"]
contacts_collection = email_automation_db["contacts"]

print("✅ Finance collections initialized")


# ----------------------------
# Helper Functions
# ----------------------------
# Numbers come from finance_db.counters (atomic, seeded from the highest number
# already used), not from a document count: a count repeats after a delete and
# two saves at once got the same number. `offset` is kept for old callers.
counters_collection = finance_db["counters"]


def generate_invoice_number(offset: int = 0, branch: Optional[str] = None,
                            on: Optional[datetime] = None) -> str:
    """Issued invoice number in the company's series, e.g. CR/26-27/033
    (Indian FY, restarts every April; continues after CR/2627/NNN)."""
    return ledger.next_invoice_number(invoices_collection, counters_collection, branch, on)


def generate_draft_number(offset: int = 0) -> str:
    """Drafts get a DRAFT- number; the series number is issued when the invoice
    leaves draft, so unsent drafts never burn or clash with a Zoho number."""
    return ledger.next_simple_number(invoices_collection, counters_collection, "invoice_number", "DRAFT")


def generate_estimate_number(offset: int = 0) -> str:
    return ledger.next_simple_number(estimates_collection, counters_collection, "estimate_number", "EST")


def generate_bill_number(offset: int = 0) -> str:
    return ledger.next_simple_number(bills_collection, counters_collection, "bill_number", "BILL")


def generate_po_number(offset: int = 0) -> str:
    return ledger.next_simple_number(purchase_orders_collection, counters_collection, "po_number", "PO")


def generate_expense_number(offset: int = 0) -> str:
    return ledger.next_simple_number(expenses_collection, counters_collection, "expense_number", "EXP")


def generate_payment_number(prefix: str = "PMT", offset: int = 0) -> str:
    col = payments_made_collection if prefix == "PAY" else payments_received_collection
    return ledger.next_simple_number(col, counters_collection, "payment_number", prefix)


def generate_sku(offset: int = 0) -> str:
    """Generate unique SKU for items (offset for batched imports)"""
    count = items_collection.estimated_document_count() + 1 + offset
    return f"SKU-{str(count).zfill(5)}"


# ============== CSV IMPORT BATCH HELPERS ==============
# Per-row find_one + insert_one made large CSV imports take minutes and time
# out at the proxy (HTTP 524). Imports now prefetch existing keys with one
# $in query and flush rows with one insert_many.

def _existing_values(collection, field: str, values) -> set:
    """One query returning the subset of `values` already present in `field`."""
    vals = [v for v in set(values) if v]
    if not vals:
        return set()
    return {doc.get(field) for doc in collection.find({field: {"$in": vals}}, {field: 1})}


def _flush_import(collection, docs: list) -> int:
    """Insert collected import docs in one unordered insert_many."""
    if not docs:
        return 0
    result = collection.insert_many(docs, ordered=False)
    return len(result.inserted_ids)


def _mirror_parties_after_import(collection, docs: list, party: str) -> None:
    """
    Mirror freshly imported customers/vendors into the canonical CRM spine
    and stamp crm_account_id back-references onto the legacy docs
    (best-effort, non-fatal). party: client|vendor.
    """
    try:
        if not docs:
            return
        from app.services.spine_connector import mirror_finance_parties_bulk
        mapping = mirror_finance_parties_bulk(
            [d.get("name", "") for d in docs], party,
            source=f"finance_{party}_import")
        for name, account_id in mapping.items():
            collection.update_many(
                {"name": name, "crm_account_id": {"$exists": False}},
                {"$set": {"crm_account_id": account_id}})
    except Exception as e:
        logger.warning(f"[spine] post-import party mirror skipped: {e}")


def generate_customer_number(offset: int = 0) -> str:
    """Generate unique customer number based on highest existing number"""
    # Find the highest existing customer number
    last_customer = customers_collection.find_one(
        {"customer_number": {"$regex": r"^CUST-\d+$"}},
        sort=[("customer_number", -1)]
    )
    if last_customer and last_customer.get("customer_number"):
        # Extract the number part and increment
        try:
            last_num = int(last_customer["customer_number"].replace("CUST-", ""))
            return f"CUST-{str(last_num + 1 + offset).zfill(5)}"
        except ValueError:
            pass
    # Fallback: count + 1
    count = customers_collection.count_documents({}) + 1 + offset
    return f"CUST-{str(count).zfill(5)}"


def generate_vendor_number(offset: int = 0) -> str:
    """Generate unique vendor number based on highest existing number"""
    # Find the highest existing vendor number
    last_vendor = vendors_collection.find_one(
        {"vendor_number": {"$regex": r"^VEND-\d+$"}},
        sort=[("vendor_number", -1)]
    )
    if last_vendor and last_vendor.get("vendor_number"):
        # Extract the number part and increment
        try:
            last_num = int(last_vendor["vendor_number"].replace("VEND-", ""))
            return f"VEND-{str(last_num + 1 + offset).zfill(5)}"
        except ValueError:
            pass
    # Fallback: count + 1
    count = vendors_collection.count_documents({}) + 1 + offset
    return f"VEND-{str(count).zfill(5)}"


# ----------------------------
# Validation Helpers
# ----------------------------
import re




def validate_email(email: str) -> bool:
    """Validate email format"""
    if not email:
        return True  # Email is optional
    email_regex = r'^[^\s@]+@[^\s@]+\.[^\s@]+$'
    return bool(re.match(email_regex, email))


def validate_phone(phone: str) -> bool:
    """Validate phone number format - accepts any reasonable phone format"""
    if not phone:
        return True  # Phone is optional
    # Remove common separators and whitespace
    phone_clean = phone.replace(" ", "").replace("-", "").replace("(", "").replace(")", "").replace(".", "")
    # Accept any phone number with at least 7 digits (allowing country codes like +1, +44, +91, etc.)
    phone_regex = r'^\+?[0-9]{7,15}$'
    return bool(re.match(phone_regex, phone_clean))


def validate_gstin(gstin: str) -> bool:
    """Validate GSTIN format"""
    if not gstin:
        return True  # GSTIN can be optional
    gstin_regex = r'^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$'
    return bool(re.match(gstin_regex, gstin))


def validate_pan(pan: str) -> bool:
    """Validate PAN format"""
    if not pan:
        return True  # PAN is optional
    pan_regex = r'^[A-Z]{5}[0-9]{4}[A-Z]{1}$'
    return bool(re.match(pan_regex, pan))


def validate_ifsc(ifsc: str) -> bool:
    """Validate IFSC code format"""
    if not ifsc:
        return True  # IFSC is optional
    ifsc_regex = r'^[A-Z]{4}0[A-Z0-9]{6}$'
    return bool(re.match(ifsc_regex, ifsc))


def is_gstin_required(gst_treatment: str) -> bool:
    """Check if GSTIN is required based on GST treatment"""
    return gst_treatment in ["registered_regular", "registered_composition"]


# ----------------------------
# CSV Column Mapping Helper
# ----------------------------
def normalize_column_name(col: str) -> str:
    """Normalize column name for flexible matching"""
    if not col:
        return ""
    # Convert to lowercase, replace spaces/special chars with underscore
    normalized = col.lower().strip()
    normalized = re.sub(r'[\s\-\.\/\(\)]+', '_', normalized)
    normalized = re.sub(r'_+', '_', normalized)
    normalized = normalized.strip('_')
    return normalized


def map_csv_columns(row: dict, column_mappings: dict) -> dict:
    """
    Map CSV columns to expected field names using flexible matching.
    column_mappings: dict of {expected_field: [list of possible column names]}
    """
    result = {}
    
    # Normalize all keys in the row
    normalized_row = {}
    original_keys = {}
    for key, value in row.items():
        norm_key = normalize_column_name(key)
        normalized_row[norm_key] = value
        original_keys[norm_key] = key
    
    for field, possible_names in column_mappings.items():
        # Try each possible column name
        value = None
        for name in possible_names:
            norm_name = normalize_column_name(name)
            if norm_name in normalized_row:
                value = normalized_row[norm_name]
                break
        result[field] = value if value is not None else ""
    
    return result


# Column mappings for different entity types
CUSTOMER_COLUMN_MAPPINGS = {
    "name": ["name", "customer_name", "customer", "company", "company_name", "client_name", "client"],
    "customer_type": ["customer_type", "type", "customer type", "cust_type"],
    "company_name": ["company_name", "company", "organization", "org_name", "organisation"],
    "email": ["email", "email_address", "e-mail", "mail", "customer_email", "email id", "emailid"],
    "phone": ["phone", "phone_number", "mobile", "contact", "telephone", "tel", "mobile_number", "contact_number"],
    "gst_treatment": ["gst_treatment", "gst treatment", "gst_type", "tax_type"],
    "gstin": ["gstin", "gst_number", "gst_no", "gst", "gst number", "gstin_number"],
    "pan": ["pan", "pan_number", "pan_no", "pan number"],
    "billing_address_line1": ["billing_address_line1", "billing_address", "address", "address_line1", "street", "billing address"],
    "billing_address_city": ["billing_address_city", "city", "billing_city"],
    "billing_address_state": ["billing_address_state", "state", "billing_state"],
    "billing_address_pincode": ["billing_address_pincode", "pincode", "zip", "postal_code", "zip_code", "billing_pincode"],
    "payment_terms": ["payment_terms", "payment terms", "terms", "credit_days", "credit days"],
    "credit_limit": ["credit_limit", "credit limit", "credit"],
    "currency": ["currency", "currency_code", "curr"],
    "opening_balance": ["opening_balance", "opening balance", "balance", "open_balance"],
    "status": ["status", "customer_status", "active"],
    "notes": ["notes", "remarks", "comments", "description"],
}

VENDOR_COLUMN_MAPPINGS = {
    "name": ["name", "vendor_name", "vendor", "supplier_name", "supplier", "company_name", "company"],
    "vendor_type": ["vendor_type", "type", "supplier_type"],
    "company_name": ["company_name", "company", "organization", "org_name"],
    "email": ["email", "email_address", "e-mail", "mail", "vendor_email"],
    "phone": ["phone", "phone_number", "mobile", "contact", "telephone", "tel"],
    "gst_treatment": ["gst_treatment", "gst treatment", "gst_type"],
    "gstin": ["gstin", "gst_number", "gst_no", "gst", "gst number"],
    "pan": ["pan", "pan_number", "pan_no"],
    "billing_address_line1": ["billing_address_line1", "billing_address", "address", "address_line1", "street"],
    "billing_address_city": ["billing_address_city", "city", "billing_city"],
    "billing_address_state": ["billing_address_state", "state", "billing_state"],
    "billing_address_pincode": ["billing_address_pincode", "pincode", "zip", "postal_code"],
    "bank_name": ["bank_name", "bank", "bank name"],
    "account_number": ["account_number", "account_no", "account", "acc_number", "acc_no"],
    "ifsc_code": ["ifsc_code", "ifsc", "ifsc code"],
    "payment_terms": ["payment_terms", "payment terms", "terms"],
    "currency": ["currency", "currency_code"],
    "opening_balance": ["opening_balance", "opening balance", "balance"],
    "status": ["status", "vendor_status", "active"],
    "notes": ["notes", "remarks", "comments"],
}

INVOICE_COLUMN_MAPPINGS = {
    "invoice_number": ["invoice_number", "invoice_no", "invoice no", "invoice#", "inv_number", "inv_no", "invoice"],
    "customer_name": ["customer_name", "customer", "client_name", "client", "company_name", "company", "bill_to"],
    "invoice_date": ["invoice_date", "date", "inv_date", "invoice date", "created_date"],
    "due_date": ["due_date", "due", "payment_date", "due date", "payment due"],
    "currency_code": ["currency_code", "currency", "curr"],
    "subtotal": ["subtotal", "sub_total", "sub total", "amount_before_tax"],
    "tax_amount": ["tax_amount", "tax", "gst", "tax_total", "total_tax"],
    "discount_type": ["discount_type", "discount type"],
    "discount_value": ["discount_value", "discount", "disc"],
    "total": ["total", "total_amount", "grand_total", "amount", "invoice_amount", "invoice total"],
    "balance_due": ["balance_due", "balance", "due_amount", "outstanding"],
    "status": ["status", "invoice_status", "inv_status"],
    "payment_status": ["payment_status", "paid_status", "payment status"],
    "po_reference": ["po_reference", "po_number", "po", "purchase_order", "po reference"],
    "notes": ["notes", "remarks", "comments", "description", "memo"],
}

ESTIMATE_COLUMN_MAPPINGS = {
    "estimate_number": ["estimate_number", "estimate_no", "estimate no", "estimate#", "est_number", "est_no", "estimate", "quote_number", "quote"],
    "customer_name": ["customer_name", "customer", "client_name", "client", "company_name", "company", "bill_to"],
    "estimate_date": ["estimate_date", "date", "est_date", "estimate date", "created_date", "quote_date"],
    "expiry_date": ["expiry_date", "expiry", "valid_until", "valid_till", "expiry date", "expires"],
    "reference": ["reference", "ref", "reference_number", "ref_no"],
    "currency_code": ["currency_code", "currency", "curr"],
    "subtotal": ["subtotal", "sub_total", "sub total", "amount_before_tax"],
    "tax_amount": ["tax_amount", "tax", "gst", "tax_total", "total_tax"],
    "discount_type": ["discount_type", "discount type"],
    "discount_value": ["discount_value", "discount", "disc"],
    "total": ["total", "total_amount", "grand_total", "amount", "estimate_amount", "estimate total"],
    "status": ["status", "estimate_status", "est_status"],
    "notes": ["notes", "remarks", "comments", "description", "memo"],
    "terms": ["terms", "terms_and_conditions", "terms and conditions", "conditions"],
}

BILL_COLUMN_MAPPINGS = {
    "bill_number": ["bill_number", "bill_no", "bill no", "bill#", "vendor_invoice", "vendor_bill", "bill"],
    "vendor_name": ["vendor_name", "vendor", "supplier_name", "supplier", "company_name", "from"],
    "bill_date": ["bill_date", "date", "invoice_date", "bill date"],
    "due_date": ["due_date", "due", "payment_date", "due date"],
    "currency_code": ["currency_code", "currency", "curr"],
    "subtotal": ["subtotal", "sub_total", "sub total"],
    "tax_amount": ["tax_amount", "tax", "gst", "tax_total"],
    "total_amount": ["total_amount", "total", "amount", "grand_total", "bill_amount"],
    "balance_due": ["balance_due", "balance", "due_amount", "outstanding"],
    "status": ["status", "bill_status"],
    "notes": ["notes", "remarks", "comments", "description"],
}

ITEM_COLUMN_MAPPINGS = {
    "name": ["name", "item_name", "item", "product_name", "product", "service_name", "service", "description"],
    "sku": ["sku", "item_code", "code", "product_code", "item_id"],
    "description": ["description", "desc", "details", "item_description"],
    "type": ["type", "item_type", "product_type"],
    "unit": ["unit", "uom", "unit_of_measure", "measure"],
    "selling_price": ["selling_price", "sale_price", "price", "rate", "unit_price", "sell_price"],
    "purchase_price": ["purchase_price", "cost", "cost_price", "buy_price"],
    "tax_rate": ["tax_rate", "tax", "gst_rate", "tax_percent", "tax_percentage", "gst"],
    "hsn_sac_code": ["hsn_sac_code", "hsn", "sac", "hsn_code", "sac_code", "hsn/sac"],
    "track_inventory": ["track_inventory", "inventory", "track_stock"],
    "stock_quantity": ["stock_quantity", "stock", "quantity", "qty", "on_hand"],
    "low_stock_threshold": ["low_stock_threshold", "reorder_level", "min_stock", "low_stock"],
    "status": ["status", "item_status", "active"],
}


# ============================================================
# RECORDS: one list / record API for every Finance tab (finance_records.py)
# ============================================================

@router.get("/records/{kind}")
def list_finance_records(kind: str, page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=200),
                         search: Optional[str] = None, status: Optional[str] = None,
                         sort: Optional[str] = None, order: Optional[str] = None):
    import finance_records
    try:
        res = finance_records.list_records(finance_db, kind, page=page, page_size=page_size, search=search,
                                           status=status, sort=sort, order=order)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown finance record kind '{kind}'")
    return {**res, "records": serialize_docs(res["records"])}


@router.get("/records/{kind}/{record_id}")
def get_finance_record(kind: str, record_id: str):
    import finance_records
    try:
        doc = finance_records.get_record(finance_db, kind, record_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown finance record kind '{kind}'")
    if not doc:
        raise HTTPException(status_code=404, detail="record not found")
    return serialize_doc(doc)


@router.put("/records/{kind}/{record_id}")
def update_finance_record(kind: str, record_id: str, data: Dict[str, Any] = Body(...)):
    import finance_records
    try:
        return finance_records.update_record(finance_db, kind, record_id, data)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown finance record kind '{kind}'")
    except LookupError:
        raise HTTPException(status_code=404, detail="record not found")


# ============================================================
# CUSTOMERS ENDPOINTS
# ============================================================

@router.get("/customers/")
async def get_customers(
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(100, ge=1, le=200, description="Records per page"),
    search: Optional[str] = Query(None, description="Search by name, email, phone, or GSTIN"),
    origin: str = Query("all", description="'all' (default), 'clients' (no auto-imports) or 'billing'"),
):
    """Get customers with linked contacts (paginated).

    `origin=billing` is what the Finance > Customers list shows: the companies
    we bill — entered or imported by hand (no source), created by a won RFQ,
    or invoiced at least once. It leaves out the client contacts mail triage
    recorded one person at a time ("Name (Company)", source client_confirmed)
    and every auto-import.

    `origin=clients` excludes auto-imported records (see NON_CLIENT_SOURCES) so
    lead names don't drown the Operations > Clients list. Exclusion is driven by
    the `source` each importer already stamps, so it needs no data migration and
    an unsourced record is always treated as a real client. Those records are
    still returned by the default `origin=all` for finance/CRM lookups.
    """
    import asyncio as _asyncio
    try:
        def _fetch():
            # Hidden records (merged into a billing profile, moved to leads or
            # vendors by the company-master clean-up) stay out of every list.
            query = {"is_deleted": {"$ne": True}}
            if origin == "clients":
                query["source"] = {"$nin": NON_CLIENT_SOURCES}
            elif origin == "billing":
                invoiced = []
                for cid in invoices_collection.distinct("customer_id"):
                    try:
                        invoiced.append(ObjectId(cid))
                    except Exception:
                        pass
                query["$and"] = [{"$or": [{"source": {"$in": BILLING_SOURCES}},
                                          {"_id": {"$in": invoiced}}]}]
            if search:
                query["$or"] = [
                    {"name": {"$regex": search, "$options": "i"}},
                    {"email": {"$regex": search, "$options": "i"}},
                    {"phone": {"$regex": search, "$options": "i"}},
                    {"gstin": {"$regex": search, "$options": "i"}},
                    {"customer_number": {"$regex": search, "$options": "i"}},
                ]
            total = customers_collection.count_documents(query)
            skip = (page - 1) * page_size
            customers = list(customers_collection.find(query).sort("name", 1).skip(skip).limit(page_size))
            all_contacts = list(contacts_collection.find(
                {}, {"_id": 1, "name": 1, "firstName": 1, "lastName": 1,
                     "email": 1, "title": 1, "stage": 1,
                     "linked_customer_id": 1, "companyName": 1}
            ))
            contacts_by_customer_id: dict = {}
            contacts_by_company_name: dict = {}
            for contact in all_contacts:
                entry = {
                    "_id": str(contact["_id"]),
                    "name": contact.get("name") or f"{contact.get('firstName', '')} {contact.get('lastName', '')}".strip(),
                    "email": contact.get("email", ""),
                    "title": contact.get("title", ""),
                    "stage": contact.get("stage", ""),
                }
                if contact.get("linked_customer_id"):
                    contacts_by_customer_id.setdefault(contact["linked_customer_id"], []).append(entry)
                if contact.get("companyName"):
                    contacts_by_company_name.setdefault(contact["companyName"], []).append(entry)
            result = []
            for customer in customers:
                cust_id = str(customer["_id"])
                company_name = customer.get("company_name") or customer.get("name")
                linked_contacts = contacts_by_customer_id.get(cust_id, [])
                if not linked_contacts and company_name:
                    linked_contacts = contacts_by_company_name.get(company_name, [])
                customer["linked_contacts"] = linked_contacts
                customer["linked_contacts_count"] = len(linked_contacts)
                result.append(customer)
            return result, total
        result, total = await _asyncio.to_thread(_fetch)
        import math
        pages = math.ceil(total / page_size) if total > 0 else 1
        return {
            "customers": serialize_docs(result),
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": pages,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching customers: {str(e)}")


@router.get("/customers/{customer_id}")
def get_customer(customer_id: str):
    """Get a single customer by ID"""
    try:
        customer = customers_collection.find_one({"_id": ObjectId(customer_id)})
        if not customer:
            raise HTTPException(status_code=404, detail="Customer not found")
        return serialize_doc(customer)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching customer: {str(e)}")


@router.post("/customers/")
async def create_customer(customer_data: Dict[str, Any] = Body(...)):
    """Create a new customer with validation"""
    try:
        # Validate required fields
        if not customer_data.get("name"):
            raise HTTPException(status_code=400, detail="Customer name is required")
        
        # Validate email format
        if not validate_email(customer_data.get("email", "")):
            raise HTTPException(status_code=400, detail="Invalid email format")
        
        # Validate phone format
        if not validate_phone(customer_data.get("phone", "")):
            raise HTTPException(status_code=400, detail="Invalid phone number format")
        
        # Validate GST treatment and GSTIN
        gst_treatment = customer_data.get("gst_treatment", "unregistered")
        gstin = customer_data.get("gstin", "")
        
        if is_gstin_required(gst_treatment) and not gstin:
            raise HTTPException(
                status_code=400, 
                detail="GSTIN is required for Registered Business - Regular or Composition"
            )
        
        if gstin and not validate_gstin(gstin):
            raise HTTPException(status_code=400, detail="Invalid GSTIN format (e.g., 29ABCDE1234F1Z5)")
        
        # Validate PAN format
        if not validate_pan(customer_data.get("pan", "")):
            raise HTTPException(status_code=400, detail="Invalid PAN format (e.g., ABCDE1234F)")
        
        customer_data["created_at"] = datetime.utcnow()
        customer_data["updated_at"] = datetime.utcnow()
        customer_data["total_receivables"] = 0
        customer_data["total_paid"] = 0
        
        # Generate customer number if not provided
        if not customer_data.get("customer_number"):
            customer_data["customer_number"] = generate_customer_number()
        
        result = customers_collection.insert_one(customer_data)
        customer_data["_id"] = str(result.inserted_id)

        # Mirror into the canonical CRM spine (best-effort, non-fatal)
        try:
            from app.services.spine_connector import mirror_finance_party_to_spine
            spine_id = mirror_finance_party_to_spine(customer_data.get("name"), "client",
                                                     source_id=customer_data["_id"])
            if spine_id:
                customers_collection.update_one(
                    {"_id": ObjectId(customer_data["_id"])},
                    {"$set": {"crm_account_id": spine_id}})
                customer_data["crm_account_id"] = spine_id
        except Exception:
            pass

        return customer_data
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error creating customer: {str(e)}")


@router.put("/customers/{customer_id}")
def update_customer(customer_id: str, customer_data: Dict[str, Any] = Body(...)):
    """Update a customer"""
    try:
        current_customer = customers_collection.find_one({"_id": ObjectId(customer_id)})
        if not current_customer:
            raise HTTPException(status_code=404, detail="Customer not found")
        
        customer_data.pop("_id", None)
        customer_data["updated_at"] = datetime.utcnow()
        
        result = customers_collection.update_one(
            {"_id": ObjectId(customer_id)},
            {"$set": customer_data}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Customer not found")

        # Propagate a rename to the CRM spine account (best-effort, non-fatal)
        try:
            new_name = customer_data.get("name")
            if new_name and new_name != current_customer.get("name") \
                    and current_customer.get("crm_account_id"):
                from app.services.spine_connector import update_spine_account
                update_spine_account(current_customer["crm_account_id"],
                                     {"name": new_name})
        except Exception:
            pass

        return {"message": "Customer updated successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error updating customer: {str(e)}")


@router.delete("/customers/{customer_id}")
def delete_customer(customer_id: str):
    """Delete a customer"""
    try:
        # Check if customer has invoices
        invoice_count = invoices_collection.count_documents({"customer_id": customer_id})
        if invoice_count > 0:
            raise HTTPException(
                status_code=400, 
                detail=f"Cannot delete customer with {invoice_count} invoices. Delete invoices first."
            )
        
        customer = customers_collection.find_one({"_id": ObjectId(customer_id)})
        if not customer:
            raise HTTPException(status_code=404, detail="Customer not found")
        
        customers_collection.delete_one({"_id": ObjectId(customer_id)})

        # Flag the spine account as source-deleted (best-effort, non-fatal)
        try:
            if customer.get("crm_account_id"):
                from app.services.spine_connector import mark_spine_account_deleted
                mark_spine_account_deleted(customer["crm_account_id"], "finance_client")
        except Exception:
            pass

        return {"message": "Customer deleted successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error deleting customer: {str(e)}")


@router.post("/customers/bulk-delete")
def bulk_delete_customers(data: Dict[str, Any] = Body(...)):
    """Delete multiple customers by their IDs"""
    try:
        ids = data.get("ids", [])
        if not ids:
            raise HTTPException(status_code=400, detail="No IDs provided")
        
        # Check for customers with invoices
        object_ids = [ObjectId(id) for id in ids]
        customers_with_invoices = []
        for oid in object_ids:
            invoice_count = invoices_collection.count_documents({"customer_id": str(oid)})
            if invoice_count > 0:
                customer = customers_collection.find_one({"_id": oid})
                if customer:
                    customers_with_invoices.append(customer.get("name", str(oid)))
        
        if customers_with_invoices:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot delete customers with invoices: {', '.join(customers_with_invoices[:5])}"
            )
        
        result = customers_collection.delete_many({"_id": {"$in": object_ids}})
        
        return {
            "message": f"Successfully deleted {result.deleted_count} customers",
            "deleted_count": result.deleted_count
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Bulk delete error: {str(e)}")


@router.get("/customers/export/csv")
def export_customers_csv():
    """Export all customers to CSV format"""
    try:
        customers = list(customers_collection.find({"is_deleted": {"$ne": True}}).sort("name", 1))

        output = io.StringIO()
        fieldnames = [
            "name", "customer_type", "company_name", "email", "phone", 
            "gst_treatment", "gstin", "pan", "billing_address_line1", "billing_address_city",
            "billing_address_state", "billing_address_pincode", "payment_terms", 
            "credit_limit", "currency", "opening_balance", "status", "notes"
        ]
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        
        for customer in customers:
            billing = customer.get("billing_address", {})
            row = {
                "name": customer.get("name", ""),
                "customer_type": customer.get("customer_type", "business"),
                "company_name": customer.get("company_name", ""),
                "email": customer.get("email", ""),
                "phone": customer.get("phone", ""),
                "gst_treatment": customer.get("gst_treatment", ""),
                "gstin": customer.get("gstin", ""),
                "pan": customer.get("pan", ""),
                "billing_address_line1": billing.get("line1", ""),
                "billing_address_city": billing.get("city", ""),
                "billing_address_state": billing.get("state", ""),
                "billing_address_pincode": billing.get("pincode", ""),
                "payment_terms": customer.get("payment_terms", 30),
                "credit_limit": customer.get("credit_limit", 0),
                "currency": customer.get("currency", "INR"),
                "opening_balance": customer.get("opening_balance", 0),
                "status": customer.get("status", "active"),
                "notes": customer.get("notes", ""),
            }
            writer.writerow(row)
        
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=customers_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error exporting customers: {str(e)}")


@router.post("/customers/import/csv")
async def import_customers_csv(file: UploadFile = File(...)):
    """Import customers from CSV file with flexible column mapping"""
    try:
        if not file.filename.endswith('.csv'):
            raise HTTPException(status_code=400, detail="File must be a CSV")
        
        contents = await file.read()
        # Try multiple encodings to handle various CSV formats
        for encoding in ['utf-8-sig', 'utf-8', 'latin-1', 'cp1252']:
            try:
                decoded = contents.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            decoded = contents.decode('utf-8', errors='replace')
        reader = csv.DictReader(io.StringIO(decoded))
        rows = [map_csv_columns(r, CUSTOMER_COLUMN_MAPPINGS) for r in reader]

        imported_count = 0
        errors = []
        docs_to_insert = []
        seen_names = _existing_values(
            customers_collection, "name",
            [m.get("name", "").strip() for m in rows])

        for idx, mapped in enumerate(rows, start=2):
            try:
                name = mapped.get("name", "").strip()
                if not name:
                    errors.append(f"Row {idx}: Customer name is required")
                    continue

                # Check if customer already exists (prefetched + in-file dupes)
                if name in seen_names:
                    errors.append(f"Row {idx}: Customer '{name}' already exists")
                    continue
                seen_names.add(name)

                customer_data = {
                    "name": name,
                    "customer_number": generate_customer_number(offset=len(docs_to_insert)),
                    "customer_type": mapped.get("customer_type") or "business",
                    "company_name": mapped.get("company_name", ""),
                    "email": mapped.get("email", ""),
                    "phone": mapped.get("phone", ""),
                    "gst_treatment": mapped.get("gst_treatment") or "unregistered",
                    "gstin": mapped.get("gstin", ""),
                    "pan": mapped.get("pan", ""),
                    "billing_address": {
                        "line1": mapped.get("billing_address_line1", ""),
                        "city": mapped.get("billing_address_city", ""),
                        "state": mapped.get("billing_address_state", ""),
                        "pincode": mapped.get("billing_address_pincode", ""),
                        "country": "India"
                    },
                    "payment_terms": int(mapped.get("payment_terms") or 30),
                    "credit_limit": float(mapped.get("credit_limit") or 0),
                    "currency": mapped.get("currency") or "INR",
                    "opening_balance": float(mapped.get("opening_balance") or 0),
                    "status": mapped.get("status") or "active",
                    "notes": mapped.get("notes", ""),
                    "total_receivables": 0,
                    "total_paid": 0,
                    "created_at": datetime.now(),
                    "updated_at": datetime.now(),
                }
                
                docs_to_insert.append(customer_data)

            except Exception as row_error:
                errors.append(f"Row {idx}: {str(row_error)}")

        imported_count = _flush_import(customers_collection, docs_to_insert)
        _mirror_parties_after_import(customers_collection, docs_to_insert, "client")

        return {
            "message": f"Imported {imported_count} customers",
            "imported": imported_count,
            "errors": errors
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error importing customers: {str(e)}")


# ============================================================
# VENDORS ENDPOINTS
# ============================================================

@router.get("/vendors/")
def get_vendors(
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(100, ge=1, le=200, description="Records per page"),
    search: Optional[str] = Query(None, description="Search by name, email, or GSTIN"),
):
    """Get vendors (paginated)"""
    try:
        query = {}
        if search:
            query["$or"] = [
                {"name": {"$regex": search, "$options": "i"}},
                {"email": {"$regex": search, "$options": "i"}},
                {"gstin": {"$regex": search, "$options": "i"}},
            ]
        total = vendors_collection.count_documents(query)
        skip = (page - 1) * page_size
        vendors = list(vendors_collection.find(query).sort("name", 1).skip(skip).limit(page_size))
        import math
        pages = math.ceil(total / page_size) if total > 0 else 1
        return {
            "vendors": serialize_docs(vendors),
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": pages,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching vendors: {str(e)}")


# NOTE: This endpoint must be before {vendor_id} to avoid route conflicts
@router.get("/vendors/panel-vendors")
def get_panel_vendors_for_linking():
    """
    Get all Operations panel vendors available for linking.
    Returns only vendors not yet linked to a finance vendor.
    """
    try:
        ops_db = client["email_automation"]
        ops_vendors = ops_db["vendors"]
        
        # Get panel vendors without finance link
        panel_vendors = list(ops_vendors.find(
            {"finance_vendor_id": {"$exists": False}},
            {"vendorName": 1, "vendorEmail": 1, "vid": 1, "vendorType": 1}
        ).sort("vendorName", 1))
        
        return [
            {
                "_id": str(v["_id"]),
                "vid": v.get("vid"),
                "name": v.get("vendorName"),
                "email": v.get("vendorEmail"),
                "type": v.get("vendorType", "Panel")
            }
            for v in panel_vendors
        ]
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching panel vendors: {str(e)}")


@router.get("/vendors/{vendor_id}")
async def get_vendor(vendor_id: str):
    """Get a single vendor by ID"""
    try:
        vendor = vendors_collection.find_one({"_id": ObjectId(vendor_id)})
        if not vendor:
            raise HTTPException(status_code=404, detail="Vendor not found")
        return serialize_doc(vendor)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching vendor: {str(e)}")


@router.post("/vendors/")
def create_vendor(vendor_data: Dict[str, Any] = Body(...)):
    """Create a new vendor with validation"""
    try:
        # Validate required fields
        if not vendor_data.get("name"):
            raise HTTPException(status_code=400, detail="Vendor name is required")
        
        # Validate email format
        if not validate_email(vendor_data.get("email", "")):
            raise HTTPException(status_code=400, detail="Invalid email format")
        
        # Validate phone format
        if not validate_phone(vendor_data.get("phone", "")):
            raise HTTPException(status_code=400, detail="Invalid phone number format")
        
        # Validate GST treatment and GSTIN
        gst_treatment = vendor_data.get("gst_treatment", "unregistered")
        gstin = vendor_data.get("gstin", "")
        
        if is_gstin_required(gst_treatment) and not gstin:
            raise HTTPException(
                status_code=400, 
                detail="GSTIN is required for Registered Business - Regular or Composition"
            )
        
        if gstin and not validate_gstin(gstin):
            raise HTTPException(status_code=400, detail="Invalid GSTIN format (e.g., 29ABCDE1234F1Z5)")
        
        # Validate PAN format
        if not validate_pan(vendor_data.get("pan", "")):
            raise HTTPException(status_code=400, detail="Invalid PAN format (e.g., ABCDE1234F)")
        
        # Validate IFSC code
        if not validate_ifsc(vendor_data.get("ifsc_code", "")):
            raise HTTPException(status_code=400, detail="Invalid IFSC format (e.g., SBIN0001234)")
        
        vendor_data["created_at"] = datetime.utcnow()
        vendor_data["updated_at"] = datetime.utcnow()
        vendor_data["total_payables"] = 0
        vendor_data["total_paid"] = 0
        
        result = vendors_collection.insert_one(vendor_data)
        vendor_data["_id"] = str(result.inserted_id)

        # Mirror into the canonical CRM spine (best-effort, non-fatal)
        try:
            from app.services.spine_connector import mirror_finance_party_to_spine
            spine_id = mirror_finance_party_to_spine(vendor_data.get("name"), "vendor",
                                                     source_id=vendor_data["_id"])
            if spine_id:
                vendors_collection.update_one(
                    {"_id": ObjectId(vendor_data["_id"])},
                    {"$set": {"crm_account_id": spine_id}})
                vendor_data["crm_account_id"] = spine_id
        except Exception:
            pass

        return vendor_data
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error creating vendor: {str(e)}")


@router.put("/vendors/{vendor_id}")
def update_vendor(vendor_id: str, vendor_data: Dict[str, Any] = Body(...)):
    """Update a vendor"""
    try:
        vendor_data.pop("_id", None)
        vendor_data["updated_at"] = datetime.utcnow()

        current_vendor = vendors_collection.find_one({"_id": ObjectId(vendor_id)})
        result = vendors_collection.update_one(
            {"_id": ObjectId(vendor_id)},
            {"$set": vendor_data}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Vendor not found")

        # Propagate a rename to the CRM spine account (best-effort, non-fatal)
        try:
            new_name = vendor_data.get("name")
            if current_vendor and new_name and new_name != current_vendor.get("name") \
                    and current_vendor.get("crm_account_id"):
                from app.services.spine_connector import update_spine_account
                update_spine_account(current_vendor["crm_account_id"],
                                     {"name": new_name})
        except Exception:
            pass

        return {"message": "Vendor updated successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error updating vendor: {str(e)}")


@router.delete("/vendors/{vendor_id}")
def delete_vendor(vendor_id: str):
    """
    Soft delete a billing vendor with safety checks.
    - Blocks if vendor has outstanding balance_due
    - Blocks if vendor has unpaid bills
    """
    try:
        # First check if the vendor exists
        vendor = vendors_collection.find_one({"_id": ObjectId(vendor_id)})
        if not vendor:
            raise HTTPException(status_code=404, detail="Vendor not found")
        
        # Safety Check 1: Check for outstanding balance
        balance_due = vendor.get("balance_due", 0)
        if balance_due and float(balance_due) > 0:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot delete vendor with outstanding balance of ${balance_due:.2f}. Clear balance first."
            )
        
        # Safety Check 2: Check for unpaid bills
        unpaid_bill_count = bills_collection.count_documents({
            "vendor_id": vendor_id,
            "status": {"$in": ["draft", "pending", "overdue", "partial"]}
        })
        if unpaid_bill_count > 0:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot delete vendor with {unpaid_bill_count} unpaid bills. Pay or void bills first."
            )
        
        # Safety Check 3: Check if vendor has any bills at all (existing check, but modified message)
        bill_count = bills_collection.count_documents({"vendor_id": vendor_id})
        if bill_count > 0:
            # Soft delete - keep for historical records
            result = vendors_collection.update_one(
                {"_id": ObjectId(vendor_id)},
                {
                    "$set": {
                        "is_deleted": True,
                        "deleted_at": datetime.utcnow(),
                        "status": "archived"
                    }
                }
            )
            if result.matched_count == 0:
                raise HTTPException(status_code=404, detail="Vendor not found")
            return {"message": f"Vendor archived (soft delete) - has {bill_count} historical bills"}
        
        # No bills - perform soft delete anyway for consistency
        result = vendors_collection.update_one(
            {"_id": ObjectId(vendor_id)},
            {
                "$set": {
                    "is_deleted": True,
                    "deleted_at": datetime.utcnow(),
                    "status": "deleted"
                }
            }
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Vendor not found")

        # Flag the spine account as source-deleted (best-effort, non-fatal)
        try:
            if vendor.get("crm_account_id"):
                from app.services.spine_connector import mark_spine_account_deleted
                mark_spine_account_deleted(vendor["crm_account_id"], "finance_vendor")
        except Exception:
            pass

        return {"message": "Vendor deleted successfully (soft delete)"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error deleting vendor: {str(e)}")


# =============================================================================
# Vendor Integration - Link Panel Vendors from Operations
# =============================================================================

@router.post("/vendors/{vendor_id}/link-panel-vendor")
def link_panel_vendor(
    vendor_id: str,
    panel_vendor_id: str = Body(..., embed=True, description="The Operations panel vendor ID to link")
):
    """
    Link a finance vendor to an Operations panel vendor.
    This allows tracking both billing info and survey routing info for the same vendor.
    """
    try:
        # Verify finance vendor exists
        vendor = vendors_collection.find_one({"_id": ObjectId(vendor_id)})
        if not vendor:
            raise HTTPException(status_code=404, detail="Finance vendor not found")
        
        # Verify panel vendor exists in operations
        ops_db = client["email_automation"]
        ops_vendors = ops_db["vendors"]
        
        panel_vendor = None
        try:
            panel_vendor = ops_vendors.find_one({"_id": ObjectId(panel_vendor_id)})
        except Exception:
            pass
        
        if not panel_vendor:
            # Try by vid
            panel_vendor = ops_vendors.find_one({"vid": panel_vendor_id})
        
        if not panel_vendor:
            raise HTTPException(status_code=404, detail="Operations panel vendor not found")
        
        # Update finance vendor with panel vendor link
        vendors_collection.update_one(
            {"_id": ObjectId(vendor_id)},
            {
                "$set": {
                    "panel_vendor_id": str(panel_vendor["_id"]),
                    "panel_vendor_vid": panel_vendor.get("vid"),
                    "panel_vendor_name": panel_vendor.get("vendorName"),
                    "is_panel_vendor": True,
                    "updated_at": datetime.utcnow()
                }
            }
        )
        
        # Update panel vendor with finance vendor link
        ops_vendors.update_one(
            {"_id": panel_vendor["_id"]},
            {
                "$set": {
                    "finance_vendor_id": vendor_id,
                    "finance_vendor_name": vendor.get("name"),
                    "updated_at": datetime.utcnow()
                }
            }
        )
        
        return {
            "success": True,
            "message": "Vendors linked successfully",
            "finance_vendor_id": vendor_id,
            "panel_vendor_id": str(panel_vendor["_id"]),
            "panel_vendor_vid": panel_vendor.get("vid")
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error linking vendors: {str(e)}")


@router.delete("/vendors/{vendor_id}/unlink-panel-vendor")
def unlink_panel_vendor(vendor_id: str):
    """Unlink a finance vendor from its Operations panel vendor."""
    try:
        vendor = vendors_collection.find_one({"_id": ObjectId(vendor_id)})
        if not vendor:
            raise HTTPException(status_code=404, detail="Finance vendor not found")
        
        panel_vendor_id = vendor.get("panel_vendor_id")
        
        # Update finance vendor
        vendors_collection.update_one(
            {"_id": ObjectId(vendor_id)},
            {
                "$unset": {
                    "panel_vendor_id": "",
                    "panel_vendor_vid": "",
                    "panel_vendor_name": ""
                },
                "$set": {
                    "is_panel_vendor": False,
                    "updated_at": datetime.utcnow()
                }
            }
        )
        
        # Update panel vendor if exists
        if panel_vendor_id:
            try:
                ops_db = client["email_automation"]
                ops_vendors = ops_db["vendors"]
                ops_vendors.update_one(
                    {"_id": ObjectId(panel_vendor_id)},
                    {
                        "$unset": {
                            "finance_vendor_id": "",
                            "finance_vendor_name": ""
                        },
                        "$set": {"updated_at": datetime.utcnow()}
                    }
                )
            except Exception:
                pass
        
        return {"success": True, "message": "Vendors unlinked successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error unlinking vendors: {str(e)}")


@router.get("/vendors/export/csv")
def export_vendors_csv():
    """Export all vendors to CSV format"""
    try:
        vendors = list(vendors_collection.find().sort("name", 1))
        
        output = io.StringIO()
        fieldnames = [
            "name", "vendor_type", "company_name", "email", "phone",
            "gst_treatment", "gstin", "pan", "billing_address_line1", "billing_address_city",
            "billing_address_state", "billing_address_pincode", "payment_terms",
            "currency", "bank_name", "account_number", "ifsc_code", 
            "opening_balance", "status", "notes"
        ]
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        
        for vendor in vendors:
            billing = vendor.get("billing_address", {})
            row = {
                "name": vendor.get("name", ""),
                "vendor_type": vendor.get("vendor_type", "supplier"),
                "company_name": vendor.get("company_name", ""),
                "email": vendor.get("email", ""),
                "phone": vendor.get("phone", ""),
                "gst_treatment": vendor.get("gst_treatment", ""),
                "gstin": vendor.get("gstin", ""),
                "pan": vendor.get("pan", ""),
                "billing_address_line1": billing.get("line1", ""),
                "billing_address_city": billing.get("city", ""),
                "billing_address_state": billing.get("state", ""),
                "billing_address_pincode": billing.get("pincode", ""),
                "payment_terms": vendor.get("payment_terms", 30),
                "currency": vendor.get("currency", "INR"),
                "bank_name": vendor.get("bank_name", ""),
                "account_number": vendor.get("account_number", ""),
                "ifsc_code": vendor.get("ifsc_code", ""),
                "opening_balance": vendor.get("opening_balance", 0),
                "status": vendor.get("status", "active"),
                "notes": vendor.get("notes", ""),
            }
            writer.writerow(row)
        
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=vendors_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error exporting vendors: {str(e)}")


@router.post("/vendors/import/csv")
async def import_vendors_csv(file: UploadFile = File(...)):
    """Import vendors from CSV file with flexible column mapping"""
    try:
        if not file.filename.endswith('.csv'):
            raise HTTPException(status_code=400, detail="File must be a CSV")
        
        contents = await file.read()
        # Try multiple encodings to handle various CSV formats
        for encoding in ['utf-8-sig', 'utf-8', 'latin-1', 'cp1252']:
            try:
                decoded = contents.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            decoded = contents.decode('utf-8', errors='replace')
        reader = csv.DictReader(io.StringIO(decoded))
        
        imported_count = 0
        errors = []
        
        rows = [map_csv_columns(r, VENDOR_COLUMN_MAPPINGS) for r in reader]
        docs_to_insert = []
        seen_names = _existing_values(
            vendors_collection, "name",
            [m.get("name", "").strip() for m in rows])

        for idx, mapped in enumerate(rows, start=2):
            try:
                name = mapped.get("name", "").strip()
                if not name:
                    errors.append(f"Row {idx}: Vendor name is required")
                    continue

                if name in seen_names:
                    errors.append(f"Row {idx}: Vendor '{name}' already exists")
                    continue
                seen_names.add(name)

                vendor_data = {
                    "name": name,
                    "vendor_number": generate_vendor_number(offset=len(docs_to_insert)),
                    "vendor_type": mapped.get("vendor_type") or "supplier",
                    "company_name": mapped.get("company_name", ""),
                    "email": mapped.get("email", ""),
                    "phone": mapped.get("phone", ""),
                    "gst_treatment": mapped.get("gst_treatment") or "unregistered",
                    "gstin": mapped.get("gstin", ""),
                    "pan": mapped.get("pan", ""),
                    "billing_address": {
                        "line1": mapped.get("billing_address_line1", ""),
                        "city": mapped.get("billing_address_city", ""),
                        "state": mapped.get("billing_address_state", ""),
                        "pincode": mapped.get("billing_address_pincode", ""),
                        "country": "India"
                    },
                    "payment_terms": int(mapped.get("payment_terms") or 30),
                    "currency": mapped.get("currency") or "INR",
                    "bank_name": mapped.get("bank_name", ""),
                    "account_number": mapped.get("account_number", ""),
                    "ifsc_code": mapped.get("ifsc_code", ""),
                    "opening_balance": float(mapped.get("opening_balance") or 0),
                    "total_payables": 0,
                    "total_paid": 0,
                    "status": mapped.get("status") or "active",
                    "notes": mapped.get("notes", ""),
                    "created_at": datetime.now(),
                    "updated_at": datetime.now(),
                }
                
                docs_to_insert.append(vendor_data)

            except Exception as row_error:
                errors.append(f"Row {idx}: {str(row_error)}")

        imported_count = _flush_import(vendors_collection, docs_to_insert)
        _mirror_parties_after_import(vendors_collection, docs_to_insert, "vendor")

        return {
            "message": f"Imported {imported_count} vendors",
            "imported": imported_count,
            "errors": errors
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error importing vendors: {str(e)}")


# ============================================================
# ITEMS ENDPOINTS
# ============================================================

@router.get("/items/")
def get_items(
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(100, ge=1, le=200, description="Records per page"),
    search: Optional[str] = Query(None, description="Search by name, SKU, or description"),
):
    """Get items excluding soft-deleted (paginated)"""
    try:
        query = {"is_deleted": {"$ne": True}}
        if search:
            query["$and"] = [
                {"is_deleted": {"$ne": True}},
                {"$or": [
                    {"name": {"$regex": search, "$options": "i"}},
                    {"sku": {"$regex": search, "$options": "i"}},
                    {"description": {"$regex": search, "$options": "i"}},
                ]},
            ]
            del query["is_deleted"]
        total = items_collection.count_documents(query)
        skip = (page - 1) * page_size
        items = list(items_collection.find(query).sort("name", 1).skip(skip).limit(page_size))
        import math
        pages = math.ceil(total / page_size) if total > 0 else 1
        return {
            "items": serialize_docs(items),
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": pages,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching items: {str(e)}")


@router.get("/items/{item_id}")
def get_item(item_id: str):
    """
    Get a single item by ID (excluding soft-deleted).
    P0.16: Returns 404 if item is soft-deleted.
    """
    try:
        item = items_collection.find_one({"_id": ObjectId(item_id), "is_deleted": {"$ne": True}})
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")
        return serialize_doc(item)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching item: {str(e)}")


@router.post("/items/")
def create_item(item_data: Dict[str, Any] = Body(...)):
    """Create a new item"""
    try:
        if not item_data.get("name"):
            raise HTTPException(status_code=400, detail="Item name is required")
        
        if not item_data.get("sku"):
            item_data["sku"] = generate_sku()
        
        item_data["created_at"] = datetime.utcnow()
        item_data["updated_at"] = datetime.utcnow()
        
        result = items_collection.insert_one(item_data)
        item_data["_id"] = str(result.inserted_id)
        return item_data
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error creating item: {str(e)}")


@router.put("/items/{item_id}")
def update_item(item_id: str, item_data: Dict[str, Any] = Body(...)):
    """Update an item"""
    try:
        item_data.pop("_id", None)
        item_data["updated_at"] = datetime.utcnow()
        
        result = items_collection.update_one(
            {"_id": ObjectId(item_id)},
            {"$set": item_data}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Item not found")
        return {"message": "Item updated successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error updating item: {str(e)}")


@router.delete("/items/{item_id}")
def delete_item(item_id: str):
    """
    Soft delete an item with usage validation.
    P0.17: Checks if item is used in invoices or bills before deletion.
    P0.16: Uses soft delete instead of hard delete.
    """
    try:
        item = items_collection.find_one({"_id": ObjectId(item_id)})
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")
        
        item_name = item.get("name", "")
        item_sku = item.get("sku", "")
        
        # P0.17: Check if item is used in any invoice line items
        invoice_usage = invoices_collection.count_documents({
            "is_deleted": {"$ne": True},
            "items": {
                "$elemMatch": {
                    "$or": [
                        {"item_id": item_id},
                        {"item_id": str(item_id)},
                        {"sku": item_sku},
                        {"name": item_name}
                    ]
                }
            }
        })
        if invoice_usage > 0:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot delete item '{item_name}' - used in {invoice_usage} invoice(s). Remove from invoices first."
            )
        
        # P0.17: Check if item is used in any bill line items
        bill_usage = bills_collection.count_documents({
            "is_deleted": {"$ne": True},
            "items": {
                "$elemMatch": {
                    "$or": [
                        {"item_id": item_id},
                        {"item_id": str(item_id)},
                        {"sku": item_sku},
                        {"name": item_name}
                    ]
                }
            }
        })
        if bill_usage > 0:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot delete item '{item_name}' - used in {bill_usage} bill(s). Remove from bills first."
            )
        
        # Soft delete - set is_deleted flag instead of removing
        result = items_collection.update_one(
            {"_id": ObjectId(item_id)},
            {
                "$set": {
                    "is_deleted": True,
                    "deleted_at": datetime.utcnow(),
                    "status": "deleted"
                }
            }
        )
        return {"message": "Item deleted successfully (soft delete)"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error deleting item: {str(e)}")


@router.get("/items/export/csv")
def export_items_csv():
    """Export all items to CSV"""
    try:
        items = list(items_collection.find().sort("name", 1))
        
        output = io.StringIO()
        fieldnames = [
            "name", "sku", "description", "type", "unit", 
            "selling_price", "purchase_price", "tax_rate", "hsn_sac_code",
            "track_inventory", "stock_quantity", "low_stock_threshold", "status"
        ]
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        
        for item in items:
            writer.writerow({
                "name": item.get("name", ""),
                "sku": item.get("sku", ""),
                "description": item.get("description", ""),
                "type": item.get("type", "goods"),
                "unit": item.get("unit", "nos"),
                "selling_price": item.get("selling_price", 0),
                "purchase_price": item.get("purchase_price", 0),
                "tax_rate": item.get("tax_rate", 18),
                "hsn_sac_code": item.get("hsn_sac_code", ""),
                "track_inventory": item.get("track_inventory", True),
                "stock_quantity": item.get("stock_quantity", 0),
                "low_stock_threshold": item.get("low_stock_threshold", 10),
                "status": item.get("status", "active"),
            })
        
        output.seek(0)
        return Response(
            content=output.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=items_export.csv"}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error exporting items: {str(e)}")


@router.post("/items/import/csv")
async def import_items_csv(file: UploadFile = File(...)):
    """Import items from CSV file with flexible column mapping"""
    try:
        if not file.filename.endswith('.csv'):
            raise HTTPException(status_code=400, detail="File must be a CSV")
        
        contents = await file.read()
        # Try multiple encodings to handle various CSV formats
        for encoding in ['utf-8-sig', 'utf-8', 'latin-1', 'cp1252']:
            try:
                decoded = contents.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            decoded = contents.decode('utf-8', errors='replace')
        reader = csv.DictReader(io.StringIO(decoded))
        
        imported_count = 0
        errors = []
        rows = [map_csv_columns(r, ITEM_COLUMN_MAPPINGS) for r in reader]
        docs_to_insert = []
        seen_names = _existing_values(
            items_collection, "name", [m.get("name", "").strip() for m in rows])
        seen_skus = _existing_values(
            items_collection, "sku", [m.get("sku", "").strip() for m in rows])

        for idx, mapped in enumerate(rows, start=2):
            try:
                name = mapped.get("name", "").strip()
                sku = mapped.get("sku", "").strip()

                if not name:
                    errors.append(f"Row {idx}: Item name is required")
                    continue

                # Check if item already exists by SKU or name (prefetched)
                if name in seen_names or (sku and sku in seen_skus):
                    errors.append(f"Row {idx}: Item '{name}' or SKU '{sku}' already exists")
                    continue
                seen_names.add(name)
                if sku:
                    seen_skus.add(sku)

                item_data = {
                    "name": name,
                    "sku": sku or generate_sku(offset=len(docs_to_insert)),
                    "description": mapped.get("description", ""),
                    "type": mapped.get("type") or "goods",
                    "unit": mapped.get("unit") or "nos",
                    "selling_price": float(mapped.get("selling_price") or 0),
                    "purchase_price": float(mapped.get("purchase_price") or 0),
                    "tax_rate": float(mapped.get("tax_rate") or 18),
                    "hsn_sac_code": mapped.get("hsn_sac_code", ""),
                    "track_inventory": str(mapped.get("track_inventory") or "true").lower() in ("true", "1", "yes"),
                    "stock_quantity": int(float(mapped.get("stock_quantity") or 0)),
                    "low_stock_threshold": int(float(mapped.get("low_stock_threshold") or 10)),
                    "status": mapped.get("status") or "active",
                    "created_at": datetime.now(),
                    "updated_at": datetime.now(),
                }
                
                docs_to_insert.append(item_data)
            except Exception as e:
                errors.append(f"Row {idx}: {str(e)}")

        imported_count = _flush_import(items_collection, docs_to_insert)

        return {"imported": imported_count, "errors": errors}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error importing items: {str(e)}")


# ============================================================
# ESTIMATES ENDPOINTS
# ============================================================

@router.get("/estimates/")
def get_estimates(
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(100, ge=1, le=200, description="Records per page"),
    search: Optional[str] = Query(None, description="Search by estimate number or customer name"),
    status: Optional[str] = Query(None, description="Filter by status"),
):
    """Get estimates with customer details, paginated"""
    try:
        # The list is the current estimates: not the 12.6k archived mail-pool drafts
        # (backfill estimates_archive), not superseded versions (GET /rfq/{id}/estimates has those)
        match_stage = {"is_deleted": {"$ne": True}, "archived_backlog": {"$ne": True}, "is_latest": {"$ne": False}}
        if status:
            match_stage["status"] = status
        if search:
            match_stage["$or"] = [
                {"estimate_number": {"$regex": search, "$options": "i"}},
            ]
        skip = (page - 1) * page_size
        pipeline = [
            {"$match": match_stage},
            {
                "$lookup": {
                    "from": "customers",
                    "let": {"customer_id": {"$toObjectId": "$customer_id"}},
                    "pipeline": [
                        {"$match": {"$expr": {"$eq": ["$_id", "$$customer_id"]}}}
                    ],
                    "as": "customer"
                }
            },
            {"$unwind": {"path": "$customer", "preserveNullAndEmptyArrays": True}},
            {"$addFields": {"customer_name": "$customer.name"}},
            {"$project": {"customer": 0}},
        ]
        if search:
            pipeline.append({"$match": {"$or": [
                {"estimate_number": {"$regex": search, "$options": "i"}},
                {"customer_name": {"$regex": search, "$options": "i"}},
                {"project_name": {"$regex": search, "$options": "i"}},
            ]}})
            # Remove the pre-lookup search since we now search customer_name post-lookup
            match_stage.pop("$or", None)
            pipeline[0] = {"$match": match_stage}
        pipeline.extend([
            {"$addFields": {"_sort_date": {"$ifNull": ["$date", {"$ifNull": ["$estimate_date", "$created_at"]}]}}},
            {"$sort": {"_sort_date": -1, "created_at": -1}},
            {"$project": {"_sort_date": 0}},
            {"$facet": {
                "metadata": [{"$count": "total"}],
                "data": [{"$skip": skip}, {"$limit": page_size}],
            }},
        ])
        result = list(estimates_collection.aggregate(pipeline))
        data = result[0]["data"] if result else []
        total = result[0]["metadata"][0]["total"] if result and result[0]["metadata"] else 0
        import math
        pages = math.ceil(total / page_size) if total > 0 else 1
        return {
            "estimates": serialize_docs(data),
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": pages,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching estimates: {str(e)}")


@router.get("/estimates/{estimate_id}")
def get_estimate(estimate_id: str):
    """
    Get a single estimate by ID (excluding soft-deleted).
    P0.16: Returns 404 if estimate is soft-deleted.
    """
    try:
        estimate = estimates_collection.find_one({"_id": ObjectId(estimate_id), "is_deleted": {"$ne": True}})
        if not estimate:
            raise HTTPException(status_code=404, detail="Estimate not found")
        
        # Get customer name
        if estimate.get("customer_id"):
            customer = customers_collection.find_one({"_id": ObjectId(estimate["customer_id"])})
            if customer:
                estimate["customer_name"] = customer.get("name")
        
        return serialize_doc(estimate)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching estimate: {str(e)}")


@router.post("/estimates/")
def create_estimate(estimate_data: Dict[str, Any] = Body(...)):
    """Create a new estimate"""
    try:
        if not estimate_data.get("customer_id"):
            raise HTTPException(status_code=400, detail="Customer is required")
        
        # Generate estimate number
        estimate_data["estimate_number"] = generate_estimate_number()
        estimate_data["status"] = estimate_data.get("status", "draft")
        estimate_data["created_at"] = datetime.utcnow()
        estimate_data["updated_at"] = datetime.utcnow()
        
        # Calculate totals
        items = estimate_data.get("items", [])
        subtotal = sum(item.get("quantity", 0) * item.get("rate", 0) for item in items)
        tax_total = sum(item.get("tax_amount", 0) for item in items)
        estimate_data["subtotal"] = subtotal
        estimate_data["tax_total"] = tax_total
        estimate_data["total_amount"] = subtotal + tax_total
        
        result = estimates_collection.insert_one(estimate_data)
        estimate_data["_id"] = str(result.inserted_id)
        
        return estimate_data
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error creating estimate: {str(e)}")


@router.put("/estimates/{estimate_id}")
def update_estimate(estimate_id: str, estimate_data: Dict[str, Any] = Body(...)):
    """Update an estimate"""
    try:
        estimate_data.pop("_id", None)
        estimate_data.pop("estimate_number", None)  # Don't allow changing estimate number
        estimate_data["updated_at"] = datetime.utcnow()
        
        result = estimates_collection.update_one(
            {"_id": ObjectId(estimate_id)},
            {"$set": estimate_data}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Estimate not found")

        # Estimate <-> opportunity sync (best-effort, non-fatal): sending a
        # quote moves the linked spine opportunity to 'proposal'; an accepted
        # quote moves it to 'negotiation' and syncs the amount. Won stays a
        # human decision.
        try:
            new_status = (estimate_data.get("status") or "").lower()
            if new_status in ("sent", "accepted"):
                est = estimates_collection.find_one({"_id": ObjectId(estimate_id)})
                opp_id = (est or {}).get("opportunity_id")
                if opp_id:
                    from app.services import crm_service
                    target_stage = "proposal" if new_status == "sent" else "negotiation"
                    opp = crm_service.get("opportunities", opp_id)
                    if opp and opp.get("status") == "open":
                        if new_status == "accepted" and est.get("total_amount"):
                            crm_service.update("opportunities", opp_id,
                                               {"amount": float(est["total_amount"])},
                                               changed_by="finance_estimate")
                        current_idx = crm_service.OPPORTUNITY_STAGES.index(
                            opp.get("stage")) if opp.get("stage") in crm_service.OPPORTUNITY_STAGES else 0
                        if current_idx < crm_service.OPPORTUNITY_STAGES.index(target_stage):
                            crm_service.set_opportunity_stage(
                                opp_id, target_stage, changed_by="finance_estimate")
        except Exception as _sync_err:
            logger.warning(f"[spine] estimate->opportunity sync skipped: {_sync_err}")

        return {"message": "Estimate updated successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error updating estimate: {str(e)}")


@router.delete("/estimates/{estimate_id}")
def delete_estimate(estimate_id: str):
    """
    Soft delete an estimate.
    P0.16: Finance Soft Delete - marks as deleted instead of removing.
    """
    try:
        estimate = estimates_collection.find_one({"_id": ObjectId(estimate_id)})
        if not estimate:
            raise HTTPException(status_code=404, detail="Estimate not found")
        
        # Soft delete - set is_deleted flag instead of removing
        result = estimates_collection.update_one(
            {"_id": ObjectId(estimate_id)},
            {
                "$set": {
                    "is_deleted": True,
                    "deleted_at": datetime.utcnow(),
                    "status": "deleted"
                }
            }
        )
        return {"message": "Estimate deleted successfully (soft delete)"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error deleting estimate: {str(e)}")


@router.get("/estimates/export/csv")
def export_estimates_csv():
    """Export all estimates to CSV format"""
    try:
        # Get all estimates with customer details
        pipeline = [
            {
                "$lookup": {
                    "from": "customers",
                    "let": {"customer_id": {"$toObjectId": "$customer_id"}},
                    "pipeline": [
                        {"$match": {"$expr": {"$eq": ["$_id", "$$customer_id"]}}}
                    ],
                    "as": "customer"
                }
            },
            {"$unwind": {"path": "$customer", "preserveNullAndEmptyArrays": True}},
            {"$addFields": {"customer_name": "$customer.name"}},
            {"$project": {"customer": 0}},
            {"$sort": {"created_at": -1}}
        ]
        estimates = list(estimates_collection.aggregate(pipeline))
        
        # Create CSV in memory
        output = io.StringIO()
        fieldnames = [
            "estimate_number", "customer_name", "estimate_date", "expiry_date", 
            "reference", "currency_code", "subtotal", "tax_amount", "discount_type", "discount_value",
            "total", "status", "notes", "terms"
        ]
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        
        for estimate in estimates:
            # Calculate totals
            items = estimate.get("items", [])
            subtotal = sum(item.get("quantity", 0) * item.get("rate", 0) for item in items)
            tax_amount = sum(
                (item.get("quantity", 0) * item.get("rate", 0) * item.get("tax_rate", 0) / 100)
                for item in items
            )
            
            row = {
                "estimate_number": estimate.get("estimate_number", ""),
                "customer_name": estimate.get("customer_name", ""),
                "estimate_date": str(estimate.get("estimate_date", ""))[:10] if estimate.get("estimate_date") else "",
                "expiry_date": str(estimate.get("expiry_date", ""))[:10] if estimate.get("expiry_date") else "",
                "reference": estimate.get("reference", ""),
                "currency_code": estimate.get("currency_code", "INR"),
                "subtotal": round(subtotal, 2),
                "tax_amount": round(tax_amount, 2),
                "discount_type": estimate.get("discount_type", "flat"),
                "discount_value": estimate.get("discount_value", 0),
                "total": estimate.get("total", round(subtotal + tax_amount, 2)),
                "status": estimate.get("status", "draft"),
                "notes": estimate.get("notes", ""),
                "terms": estimate.get("terms", ""),
            }
            writer.writerow(row)
        
        output.seek(0)
        
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=estimates_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error exporting estimates: {str(e)}")


@router.post("/estimates/import/csv")
async def import_estimates_csv(file: UploadFile = File(...)):
    """Import estimates from CSV file with flexible column mapping"""
    try:
        if not file.filename.endswith('.csv'):
            raise HTTPException(status_code=400, detail="File must be a CSV")
        
        contents = await file.read()
        # Try multiple encodings to handle various CSV formats
        for encoding in ['utf-8-sig', 'utf-8', 'latin-1', 'cp1252']:
            try:
                decoded = contents.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            decoded = contents.decode('utf-8', errors='replace')
        reader = csv.DictReader(io.StringIO(decoded))
        
        imported_count = 0
        errors = []
        rows = [map_csv_columns(r, ESTIMATE_COLUMN_MAPPINGS) for r in reader]
        docs_to_insert = []

        # Prefetch customer name -> id and existing estimate numbers (one query each)
        customer_names = [m.get("customer_name", "").strip() for m in rows]
        customer_ids = {
            c["name"]: str(c["_id"])
            for c in customers_collection.find(
                {"name": {"$in": [n for n in set(customer_names) if n]}}, {"name": 1})
        }
        seen_numbers = _existing_values(
            estimates_collection, "estimate_number",
            [m.get("estimate_number", "") for m in rows])

        for idx, mapped in enumerate(rows, start=2):  # Start at 2 for Excel row reference (header is row 1)
            try:
                customer_name = mapped.get("customer_name", "").strip()
                customer_id = customer_ids.get(customer_name)

                if not customer_id:
                    errors.append(f"Row {idx}: Customer '{customer_name}' not found")
                    continue

                # Check if estimate number already exists (prefetched + in-file dupes)
                estimate_number = mapped.get("estimate_number", "")
                if estimate_number:
                    if estimate_number in seen_numbers:
                        errors.append(f"Row {idx}: Estimate '{estimate_number}' already exists")
                        continue
                    seen_numbers.add(estimate_number)

                # Parse dates - support multiple date formats
                estimate_date = None
                expiry_date = None
                
                date_formats = ["%Y-%m-%d", "%d-%m-%Y", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d"]
                
                if mapped.get("estimate_date"):
                    for fmt in date_formats:
                        try:
                            estimate_date = datetime.strptime(mapped["estimate_date"], fmt)
                            break
                        except Exception:
                            continue
                    if not estimate_date:
                        estimate_date = datetime.now()
                
                if mapped.get("expiry_date"):
                    for fmt in date_formats:
                        try:
                            expiry_date = datetime.strptime(mapped["expiry_date"], fmt)
                            break
                        except Exception:
                            continue
                
                # Create estimate data
                estimate_data = {
                    "estimate_number": estimate_number or generate_estimate_number(offset=len(docs_to_insert)),
                    "customer_id": customer_id,
                    "estimate_date": estimate_date or datetime.now(),
                    "expiry_date": expiry_date,
                    "reference": mapped.get("reference", ""),
                    "currency_code": mapped.get("currency_code") or "INR",
                    "items": [],  # Items need to be added separately
                    "discount_type": mapped.get("discount_type") or "flat",
                    "discount_value": float(mapped.get("discount_value") or 0),
                    "status": mapped.get("status") or "draft",
                    "notes": mapped.get("notes", ""),
                    "terms": mapped.get("terms", ""),
                    "total": float(mapped.get("total") or 0),
                    "created_at": datetime.now(),
                    "updated_at": datetime.now(),
                }
                
                docs_to_insert.append(estimate_data)

            except Exception as row_error:
                errors.append(f"Row {idx}: {str(row_error)}")

        imported_count = _flush_import(estimates_collection, docs_to_insert)

        return {
            "message": f"Successfully imported {imported_count} estimates",
            "imported": imported_count,
            "errors": errors
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error importing estimates: {str(e)}")


# ============================================================
# INVOICES ENDPOINTS
# ============================================================

@router.get("/invoices/")
@require_any_permission(Permissions.FINANCE_INVOICE_READ, Permissions.ADMIN_ALL)
def get_invoices(
    request: Request,
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(100, ge=1, le=200, description="Records per page"),
    project_id: Optional[str] = Query(None, description="Filter by project ID"),
    customer_id: Optional[str] = Query(None, description="Filter by customer ID"),
    status: Optional[str] = Query(None, description="Filter by status"),
    search: Optional[str] = Query(None, description="Search by invoice number or customer name"),
):
    """Get invoices with customer details, paginated"""
    try:
        match_stage = {"is_deleted": {"$ne": True}}
        if project_id:
            match_stage["project_id"] = project_id
        if customer_id:
            match_stage["customer_id"] = customer_id
        if status:
            match_stage["status"] = status

        skip = (page - 1) * page_size
        pipeline = [
            {"$match": match_stage},
            {
                "$lookup": {
                    "from": "customers",
                    "let": {"customer_id": {"$toObjectId": "$customer_id"}},
                    "pipeline": [
                        {"$match": {"$expr": {"$eq": ["$_id", "$$customer_id"]}}}
                    ],
                    "as": "customer"
                }
            },
            {"$unwind": {"path": "$customer", "preserveNullAndEmptyArrays": True}},
            {"$addFields": {"customer_name": "$customer.name"}},
            {"$project": {"customer": 0}},
        ]
        if search:
            pipeline.append({"$match": {"$or": [
                {"invoice_number": {"$regex": search, "$options": "i"}},
                {"customer_name": {"$regex": search, "$options": "i"}},
            ]}})
        pipeline.extend([
            {"$sort": {"created_at": -1}},
            {"$facet": {
                "metadata": [{"$count": "total"}],
                "data": [{"$skip": skip}, {"$limit": page_size}],
            }},
        ])
        result = list(invoices_collection.aggregate(pipeline))
        data = result[0]["data"] if result else []
        total = result[0]["metadata"][0]["total"] if result and result[0]["metadata"] else 0
        import math
        pages = math.ceil(total / page_size) if total > 0 else 1
        return {
            "invoices": serialize_docs(data),
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": pages,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching invoices: {str(e)}")


@router.get("/invoices/{invoice_id}")
@require_any_permission(Permissions.FINANCE_INVOICE_READ, Permissions.ADMIN_ALL)
def get_invoice(request: Request, invoice_id: str):
    """
    Get a single invoice by ID (excluding soft-deleted).
    P0.16: Returns 404 if invoice is soft-deleted.
    """
    try:
        invoice = invoices_collection.find_one({"_id": ObjectId(invoice_id), "is_deleted": {"$ne": True}})
        if not invoice:
            raise HTTPException(status_code=404, detail="Invoice not found")
        
        # Get customer name
        if invoice.get("customer_id"):
            customer = customers_collection.find_one({"_id": ObjectId(invoice["customer_id"])})
            if customer:
                invoice["customer_name"] = customer.get("name")
                invoice["customer"] = {k: customer.get(k) for k in (
                    "name", "company_name", "gstin", "email", "billing_address_line1",
                    "billing_address_line2", "billing_address_city", "billing_address_state",
                    "billing_address_pincode", "billing_address_country")}
        stored = finance_db["company_profiles"].find_one(
            {"_id": invoice.get("branch") or ledger.DEFAULT_BRANCH})
        invoice["view"] = ledger.document_view(invoice, stored)
        return serialize_doc(invoice)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching invoice: {str(e)}")


def _require_positive_total(status, total, doc) -> None:
    """Owner 2026-12-04: an invoice past draft must have a total above 0,
    unless it is recorded as a zero-value document (credit, informational)
    with zero_value_reason."""
    if (status or "draft") in ("draft", "cancelled", "void", "deleted"):
        return
    try:
        amount = float(total or 0)
    except (TypeError, ValueError):
        amount = 0
    if amount <= 0 and not (doc.get("zero_value_reason") or "").strip():
        raise HTTPException(status_code=400, detail="Invoice total must be above 0 (or give zero_value_reason)")


def _as_dt(value) -> Optional[datetime]:
    """Dates are stored as datetimes: a string due_date never matches {"$lt": now}."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.strip().replace("Z", "")[:19])
        except ValueError:
            return None
    return None


def _refresh_customer(customer_id) -> None:
    try:
        ledger.refresh_party_totals(invoices_collection, payments_received_collection, "customer_id",
                                    customer_id, customers_collection, receivable=True)
    except Exception as e:
        logger.warning("customer totals refresh failed for %s: %s", customer_id, e)


def _refresh_vendor(vendor_id) -> None:
    try:
        ledger.refresh_party_totals(bills_collection, payments_made_collection, "vendor_id",
                                    vendor_id, vendors_collection, receivable=False)
    except Exception as e:
        logger.warning("vendor totals refresh failed for %s: %s", vendor_id, e)


@router.post("/invoices/")
@require_any_permission(Permissions.FINANCE_INVOICE_CREATE, Permissions.ADMIN_ALL)
def create_invoice(request: Request, invoice_data: Dict[str, Any] = Body(...)):
    """Create a new invoice"""
    try:
        if not invoice_data.get("customer_id"):
            raise HTTPException(status_code=400, detail="Customer is required")
        
        customer = customers_collection.find_one({"_id": ObjectId(invoice_data["customer_id"])}) or {}
        invoice_data["status"] = invoice_data.get("status", "draft")
        invoice_data["branch"] = invoice_data.get("branch") or ledger.DEFAULT_BRANCH
        cur = (invoice_data.get("currency_code") or invoice_data.get("currency")
               or customer.get("currency") or "INR").upper()
        invoice_data["currency_code"] = invoice_data["currency"] = cur
        invoice_data["invoice_date"] = _as_dt(invoice_data.get("invoice_date")) or datetime.utcnow()
        terms = int(invoice_data.get("payment_terms") or customer.get("payment_terms") or 30)
        invoice_data["payment_terms"] = terms
        invoice_data["due_date"] = _as_dt(invoice_data.get("due_date")) or \
            invoice_data["invoice_date"] + timedelta(days=terms)
        # Place of supply = the client's state (from its GSTIN); decides IGST vs CGST+SGST.
        profile = ledger.company_profile(invoice_data["branch"])
        pos = (invoice_data.get("place_of_supply") or ledger.state_code_from_gstin(customer.get("gstin"))
               or ("96" if cur != "INR" else profile["state_code"]))[:2]
        invoice_data["place_of_supply"] = pos
        invoice_data["invoice_number"] = (generate_draft_number() if invoice_data["status"] == "draft"
                                          else generate_invoice_number(branch=invoice_data["branch"],
                                                                       on=invoice_data["invoice_date"]))
        invoice_data["created_at"] = datetime.utcnow()
        invoice_data["updated_at"] = datetime.utcnow()

        calc = ledger.compute_lines(invoice_data.get("items", []), pos, profile["state_code"],
                                    export=(pos == "96"))
        calc.pop("tax_type", None)
        invoice_data.update(calc)
        invoice_data["total"] = calc["total_amount"]
        invoice_data["balance_due"] = calc["total_amount"]
        invoice_data["amount_paid"] = 0
        invoice_data["tds_amount"] = 0
        _require_positive_total(invoice_data["status"], invoice_data["total_amount"], invoice_data)

        result = invoices_collection.insert_one(invoice_data)
        invoice_data["_id"] = str(result.inserted_id)
        _refresh_customer(invoice_data["customer_id"])

        # Mirror into the canonical CRM spine (best-effort, non-fatal)
        try:
            from app.services.spine_connector import mirror_invoice_to_spine
            customer = customers_collection.find_one(
                {"_id": ObjectId(invoice_data["customer_id"])})
            customer_name = (customer or {}).get("display_name") or \
                (customer or {}).get("company_name") or (customer or {}).get("name")
            mirror_invoice_to_spine(
                {"invoice_number": invoice_data["invoice_number"],
                 "total": invoice_data["total_amount"],
                 "currency": invoice_data["currency_code"],
                 "status": invoice_data["status"],
                 "due_date": invoice_data.get("due_date")},
                customer_name, source_id=invoice_data["_id"])
        except Exception:
            pass

        return invoice_data
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error creating invoice: {str(e)}")


@router.put("/invoices/{invoice_id}")
@require_any_permission(Permissions.FINANCE_INVOICE_UPDATE, Permissions.ADMIN_ALL)
def update_invoice(request: Request, invoice_id: str, invoice_data: Dict[str, Any] = Body(...)):
    """Update an invoice"""
    try:
        invoice_data.pop("_id", None)
        invoice_data.pop("invoice_number", None)  # Don't allow changing invoice number
        invoice_data["updated_at"] = datetime.utcnow()
        current = invoices_collection.find_one({"_id": ObjectId(invoice_id)},
                                               {"status": 1, "total": 1, "total_amount": 1, "zero_value_reason": 1,
                                                "invoice_number": 1, "branch": 1, "place_of_supply": 1,
                                                "invoice_date": 1, "amount_paid": 1, "customer_id": 1}) or {}
        merged = {**current, **invoice_data}
        if invoice_data.get("items") is not None:
            profile = ledger.company_profile(merged.get("branch"))
            pos = (merged.get("place_of_supply") or profile["state_code"])[:2]
            calc = ledger.compute_lines(invoice_data["items"], pos, profile["state_code"], export=(pos == "96"))
            calc.pop("tax_type", None)
            paid = float(merged.get("amount_paid") or 0)
            invoice_data.update(calc, total=calc["total_amount"],
                                balance_due=max(0.0, round(calc["total_amount"] - paid, 2)))
            merged.update(invoice_data)
        # A draft gets its series number (CR/26-27/NNN) when it is issued.
        if (current.get("status") or "draft") == "draft" and merged.get("status") not in (None, "draft") \
                and str(current.get("invoice_number") or "").startswith("DRAFT-"):
            invoice_data["invoice_number"] = generate_invoice_number(
                branch=merged.get("branch"), on=_as_dt(merged.get("invoice_date")))
        _require_positive_total(merged.get("status"),
                                merged.get("total_amount") if merged.get("total_amount") is not None else merged.get("total"),
                                merged)

        result = invoices_collection.update_one(
            {"_id": ObjectId(invoice_id)},
            {"$set": invoice_data}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Invoice not found")
        _refresh_customer(merged.get("customer_id"))
        return {"message": "Invoice updated successfully",
                "invoice_number": invoice_data.get("invoice_number") or current.get("invoice_number")}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error updating invoice: {str(e)}")


@router.delete("/invoices/{invoice_id}")
@require_any_permission(Permissions.FINANCE_INVOICE_DELETE, Permissions.ADMIN_ALL)
def delete_invoice(request: Request, invoice_id: str):
    """
    Soft delete an invoice.
    P0.16: Finance Soft Delete - marks as deleted instead of removing.
    """
    try:
        invoice = invoices_collection.find_one({"_id": ObjectId(invoice_id)})
        if not invoice:
            raise HTTPException(status_code=404, detail="Invoice not found")
        
        # Soft delete - set is_deleted flag instead of removing
        result = invoices_collection.update_one(
            {"_id": ObjectId(invoice_id)},
            {
                "$set": {
                    "is_deleted": True,
                    "deleted_at": datetime.utcnow(),
                    "status": "deleted"
                }
            }
        )
        _refresh_customer(invoice.get("customer_id"))
        return {"message": "Invoice deleted successfully (soft delete)"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error deleting invoice: {str(e)}")


@router.get("/invoices/export/csv")
def export_invoices_csv():
    """Export all invoices to CSV format"""
    try:
        # Get all invoices with customer details
        pipeline = [
            {
                "$lookup": {
                    "from": "customers",
                    "let": {"customer_id": {"$toObjectId": "$customer_id"}},
                    "pipeline": [
                        {"$match": {"$expr": {"$eq": ["$_id", "$$customer_id"]}}}
                    ],
                    "as": "customer"
                }
            },
            {"$unwind": {"path": "$customer", "preserveNullAndEmptyArrays": True}},
            {"$addFields": {"customer_name": "$customer.name"}},
            {"$project": {"customer": 0}},
            {"$sort": {"created_at": -1}}
        ]
        invoices = list(invoices_collection.aggregate(pipeline))
        
        # Create CSV in memory
        output = io.StringIO()
        fieldnames = [
            "invoice_number", "customer_name", "invoice_date", "due_date", 
            "currency_code", "subtotal", "tax_amount", "discount_type", "discount_value",
            "total", "balance_due", "status", "payment_status", "payment_date", 
            "payment_reference", "po_reference", "notes", "terms_and_conditions"
        ]
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        
        for invoice in invoices:
            # Calculate totals
            items = invoice.get("items", [])
            subtotal = sum(item.get("quantity", 0) * item.get("rate", 0) for item in items)
            tax_amount = sum(
                (item.get("quantity", 0) * item.get("rate", 0) * item.get("tax_rate", 0) / 100)
                for item in items
            )
            
            row = {
                "invoice_number": invoice.get("invoice_number", ""),
                "customer_name": invoice.get("customer_name", ""),
                "invoice_date": str(invoice.get("invoice_date", ""))[:10] if invoice.get("invoice_date") else "",
                "due_date": str(invoice.get("due_date", ""))[:10] if invoice.get("due_date") else "",
                "currency_code": invoice.get("currency_code", "INR"),
                "subtotal": round(subtotal, 2),
                "tax_amount": round(tax_amount, 2),
                "discount_type": invoice.get("discount_type", "flat"),
                "discount_value": invoice.get("discount_value", 0),
                "total": invoice.get("total", round(subtotal + tax_amount, 2)),
                "balance_due": invoice.get("balance_due", 0),
                "status": invoice.get("status", "draft"),
                "payment_status": invoice.get("payment_status", "unpaid"),
                "payment_date": str(invoice.get("payment_date", ""))[:10] if invoice.get("payment_date") else "",
                "payment_reference": invoice.get("payment_reference", ""),
                "po_reference": invoice.get("po_reference", ""),
                "notes": invoice.get("notes", ""),
                "terms_and_conditions": invoice.get("terms_and_conditions", ""),
            }
            writer.writerow(row)
        
        output.seek(0)
        
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=invoices_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error exporting invoices: {str(e)}")


@router.post("/invoices/import/csv")
async def import_invoices_csv(file: UploadFile = File(...)):
    """Import invoices from CSV file with flexible column mapping"""
    try:
        if not file.filename.endswith('.csv'):
            raise HTTPException(status_code=400, detail="File must be a CSV")
        
        contents = await file.read()
        # Try multiple encodings to handle various CSV formats
        for encoding in ['utf-8-sig', 'utf-8', 'latin-1', 'cp1252']:
            try:
                decoded = contents.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            decoded = contents.decode('utf-8', errors='replace')
        reader = csv.DictReader(io.StringIO(decoded))
        
        imported_count = 0
        errors = []
        
        rows = [map_csv_columns(r, INVOICE_COLUMN_MAPPINGS) for r in reader]
        docs_to_insert = []

        # Prefetch customer name -> id and existing invoice numbers (one query each)
        customer_names = [m.get("customer_name", "").strip() for m in rows]
        customer_ids = {
            c["name"]: str(c["_id"])
            for c in customers_collection.find(
                {"name": {"$in": [n for n in set(customer_names) if n]}}, {"name": 1})
        }
        seen_numbers = _existing_values(
            invoices_collection, "invoice_number",
            [m.get("invoice_number", "") for m in rows])

        for idx, mapped in enumerate(rows, start=2):  # Start at 2 for Excel row reference (header is row 1)
            try:
                customer_name = mapped.get("customer_name", "").strip()
                customer_id = customer_ids.get(customer_name)

                if not customer_id:
                    errors.append(f"Row {idx}: Customer '{customer_name}' not found")
                    continue

                # Check if invoice number already exists (prefetched + in-file dupes)
                invoice_number = mapped.get("invoice_number", "")
                if invoice_number:
                    if invoice_number in seen_numbers:
                        errors.append(f"Row {idx}: Invoice '{invoice_number}' already exists")
                        continue
                    seen_numbers.add(invoice_number)

                # Parse dates - support multiple date formats
                invoice_date = None
                due_date = None
                payment_date = None
                
                date_formats = ["%Y-%m-%d", "%d-%m-%Y", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d"]
                
                if mapped.get("invoice_date"):
                    for fmt in date_formats:
                        try:
                            invoice_date = datetime.strptime(mapped["invoice_date"], fmt)
                            break
                        except Exception:
                            continue
                    if not invoice_date:
                        invoice_date = datetime.now()
                
                if mapped.get("due_date"):
                    for fmt in date_formats:
                        try:
                            due_date = datetime.strptime(mapped["due_date"], fmt)
                            break
                        except Exception:
                            continue
                
                if mapped.get("payment_date"):
                    for fmt in date_formats:
                        try:
                            payment_date = datetime.strptime(mapped["payment_date"], fmt)
                            break
                        except Exception:
                            continue
                
                # Create invoice data
                invoice_data = {
                    "invoice_number": invoice_number or generate_invoice_number(offset=len(docs_to_insert)),
                    "customer_id": customer_id,
                    "invoice_date": invoice_date or datetime.now(),
                    "due_date": due_date,
                    "currency_code": mapped.get("currency_code") or "INR",
                    "items": [],  # Items need to be added separately
                    "discount_type": mapped.get("discount_type") or "flat",
                    "discount_value": float(mapped.get("discount_value") or 0),
                    "status": mapped.get("status") or "draft",
                    "payment_status": mapped.get("payment_status") or "unpaid",
                    "payment_date": payment_date,
                    "payment_reference": mapped.get("payment_reference", ""),
                    "po_reference": mapped.get("po_reference", ""),
                    "notes": mapped.get("notes", ""),
                    "terms_and_conditions": mapped.get("terms_and_conditions", ""),
                    "total": float(mapped.get("total") or 0),
                    "balance_due": float(mapped.get("balance_due") or 0),
                    "created_at": datetime.now(),
                    "updated_at": datetime.now(),
                }
                
                docs_to_insert.append(invoice_data)

            except Exception as row_error:
                errors.append(f"Row {idx}: {str(row_error)}")

        imported_count = _flush_import(invoices_collection, docs_to_insert)

        # Mirror imported invoices into the CRM spine (best-effort, non-fatal)
        try:
            from app.services.spine_connector import mirror_invoices_bulk
            id_to_name = {v: k for k, v in customer_ids.items()}
            mirror_invoices_bulk([
                (d, id_to_name.get(d.get("customer_id")), str(d.get("_id")))
                for d in docs_to_insert
            ])
        except Exception as e:
            logger.warning(f"[spine] post-import invoice mirror skipped: {e}")

        return {
            "message": f"Imported {imported_count} invoices",
            "imported": imported_count,
            "errors": errors
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error importing invoices: {str(e)}")


# ============================================================
# BILLS ENDPOINTS
# ============================================================

@router.get("/bills/")
@require_any_permission(Permissions.FINANCE_BILL_READ, Permissions.ADMIN_ALL)
def get_bills(
    request: Request,
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(100, ge=1, le=200, description="Records per page"),
    project_id: Optional[str] = Query(None, description="Filter by project ID"),
    vendor_id: Optional[str] = Query(None, description="Filter by vendor ID"),
    status: Optional[str] = Query(None, description="Filter by status"),
    search: Optional[str] = Query(None, description="Search by bill number or vendor name"),
):
    """Get bills with vendor details, paginated"""
    try:
        match_stage = {"is_deleted": {"$ne": True}}
        if project_id:
            match_stage["project_id"] = project_id
        if vendor_id:
            match_stage["vendor_id"] = vendor_id
        if status:
            match_stage["status"] = status

        skip = (page - 1) * page_size
        pipeline = [
            {"$match": match_stage},
            {
                "$lookup": {
                    "from": "vendors",
                    "let": {"vendor_id": {"$toObjectId": "$vendor_id"}},
                    "pipeline": [
                        {"$match": {"$expr": {"$eq": ["$_id", "$$vendor_id"]}}}
                    ],
                    "as": "vendor"
                }
            },
            {"$unwind": {"path": "$vendor", "preserveNullAndEmptyArrays": True}},
            {"$addFields": {"vendor_name": "$vendor.name"}},
            {"$project": {"vendor": 0}},
        ]
        if search:
            pipeline.append({"$match": {"$or": [
                {"bill_number": {"$regex": search, "$options": "i"}},
                {"vendor_name": {"$regex": search, "$options": "i"}},
            ]}})
        pipeline.extend([
            {"$sort": {"created_at": -1}},
            {"$facet": {
                "metadata": [{"$count": "total"}],
                "data": [{"$skip": skip}, {"$limit": page_size}],
            }},
        ])
        result = list(bills_collection.aggregate(pipeline))
        data = result[0]["data"] if result else []
        total = result[0]["metadata"][0]["total"] if result and result[0]["metadata"] else 0
        import math
        pages = math.ceil(total / page_size) if total > 0 else 1
        return {
            "bills": serialize_docs(data),
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": pages,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching bills: {str(e)}")


@router.get("/bills/{bill_id}")
@require_any_permission(Permissions.FINANCE_BILL_READ, Permissions.ADMIN_ALL)
def get_bill(request: Request, bill_id: str):
    """
    Get a single bill by ID (excluding soft-deleted).
    P0.16: Returns 404 if bill is soft-deleted.
    """
    try:
        bill = bills_collection.find_one({"_id": ObjectId(bill_id), "is_deleted": {"$ne": True}})
        if not bill:
            raise HTTPException(status_code=404, detail="Bill not found")
        
        # Get vendor name
        if bill.get("vendor_id"):
            vendor = vendors_collection.find_one({"_id": ObjectId(bill["vendor_id"])})
            if vendor:
                bill["vendor_name"] = vendor.get("name")
        
        return serialize_doc(bill)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching bill: {str(e)}")


@router.post("/bills/")
@require_any_permission(Permissions.FINANCE_BILL_CREATE, Permissions.ADMIN_ALL)
def create_bill(request: Request, bill_data: Dict[str, Any] = Body(...)):
    """Create a new bill"""
    try:
        if not bill_data.get("vendor_id"):
            raise HTTPException(status_code=400, detail="Vendor is required")
        
        # Generate bill number if not provided
        if not bill_data.get("bill_number"):
            bill_data["bill_number"] = generate_bill_number()
        
        bill_data["status"] = bill_data.get("status", "pending")
        bill_data["created_at"] = datetime.utcnow()
        bill_data["updated_at"] = datetime.utcnow()
        
        # Calculate totals
        items = bill_data.get("items", [])
        subtotal = sum(item.get("quantity", 0) * item.get("rate", 0) for item in items)
        tax_total = sum((item.get("quantity", 0) * item.get("rate", 0) * item.get("tax_rate", 0) / 100) for item in items)
        bill_data["subtotal"] = subtotal
        bill_data["tax_total"] = tax_total
        bill_data["total_amount"] = subtotal + tax_total
        bill_data["balance_due"] = bill_data["total_amount"]
        bill_data["amount_paid"] = 0
        bill_data["total"] = bill_data["total_amount"]
        bill_data["tds_amount"] = 0
        bill_data["currency_code"] = bill_data["currency"] = (
            bill_data.get("currency_code") or bill_data.get("currency") or "INR").upper()

        result = bills_collection.insert_one(bill_data)
        bill_data["_id"] = str(result.inserted_id)
        _refresh_vendor(bill_data["vendor_id"])
        
        return bill_data
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error creating bill: {str(e)}")


@router.put("/bills/{bill_id}")
@require_any_permission(Permissions.FINANCE_BILL_UPDATE, Permissions.ADMIN_ALL)
def update_bill(request: Request, bill_id: str, bill_data: Dict[str, Any] = Body(...)):
    """Update a bill"""
    try:
        bill_data.pop("_id", None)
        bill_data["updated_at"] = datetime.utcnow()
        
        result = bills_collection.update_one(
            {"_id": ObjectId(bill_id)},
            {"$set": bill_data}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Bill not found")
        return {"message": "Bill updated successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error updating bill: {str(e)}")


@router.delete("/bills/{bill_id}")
@require_any_permission(Permissions.FINANCE_BILL_DELETE, Permissions.ADMIN_ALL)
def delete_bill(request: Request, bill_id: str):
    """
    Soft delete a bill.
    P0.16: Finance Soft Delete - marks as deleted instead of removing.
    """
    try:
        bill = bills_collection.find_one({"_id": ObjectId(bill_id)})
        if not bill:
            raise HTTPException(status_code=404, detail="Bill not found")
        
        # Soft delete - set is_deleted flag instead of removing
        result = bills_collection.update_one(
            {"_id": ObjectId(bill_id)},
            {
                "$set": {
                    "is_deleted": True,
                    "deleted_at": datetime.utcnow(),
                    "status": "deleted"
                }
            }
        )
        _refresh_vendor(bill.get("vendor_id"))
        return {"message": "Bill deleted successfully (soft delete)"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error deleting bill: {str(e)}")


@router.get("/bills/export/csv")
def export_bills_csv():
    """Export all bills to CSV format"""
    try:
        pipeline = [
            {
                "$lookup": {
                    "from": "vendors",
                    "let": {"vendor_id": {"$toObjectId": "$vendor_id"}},
                    "pipeline": [
                        {"$match": {"$expr": {"$eq": ["$_id", "$$vendor_id"]}}}
                    ],
                    "as": "vendor"
                }
            },
            {"$unwind": {"path": "$vendor", "preserveNullAndEmptyArrays": True}},
            {"$addFields": {"vendor_name": "$vendor.name"}},
            {"$project": {"vendor": 0}},
            {"$sort": {"created_at": -1}}
        ]
        bills = list(bills_collection.aggregate(pipeline))
        
        output = io.StringIO()
        fieldnames = [
            "bill_number", "vendor_name", "bill_date", "due_date",
            "subtotal", "tax_amount", "total", "balance_due", "status", "notes"
        ]
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        
        for bill in bills:
            items = bill.get("items", [])
            subtotal = sum(item.get("quantity", 0) * item.get("rate", 0) for item in items)
            tax_amount = sum(
                (item.get("quantity", 0) * item.get("rate", 0) * item.get("tax_rate", 0) / 100)
                for item in items
            )
            
            row = {
                "bill_number": bill.get("bill_number", ""),
                "vendor_name": bill.get("vendor_name", ""),
                "bill_date": str(bill.get("bill_date", ""))[:10] if bill.get("bill_date") else "",
                "due_date": str(bill.get("due_date", ""))[:10] if bill.get("due_date") else "",
                "subtotal": round(subtotal, 2),
                "tax_amount": round(tax_amount, 2),
                "total": bill.get("total", round(subtotal + tax_amount, 2)),
                "balance_due": bill.get("balance_due", 0),
                "status": bill.get("status", "pending"),
                "notes": bill.get("notes", ""),
            }
            writer.writerow(row)
        
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=bills_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error exporting bills: {str(e)}")


@router.post("/bills/import/csv")
async def import_bills_csv(file: UploadFile = File(...)):
    """Import bills from CSV file with flexible column mapping"""
    try:
        if not file.filename.endswith('.csv'):
            raise HTTPException(status_code=400, detail="File must be a CSV")
        
        contents = await file.read()
        # Try multiple encodings to handle various CSV formats
        for encoding in ['utf-8-sig', 'utf-8', 'latin-1', 'cp1252']:
            try:
                decoded = contents.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            decoded = contents.decode('utf-8', errors='replace')
        reader = csv.DictReader(io.StringIO(decoded))
        
        imported_count = 0
        errors = []
        
        rows = [map_csv_columns(r, BILL_COLUMN_MAPPINGS) for r in reader]
        docs_to_insert = []
        vendor_names = [m.get("vendor_name", "").strip() for m in rows]
        vendor_ids = {
            v["name"]: str(v["_id"])
            for v in vendors_collection.find(
                {"name": {"$in": [n for n in set(vendor_names) if n]}}, {"name": 1})
        }
        seen_numbers = _existing_values(
            bills_collection, "bill_number", [m.get("bill_number", "") for m in rows])

        for idx, mapped in enumerate(rows, start=2):
            try:
                vendor_name = mapped.get("vendor_name", "").strip()
                vendor_id = vendor_ids.get(vendor_name)

                if not vendor_id:
                    errors.append(f"Row {idx}: Vendor '{vendor_name}' not found")
                    continue

                bill_number = mapped.get("bill_number", "")
                if bill_number:
                    if bill_number in seen_numbers:
                        errors.append(f"Row {idx}: Bill '{bill_number}' already exists")
                        continue
                    seen_numbers.add(bill_number)

                # Parse dates - support multiple date formats
                date_formats = ["%Y-%m-%d", "%d-%m-%Y", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d"]
                bill_date = None
                due_date = None
                
                if mapped.get("bill_date"):
                    for fmt in date_formats:
                        try:
                            bill_date = datetime.strptime(mapped["bill_date"], fmt)
                            break
                        except Exception:
                            continue
                    if not bill_date:
                        bill_date = datetime.now()
                
                if mapped.get("due_date"):
                    for fmt in date_formats:
                        try:
                            due_date = datetime.strptime(mapped["due_date"], fmt)
                            break
                        except Exception:
                            continue
                
                bill_data = {
                    "bill_number": bill_number or generate_bill_number(offset=len(docs_to_insert)),
                    "vendor_id": vendor_id,
                    "bill_date": bill_date or datetime.now(),
                    "due_date": due_date,
                    "items": [],
                    "status": mapped.get("status") or "pending",
                    "notes": mapped.get("notes", ""),
                    "total": float(mapped.get("total") or 0),
                    "balance_due": float(mapped.get("balance_due") or 0),
                    "created_at": datetime.now(),
                    "updated_at": datetime.now(),
                }
                
                docs_to_insert.append(bill_data)

            except Exception as row_error:
                errors.append(f"Row {idx}: {str(row_error)}")

        imported_count = _flush_import(bills_collection, docs_to_insert)

        return {
            "message": f"Imported {imported_count} bills",
            "imported": imported_count,
            "errors": errors
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error importing bills: {str(e)}")


# ============================================================
# PURCHASE ORDERS ENDPOINTS
# ============================================================

@router.get("/purchase-orders/")
def get_purchase_orders(
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(100, ge=1, le=200, description="Records per page"),
    search: Optional[str] = Query(None, description="Search by PO number or vendor name"),
    status: Optional[str] = Query(None, description="Filter by status"),
):
    """Get purchase orders with vendor details, paginated"""
    try:
        match_stage = {}
        if status:
            match_stage["status"] = status
        skip = (page - 1) * page_size
        pipeline = [
            {"$match": match_stage} if match_stage else {"$match": {}},
            {
                "$lookup": {
                    "from": "vendors",
                    "let": {"vendor_id": {"$toObjectId": "$vendor_id"}},
                    "pipeline": [
                        {"$match": {"$expr": {"$eq": ["$_id", "$$vendor_id"]}}}
                    ],
                    "as": "vendor"
                }
            },
            {"$unwind": {"path": "$vendor", "preserveNullAndEmptyArrays": True}},
            {"$addFields": {"vendor_name": "$vendor.name"}},
            {"$project": {"vendor": 0}},
        ]
        if search:
            pipeline.append({"$match": {"$or": [
                {"po_number": {"$regex": search, "$options": "i"}},
                {"vendor_name": {"$regex": search, "$options": "i"}},
            ]}})
        pipeline.extend([
            {"$sort": {"created_at": -1}},
            {"$facet": {
                "metadata": [{"$count": "total"}],
                "data": [{"$skip": skip}, {"$limit": page_size}],
            }},
        ])
        result = list(purchase_orders_collection.aggregate(pipeline))
        data = result[0]["data"] if result else []
        total = result[0]["metadata"][0]["total"] if result and result[0]["metadata"] else 0
        import math
        pages = math.ceil(total / page_size) if total > 0 else 1
        return {
            "purchase_orders": serialize_docs(data),
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": pages,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching purchase orders: {str(e)}")


@router.post("/purchase-orders/")
def create_purchase_order(po_data: Dict[str, Any] = Body(...)):
    """Create a new purchase order"""
    try:
        if not po_data.get("vendor_id"):
            raise HTTPException(status_code=400, detail="Vendor is required")
        
        # Generate PO number if not provided
        if not po_data.get("po_number"):
            po_data["po_number"] = generate_po_number()
        
        po_data["status"] = po_data.get("status", "draft")
        po_data["created_at"] = datetime.utcnow()
        po_data["updated_at"] = datetime.utcnow()
        
        # Calculate totals - compute tax from rate if tax_amount not provided
        items = po_data.get("items", [])
        for item in items:
            quantity = float(item.get("quantity", 0) or 0)
            rate = float(item.get("rate", 0) or 0)
            tax_rate = float(item.get("tax_rate", 0) or 0)
            item["amount"] = quantity * rate
            item["tax_amount"] = (quantity * rate * tax_rate) / 100
        
        subtotal = sum(float(item.get("amount", 0) or 0) for item in items)
        tax_total = sum(float(item.get("tax_amount", 0) or 0) for item in items)
        po_data["subtotal"] = subtotal
        po_data["tax_total"] = tax_total
        po_data["total_amount"] = subtotal + tax_total
        
        result = purchase_orders_collection.insert_one(po_data)
        po_data["_id"] = str(result.inserted_id)
        return po_data
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error creating purchase order: {str(e)}")


@router.put("/purchase-orders/{po_id}")
def update_purchase_order(po_id: str, po_data: Dict[str, Any] = Body(...)):
    """Update a purchase order"""
    try:
        po_data.pop("_id", None)
        po_data["updated_at"] = datetime.utcnow()
        
        result = purchase_orders_collection.update_one(
            {"_id": ObjectId(po_id)},
            {"$set": po_data}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Purchase order not found")
        return {"message": "Purchase order updated successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error updating purchase order: {str(e)}")


@router.delete("/purchase-orders/{po_id}")
def delete_purchase_order(po_id: str):
    """Delete a purchase order"""
    try:
        result = purchase_orders_collection.delete_one({"_id": ObjectId(po_id)})
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="Purchase order not found")
        return {"message": "Purchase order deleted successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error deleting purchase order: {str(e)}")


@router.get("/purchase-orders/export/csv")
def export_purchase_orders_csv():
    """Export all purchase orders to CSV format"""
    try:
        pipeline = [
            {
                "$lookup": {
                    "from": "vendors",
                    "let": {"vendor_id": {"$toObjectId": "$vendor_id"}},
                    "pipeline": [
                        {"$match": {"$expr": {"$eq": ["$_id", "$$vendor_id"]}}}
                    ],
                    "as": "vendor"
                }
            },
            {"$unwind": {"path": "$vendor", "preserveNullAndEmptyArrays": True}},
            {"$addFields": {"vendor_name": "$vendor.name"}},
            {"$project": {"vendor": 0}},
            {"$sort": {"created_at": -1}}
        ]
        pos = list(purchase_orders_collection.aggregate(pipeline))
        
        output = io.StringIO()
        fieldnames = [
            "po_number", "vendor_name", "order_date", "expected_delivery",
            "subtotal", "tax_amount", "total", "status", "shipping_address", "notes"
        ]
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        
        for po in pos:
            items = po.get("items", [])
            subtotal = sum(item.get("quantity", 0) * item.get("rate", 0) for item in items)
            tax_amount = sum(
                (item.get("quantity", 0) * item.get("rate", 0) * item.get("tax_rate", 0) / 100)
                for item in items
            )
            
            row = {
                "po_number": po.get("po_number", ""),
                "vendor_name": po.get("vendor_name", ""),
                "order_date": str(po.get("order_date", ""))[:10] if po.get("order_date") else "",
                "expected_delivery": str(po.get("expected_delivery", ""))[:10] if po.get("expected_delivery") else "",
                "subtotal": round(subtotal, 2),
                "tax_amount": round(tax_amount, 2),
                "total": po.get("total", round(subtotal + tax_amount, 2)),
                "status": po.get("status", "draft"),
                "shipping_address": po.get("shipping_address", ""),
                "notes": po.get("notes", ""),
            }
            writer.writerow(row)
        
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=purchase_orders_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error exporting purchase orders: {str(e)}")


@router.post("/purchase-orders/import/csv")
async def import_purchase_orders_csv(file: UploadFile = File(...)):
    """Import purchase orders from CSV file"""
    try:
        if not file.filename.endswith('.csv'):
            raise HTTPException(status_code=400, detail="File must be a CSV")
        
        contents = await file.read()
        # Try multiple encodings to handle various CSV formats
        for encoding in ['utf-8-sig', 'utf-8', 'latin-1', 'cp1252']:
            try:
                decoded = contents.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            decoded = contents.decode('utf-8', errors='replace')
        reader = csv.DictReader(io.StringIO(decoded))
        
        imported_count = 0
        errors = []
        
        rows = list(reader)
        docs_to_insert = []
        vendor_names = [r.get("vendor_name", "").strip() for r in rows]
        vendor_ids = {
            v["name"]: str(v["_id"])
            for v in vendors_collection.find(
                {"name": {"$in": [n for n in set(vendor_names) if n]}}, {"name": 1})
        }
        seen_numbers = _existing_values(
            purchase_orders_collection, "po_number",
            [r.get("po_number", "") for r in rows])

        for idx, row in enumerate(rows, start=2):
            try:
                vendor_id = vendor_ids.get(row.get("vendor_name", "").strip())

                if not vendor_id:
                    errors.append(f"Row {idx}: Vendor '{row.get('vendor_name')}' not found")
                    continue

                po_number = row.get("po_number", "")
                if po_number:
                    if po_number in seen_numbers:
                        errors.append(f"Row {idx}: PO '{po_number}' already exists")
                        continue
                    seen_numbers.add(po_number)

                order_date = None
                expected_delivery = None
                if row.get("order_date"):
                    try:
                        order_date = datetime.strptime(row["order_date"], "%Y-%m-%d")
                    except Exception:
                        order_date = datetime.now()
                
                if row.get("expected_delivery"):
                    try:
                        expected_delivery = datetime.strptime(row["expected_delivery"], "%Y-%m-%d")
                    except Exception:
                        expected_delivery = None
                
                po_data = {
                    "po_number": po_number or generate_po_number(offset=len(docs_to_insert)),
                    "vendor_id": vendor_id,
                    "order_date": order_date or datetime.now(),
                    "expected_delivery": expected_delivery,
                    "items": [],
                    "status": row.get("status", "draft"),
                    "shipping_address": row.get("shipping_address", ""),
                    "notes": row.get("notes", ""),
                    "total": float(row.get("total", 0) or 0),
                    "created_at": datetime.now(),
                    "updated_at": datetime.now(),
                }
                
                docs_to_insert.append(po_data)

            except Exception as row_error:
                errors.append(f"Row {idx}: {str(row_error)}")

        imported_count = _flush_import(purchase_orders_collection, docs_to_insert)

        return {
            "message": f"Imported {imported_count} purchase orders",
            "imported": imported_count,
            "errors": errors
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error importing purchase orders: {str(e)}")


# ============================================================
# EXPENSES ENDPOINTS
# ============================================================

@router.get("/expenses/")
def get_expenses(
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(100, ge=1, le=200, description="Records per page"),
    project_id: Optional[str] = Query(None, description="Filter by project ID"),
    category: Optional[str] = Query(None, description="Filter by category"),
    approval_status: Optional[str] = Query(None, description="Filter by approval status"),
    search: Optional[str] = Query(None, description="Search by description or expense number"),
):
    """Get expenses excluding soft-deleted (paginated)"""
    try:
        query = {"is_deleted": {"$ne": True}}
        if project_id:
            query["project_id"] = project_id
        if category:
            query["category"] = category
        if approval_status:
            query["approval_status"] = approval_status
        if search:
            query["$or"] = [
                {"description": {"$regex": search, "$options": "i"}},
                {"expense_number": {"$regex": search, "$options": "i"}},
            ]
        total = expenses_collection.count_documents(query)
        skip = (page - 1) * page_size
        expenses = list(expenses_collection.find(query).sort("expense_date", -1).skip(skip).limit(page_size))
        import math
        pages = math.ceil(total / page_size) if total > 0 else 1
        return {
            "expenses": serialize_docs(expenses),
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": pages,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching expenses: {str(e)}")


@router.post("/expenses/")
def create_expense(expense_data: Dict[str, Any] = Body(...)):
    """Create a new expense"""
    try:
        if not expense_data.get("description"):
            raise HTTPException(status_code=400, detail="Description is required")
        if not expense_data.get("amount"):
            raise HTTPException(status_code=400, detail="Amount is required")
        
        expense_data["expense_number"] = generate_expense_number()
        expense_data["approval_status"] = expense_data.get("requires_approval", False) and "pending" or "approved"
        expense_data["created_at"] = datetime.utcnow()
        expense_data["updated_at"] = datetime.utcnow()
        
        result = expenses_collection.insert_one(expense_data)
        expense_data["_id"] = str(result.inserted_id)
        return expense_data
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error creating expense: {str(e)}")


@router.put("/expenses/{expense_id}")
def update_expense(expense_id: str, expense_data: Dict[str, Any] = Body(...)):
    """Update an expense"""
    try:
        expense_data.pop("_id", None)
        expense_data["updated_at"] = datetime.utcnow()
        
        result = expenses_collection.update_one(
            {"_id": ObjectId(expense_id)},
            {"$set": expense_data}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Expense not found")
        return {"message": "Expense updated successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error updating expense: {str(e)}")


@router.delete("/expenses/{expense_id}")
def delete_expense(expense_id: str):
    """
    Soft delete an expense.
    P0.16: Finance Soft Delete - marks as deleted instead of removing.
    """
    try:
        expense = expenses_collection.find_one({"_id": ObjectId(expense_id)})
        if not expense:
            raise HTTPException(status_code=404, detail="Expense not found")
        
        # Soft delete - set is_deleted flag instead of removing
        result = expenses_collection.update_one(
            {"_id": ObjectId(expense_id)},
            {
                "$set": {
                    "is_deleted": True,
                    "deleted_at": datetime.utcnow(),
                    "approval_status": "deleted"
                }
            }
        )
        return {"message": "Expense deleted successfully (soft delete)"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error deleting expense: {str(e)}")


@router.post("/expenses/auto-categorize")
def auto_categorize_expense(data: Dict[str, Any] = Body(...)):
    """Auto-categorize expense based on description"""
    description = data.get("description", "").lower()
    
    # Simple rule-based categorization
    category_rules = {
        "Office Supplies": ["office", "stationery", "paper", "pen", "printer"],
        "Travel": ["travel", "flight", "hotel", "uber", "taxi", "cab", "train"],
        "Meals & Entertainment": ["lunch", "dinner", "meal", "restaurant", "food", "coffee"],
        "Utilities": ["electricity", "water", "gas", "internet", "phone", "utility"],
        "Rent": ["rent", "lease", "property"],
        "Software & Subscriptions": ["software", "subscription", "saas", "cloud", "aws", "azure"],
        "Marketing": ["marketing", "advertising", "ads", "promotion", "campaign"],
        "Professional Services": ["consulting", "legal", "accounting", "professional"],
        "Equipment": ["equipment", "computer", "laptop", "hardware", "machine"],
        "Maintenance": ["maintenance", "repair", "service"],
        "Insurance": ["insurance", "premium"],
        "Training": ["training", "course", "workshop", "seminar"],
    }
    
    for category, keywords in category_rules.items():
        if any(keyword in description for keyword in keywords):
            return {"category": category}
    
    return {"category": "Miscellaneous"}


@router.get("/expenses/export/csv")
def export_expenses_csv():
    """Export all expenses to CSV format"""
    try:
        expenses = list(expenses_collection.find().sort("expense_date", -1))
        
        output = io.StringIO()
        fieldnames = [
            "description", "amount", "currency_code", "category", "expense_date",
            "payment_method", "reference_number", "is_billable", "approval_status", "notes"
        ]
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        
        for expense in expenses:
            row = {
                "description": expense.get("description", ""),
                "amount": expense.get("amount", 0),
                "currency_code": expense.get("currency_code", "INR"),
                "category": expense.get("category", ""),
                "expense_date": str(expense.get("expense_date", ""))[:10] if expense.get("expense_date") else "",
                "payment_method": expense.get("payment_method", ""),
                "reference_number": expense.get("reference_number", ""),
                "is_billable": expense.get("is_billable", False),
                "approval_status": expense.get("approval_status", "pending"),
                "notes": expense.get("notes", ""),
            }
            writer.writerow(row)
        
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=expenses_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error exporting expenses: {str(e)}")


@router.post("/expenses/import/csv")
async def import_expenses_csv(file: UploadFile = File(...)):
    """Import expenses from CSV file"""
    try:
        if not file.filename.endswith('.csv'):
            raise HTTPException(status_code=400, detail="File must be a CSV")
        
        contents = await file.read()
        decoded = contents.decode('utf-8')
        reader = csv.DictReader(io.StringIO(decoded))
        
        imported_count = 0
        errors = []
        docs_to_insert = []

        for idx, row in enumerate(reader, start=2):
            try:
                expense_date = None
                if row.get("expense_date"):
                    try:
                        expense_date = datetime.strptime(row["expense_date"], "%Y-%m-%d")
                    except Exception:
                        expense_date = datetime.now()
                
                expense_data = {
                    "description": row.get("description", ""),
                    "amount": float(row.get("amount", 0) or 0),
                    "currency_code": row.get("currency_code", "INR"),
                    "category": row.get("category", "Miscellaneous"),
                    "expense_date": expense_date or datetime.now(),
                    "payment_method": row.get("payment_method", "bank_transfer"),
                    "reference_number": row.get("reference_number", ""),
                    "is_billable": row.get("is_billable", "").lower() == "true",
                    "approval_status": row.get("approval_status", "pending"),
                    "notes": row.get("notes", ""),
                    "created_at": datetime.now(),
                    "updated_at": datetime.now(),
                }
                
                docs_to_insert.append(expense_data)

            except Exception as row_error:
                errors.append(f"Row {idx}: {str(row_error)}")

        imported_count = _flush_import(expenses_collection, docs_to_insert)

        return {
            "message": f"Imported {imported_count} expenses",
            "imported": imported_count,
            "errors": errors
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error importing expenses: {str(e)}")


# ============================================================
# PAYMENTS ENDPOINTS
# ============================================================

@router.get("/payments/received/")
def get_payments_received(
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(100, ge=1, le=200, description="Records per page"),
    search: Optional[str] = Query(None, description="Search by payment number or customer name"),
):
    """Get payments received, paginated"""
    try:
        skip = (page - 1) * page_size
        pipeline = [
            {
                "$lookup": {
                    "from": "customers",
                    "let": {"customer_id": {"$toObjectId": "$customer_id"}},
                    "pipeline": [
                        {"$match": {"$expr": {"$eq": ["$_id", "$$customer_id"]}}}
                    ],
                    "as": "customer"
                }
            },
            {"$unwind": {"path": "$customer", "preserveNullAndEmptyArrays": True}},
            {"$addFields": {"customer_name": "$customer.name"}},
            {"$project": {"customer": 0}},
        ]
        if search:
            pipeline.append({"$match": {"$or": [
                {"payment_number": {"$regex": search, "$options": "i"}},
                {"customer_name": {"$regex": search, "$options": "i"}},
            ]}})
        pipeline.extend([
            {"$sort": {"payment_date": -1}},
            {"$facet": {
                "metadata": [{"$count": "total"}],
                "data": [{"$skip": skip}, {"$limit": page_size}],
            }},
        ])
        result = list(payments_received_collection.aggregate(pipeline))
        data = result[0]["data"] if result else []
        total = result[0]["metadata"][0]["total"] if result and result[0]["metadata"] else 0
        import math
        pages = math.ceil(total / page_size) if total > 0 else 1
        return {
            "payments": serialize_docs(data),
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": pages,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching payments received: {str(e)}")


@router.get("/payments/made/")
def get_payments_made(
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(100, ge=1, le=200, description="Records per page"),
    search: Optional[str] = Query(None, description="Search by payment number or vendor name"),
):
    """Get payments made, paginated"""
    try:
        skip = (page - 1) * page_size
        pipeline = [
            {
                "$lookup": {
                    "from": "vendors",
                    "let": {"vendor_id": {"$toObjectId": "$vendor_id"}},
                    "pipeline": [
                        {"$match": {"$expr": {"$eq": ["$_id", "$$vendor_id"]}}}
                    ],
                    "as": "vendor"
                }
            },
            {"$unwind": {"path": "$vendor", "preserveNullAndEmptyArrays": True}},
            {"$addFields": {"vendor_name": "$vendor.name"}},
            {"$project": {"vendor": 0}},
        ]
        if search:
            pipeline.append({"$match": {"$or": [
                {"payment_number": {"$regex": search, "$options": "i"}},
                {"vendor_name": {"$regex": search, "$options": "i"}},
            ]}})
        pipeline.extend([
            {"$sort": {"payment_date": -1}},
            {"$facet": {
                "metadata": [{"$count": "total"}],
                "data": [{"$skip": skip}, {"$limit": page_size}],
            }},
        ])
        result = list(payments_made_collection.aggregate(pipeline))
        data = result[0]["data"] if result else []
        total = result[0]["metadata"][0]["total"] if result and result[0]["metadata"] else 0
        import math
        pages = math.ceil(total / page_size) if total > 0 else 1
        return {
            "payments": serialize_docs(data),
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": pages,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching payments made: {str(e)}")


def _record_payment(kind: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """The one payment rule (owner, 2026-12-24), for money received and paid.

    `amount` is the cash that moved; `tds_amount` is tax withheld (by the
    client on our invoice, or by us on a vendor's bill). Both settle the
    document, as in Zoho: amount_paid includes TDS. Cash beyond the open
    balance is kept as unapplied credit, never pushed into a negative balance.
    """
    received = kind == "received"
    docs = invoices_collection if received else bills_collection
    payments = payments_received_collection if received else payments_made_collection
    party_field = "customer_id" if received else "vendor_id"
    id_field = "invoice_id" if received else "bill_id"

    cash = float(payload.get("amount") or 0)
    tds = float(payload.get("tds_amount") or 0)
    if cash < 0 or tds < 0 or cash + tds <= 0:
        raise HTTPException(status_code=400, detail="amount (cash) and/or tds_amount must be above 0")
    ids = payload.get(id_field + "s") or ([payload[id_field]] if payload.get(id_field) else [])
    now = datetime.utcnow()
    applied, rem_cash, rem_tds, party = [], cash, tds, payload.get(party_field)
    for did in ids:
        if rem_cash + rem_tds <= 0:
            break
        try:
            doc = docs.find_one({"_id": ObjectId(str(did)), "is_deleted": {"$ne": True}})
        except Exception:
            doc = None
        if not doc:
            raise HTTPException(status_code=404, detail=f"{id_field} {did} not found")
        if party and doc.get(party_field) and str(doc.get(party_field)) != str(party):
            raise HTTPException(status_code=400, detail=f"{doc.get('invoice_number') or doc.get('bill_number')} "
                                                        f"belongs to another {party_field[:-3]}")
        party = party or doc.get(party_field)
        res = ledger.apply_payment(doc, rem_cash, rem_tds)
        if res["applied_cash"] + res["applied_tds"] <= 0:
            continue
        docs.update_one({"_id": doc["_id"]}, {"$set": {**res["set"], "updated_at": now, "last_payment_at": now}})
        rem_cash = round(rem_cash - res["applied_cash"], 2)
        rem_tds = round(rem_tds - res["applied_tds"], 2)
        applied.append({id_field: str(doc["_id"]), "amount_applied": res["applied_cash"],
                        "tds_applied": res["applied_tds"], "new_status": res["set"]["status"]})
    if not party:
        raise HTTPException(status_code=400, detail=f"{party_field} is required")
    if rem_tds > 0:
        raise HTTPException(status_code=400, detail="TDS is more than the open balance of the documents given")

    payment = {k: v for k, v in payload.items() if k not in ("_id",)}
    payment.update({
        "payment_number": generate_payment_number("RCV" if received else "PAY"),
        party_field: str(party),
        "amount": cash,
        "tds_amount": tds,
        "amount_unapplied": rem_cash,
        id_field + "s": [a[id_field] for a in applied],
        "applications": applied,
        "payment_date": _as_dt(payload.get("payment_date")) or now,
        "method": payload.get("method") or "bank_transfer",
        "currency_code": (payload.get("currency_code") or payload.get("currency") or "INR").upper(),
        "created_at": now, "updated_at": now,
    })
    if applied:
        payment[id_field] = applied[0][id_field]
    if tds:
        payment["tds_status"] = "pending_26as"
    payment["_id"] = str(payments.insert_one(payment).inserted_id)
    (_refresh_customer if received else _refresh_vendor)(party)
    return {"payment": payment, "applied": applied, "unapplied": rem_cash}


@router.post("/payments/received/")
@require_any_permission(Permissions.FINANCE_PAYMENT_CREATE, Permissions.ADMIN_ALL)
def create_payment_received(request: Request, payment_data: Dict[str, Any] = Body(...)):
    """Record a payment received from a customer (cash + any TDS the client withheld)."""
    try:
        return serialize_doc(_record_payment("received", payment_data)["payment"])
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error recording payment: {str(e)}")


@router.post("/payments/made/")
@require_any_permission(Permissions.FINANCE_PAYMENT_CREATE, Permissions.ADMIN_ALL)
def create_payment_made(request: Request, payment_data: Dict[str, Any] = Body(...)):
    """Record a payment made to a vendor (cash + any TDS we deducted)."""
    try:
        return serialize_doc(_record_payment("made", payment_data)["payment"])
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error recording payment: {str(e)}")


@router.get("/payments/received/export/csv")
def export_payments_received_csv():
    """Export all payments received to CSV format"""
    try:
        pipeline = [
            {
                "$lookup": {
                    "from": "customers",
                    "let": {"customer_id": {"$toObjectId": "$customer_id"}},
                    "pipeline": [
                        {"$match": {"$expr": {"$eq": ["$_id", "$$customer_id"]}}}
                    ],
                    "as": "customer"
                }
            },
            {"$unwind": {"path": "$customer", "preserveNullAndEmptyArrays": True}},
            {"$addFields": {"customer_name": "$customer.name"}},
            {"$project": {"customer": 0}},
            {"$sort": {"payment_date": -1}}
        ]
        payments = list(payments_received_collection.aggregate(pipeline))
        
        output = io.StringIO()
        fieldnames = [
            "customer_name", "amount", "currency_code", "payment_date",
            "payment_method", "reference_number", "notes"
        ]
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        
        for payment in payments:
            row = {
                "customer_name": payment.get("customer_name", ""),
                "amount": payment.get("amount", 0),
                "currency_code": payment.get("currency_code", "INR"),
                "payment_date": str(payment.get("payment_date", ""))[:10] if payment.get("payment_date") else "",
                "payment_method": payment.get("payment_method", ""),
                "reference_number": payment.get("reference_number", ""),
                "notes": payment.get("notes", ""),
            }
            writer.writerow(row)
        
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=payments_received_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error exporting payments received: {str(e)}")


@router.post("/payments/received/import/csv")
@require_any_permission(Permissions.FINANCE_PAYMENT_CREATE, Permissions.ADMIN_ALL)
async def import_payments_received_csv(request: Request, file: UploadFile = File(...)):
    """Import payments received from CSV file"""
    try:
        if not file.filename.endswith('.csv'):
            raise HTTPException(status_code=400, detail="File must be a CSV")
        
        contents = await file.read()
        decoded = contents.decode('utf-8')
        reader = csv.DictReader(io.StringIO(decoded))
        
        imported_count = 0
        errors = []
        rows = list(reader)
        docs_to_insert = []
        customer_names = [r.get("customer_name", "").strip() for r in rows]
        customer_ids = {
            c["name"]: str(c["_id"])
            for c in customers_collection.find(
                {"name": {"$in": [n for n in set(customer_names) if n]}}, {"name": 1})
        }

        for idx, row in enumerate(rows, start=2):
            try:
                customer_id = customer_ids.get(row.get("customer_name", "").strip())

                if not customer_id:
                    errors.append(f"Row {idx}: Customer '{row.get('customer_name')}' not found")
                    continue

                payment_date = None
                if row.get("payment_date"):
                    try:
                        payment_date = datetime.strptime(row["payment_date"], "%Y-%m-%d")
                    except Exception:
                        payment_date = datetime.now()
                
                payment_data = {
                    "customer_id": customer_id,
                    "amount": float(row.get("amount", 0) or 0),
                    "currency_code": row.get("currency_code", "INR"),
                    "payment_date": payment_date or datetime.now(),
                    "payment_method": row.get("payment_method", "bank_transfer"),
                    "reference_number": row.get("reference_number", ""),
                    "notes": row.get("notes", ""),
                    "created_at": datetime.now(),
                }
                
                docs_to_insert.append(payment_data)

            except Exception as row_error:
                errors.append(f"Row {idx}: {str(row_error)}")

        imported_count = _flush_import(payments_received_collection, docs_to_insert)

        return {
            "message": f"Imported {imported_count} payments received",
            "imported": imported_count,
            "errors": errors
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error importing payments received: {str(e)}")


@router.get("/payments/made/export/csv")
def export_payments_made_csv():
    """Export all payments made to CSV format"""
    try:
        pipeline = [
            {
                "$lookup": {
                    "from": "vendors",
                    "let": {"vendor_id": {"$toObjectId": "$vendor_id"}},
                    "pipeline": [
                        {"$match": {"$expr": {"$eq": ["$_id", "$$vendor_id"]}}}
                    ],
                    "as": "vendor"
                }
            },
            {"$unwind": {"path": "$vendor", "preserveNullAndEmptyArrays": True}},
            {"$addFields": {"vendor_name": "$vendor.name"}},
            {"$project": {"vendor": 0}},
            {"$sort": {"payment_date": -1}}
        ]
        payments = list(payments_made_collection.aggregate(pipeline))
        
        output = io.StringIO()
        fieldnames = [
            "vendor_name", "amount", "currency_code", "payment_date",
            "payment_method", "reference_number", "notes"
        ]
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        
        for payment in payments:
            row = {
                "vendor_name": payment.get("vendor_name", ""),
                "amount": payment.get("amount", 0),
                "currency_code": payment.get("currency_code", "INR"),
                "payment_date": str(payment.get("payment_date", ""))[:10] if payment.get("payment_date") else "",
                "payment_method": payment.get("payment_method", ""),
                "reference_number": payment.get("reference_number", ""),
                "notes": payment.get("notes", ""),
            }
            writer.writerow(row)
        
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=payments_made_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error exporting payments made: {str(e)}")


@router.post("/payments/made/import/csv")
@require_any_permission(Permissions.FINANCE_PAYMENT_CREATE, Permissions.ADMIN_ALL)
async def import_payments_made_csv(request: Request, file: UploadFile = File(...)):
    """Import payments made from CSV file"""
    try:
        if not file.filename.endswith('.csv'):
            raise HTTPException(status_code=400, detail="File must be a CSV")
        
        contents = await file.read()
        decoded = contents.decode('utf-8')
        reader = csv.DictReader(io.StringIO(decoded))
        
        imported_count = 0
        errors = []
        rows = list(reader)
        docs_to_insert = []
        vendor_names = [r.get("vendor_name", "").strip() for r in rows]
        vendor_ids = {
            v["name"]: str(v["_id"])
            for v in vendors_collection.find(
                {"name": {"$in": [n for n in set(vendor_names) if n]}}, {"name": 1})
        }

        for idx, row in enumerate(rows, start=2):
            try:
                vendor_id = vendor_ids.get(row.get("vendor_name", "").strip())

                if not vendor_id:
                    errors.append(f"Row {idx}: Vendor '{row.get('vendor_name')}' not found")
                    continue

                payment_date = None
                if row.get("payment_date"):
                    try:
                        payment_date = datetime.strptime(row["payment_date"], "%Y-%m-%d")
                    except Exception:
                        payment_date = datetime.now()
                
                payment_data = {
                    "vendor_id": vendor_id,
                    "amount": float(row.get("amount", 0) or 0),
                    "currency_code": row.get("currency_code", "INR"),
                    "payment_date": payment_date or datetime.now(),
                    "payment_method": row.get("payment_method", "bank_transfer"),
                    "reference_number": row.get("reference_number", ""),
                    "notes": row.get("notes", ""),
                    "created_at": datetime.now(),
                }
                
                docs_to_insert.append(payment_data)

            except Exception as row_error:
                errors.append(f"Row {idx}: {str(row_error)}")

        imported_count = _flush_import(payments_made_collection, docs_to_insert)

        return {
            "message": f"Imported {imported_count} payments made",
            "imported": imported_count,
            "errors": errors
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error importing payments made: {str(e)}")


# ============================================================
# DASHBOARD ENDPOINTS
# ============================================================

def dashboard_figures(invoices: List[Dict[str, Any]], bills: List[Dict[str, Any]],
                      expenses: List[Dict[str, Any]], received: List[Dict[str, Any]],
                      made: List[Dict[str, Any]], now: datetime, currency: str = "INR") -> Dict[str, Any]:
    """Dashboard money, one currency at a time (INR and USD are never added).

    Revenue and profit are before GST (GST collected is owed to the government,
    GST on bills is input credit). Issued invoices count whether paid, partly
    paid or overdue; drafts, cancelled, written-off, deleted and inter-company
    invoices don't. Bills still pending verification against Zoho don't count.
    """
    cur = lambda d: ledger.currency_of(d) == currency
    issued = [d for d in invoices if cur(d) and not d.get("is_deleted") and not d.get("intercompany")
              and (d.get("status") or "draft") not in ledger.CLOSED_STATUSES]
    live_bills = [b for b in bills if cur(b) and not b.get("is_deleted")
                  and (b.get("status") or "") not in ledger.CLOSED_STATUSES
                  and b.get("verification_status") != "pending_verification"]
    open_inv = [d for d in issued if ledger.inv_balance(d) > ledger.EPS]
    overdue = [d for d in open_inv if (_as_dt(d.get("due_date")) or now) < now]
    gst_hold = [d for d in open_inv if ledger.gst_pending(d)]
    revenue = sum(ledger.inv_net(d) for d in issued)
    bill_cost = sum(ledger.inv_net(b) for b in live_bills)
    exp_cost = sum(float(e.get("amount") or 0) - float(e.get("tax_amount") or 0) for e in expenses
                   if cur(e) and e.get("approval_status") == "approved" and not e.get("is_deleted"))
    net = revenue - bill_cost - exp_cost
    cash_in = sum(float(p.get("amount") or 0) for p in received if cur(p))
    cash_out = sum(float(p.get("amount") or 0) for p in made if cur(p))
    return {
        "revenue": {"total_sales": round(revenue, 2), "gross_with_gst": round(sum(ledger.inv_total(d) for d in issued), 2),
                    "total_invoices": len(issued)},
        "expenses": {"total": round(bill_cost + exp_cost, 2), "bills": round(bill_cost, 2), "expenses": round(exp_cost, 2)},
        "profitability": {"net_profit": round(net, 2),
                          "profit_margin": round(net / revenue * 100, 1) if revenue > 0 else 0},
        "cash_flow": {"net_flow": round(cash_in - cash_out, 2), "received": round(cash_in, 2), "paid": round(cash_out, 2)},
        "receivables": {"outstanding": round(sum(ledger.inv_balance(d) for d in open_inv), 2),
                        "overdue_count": len(overdue),
                        "overdue_amount": round(sum(ledger.inv_balance(d) for d in overdue), 2),
                        "gst_pending_count": len(gst_hold),
                        "gst_pending_amount": round(sum(ledger.inv_balance(d) for d in gst_hold), 2)},
        "payables": {"outstanding": round(sum(ledger.inv_balance(b) for b in live_bills), 2),
                     "unverified_bills": sum(1 for b in bills if cur(b) and not b.get("is_deleted")
                                             and b.get("verification_status") == "pending_verification")},
        "tds": {"receivable": round(sum(float(d.get("tds_amount") or 0) for d in issued
                                        if d.get("tds_status") != "claimed"), 2),
                "payable": round(sum(float(b.get("tds_amount") or 0) for b in live_bills
                                     if b.get("tds_status") != "deposited"), 2)},
    }


@router.get("/dashboard/summary")
def get_dashboard_summary(currency: str = Query("INR")):
    """Finance dashboard: KPIs for one currency (default INR), plus the other
    currencies' figures under by_currency."""
    try:
        now = datetime.utcnow()
        inv_fields = {"invoice_number": 1, "customer_id": 1, "status": 1, "total": 1, "total_amount": 1,
                      "subtotal": 1, "tax_total": 1, "tax_amount": 1, "balance_due": 1, "amount_paid": 1,
                      "tds_amount": 1, "tds_status": 1, "due_date": 1, "currency": 1, "currency_code": 1,
                      "is_deleted": 1, "intercompany": 1, "created_at": 1}
        invoices = list(invoices_collection.find({}, inv_fields))
        bills = list(bills_collection.find({}, {k: 1 for k in list(inv_fields) + ["verification_status"]}))
        expenses = list(expenses_collection.find({}, {"amount": 1, "tax_amount": 1, "currency": 1,
                                                      "currency_code": 1, "approval_status": 1, "is_deleted": 1}))
        received = list(payments_received_collection.find({}, {"amount": 1, "currency": 1, "currency_code": 1}))
        made = list(payments_made_collection.find({}, {"amount": 1, "currency": 1, "currency_code": 1}))

        currency = (currency or "INR").upper()
        kpis = dashboard_figures(invoices, bills, expenses, received, made, now, currency)
        others = sorted({ledger.currency_of(d) for d in invoices + bills} - {currency})
        by_currency = {c: dashboard_figures(invoices, bills, expenses, received, made, now, c) for c in others}

        recent_invoices = sorted((d for d in invoices if not d.get("is_deleted")),
                                 key=lambda d: d.get("created_at") or datetime.min, reverse=True)[:5]
        recent_payments = list(payments_received_collection.find().sort("created_at", -1).limit(5))
        activities = [{"type": "invoice", "description": f"Invoice {d.get('invoice_number')} created",
                       "amount": ledger.inv_total(d), "currency": ledger.currency_of(d),
                       "date": (d.get("created_at") or now).isoformat()} for d in recent_invoices]
        activities += [{"type": "payment", "description": f"Payment {p.get('payment_number')} received",
                        "amount": float(p.get("amount") or 0), "currency": ledger.currency_of(p),
                        "date": (p.get("created_at") or now).isoformat()} for p in recent_payments]
        activities.sort(key=lambda x: x["date"], reverse=True)

        revenue_by_customer: Dict[str, float] = {}
        for d in invoices:
            if (ledger.currency_of(d) == currency and not d.get("is_deleted") and not d.get("intercompany")
                    and (d.get("status") or "draft") not in ledger.CLOSED_STATUSES and d.get("customer_id")):
                key = str(d["customer_id"])
                revenue_by_customer[key] = revenue_by_customer.get(key, 0) + ledger.inv_net(d)
        top_customers = []
        for cid, total in sorted(revenue_by_customer.items(), key=lambda kv: -kv[1])[:5]:
            try:
                c = customers_collection.find_one({"_id": ObjectId(cid)}, {"name": 1, "company_name": 1})
            except Exception:
                c = None
            if c:
                top_customers.append({"name": c.get("company_name") or c.get("name") or "Unknown",
                                      "revenue": round(total, 2)})

        return {"currency": currency, "kpis": kpis, "by_currency": by_currency,
                "recent_activities": activities[:10], "top_customers": top_customers,
                "unread_notifications": []}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching dashboard data: {str(e)}")


# ============================================
# ASYNC BACKGROUND TASK ENDPOINTS
# ============================================

@router.post("/async/export/{export_type}")
def start_async_export(
    export_type: str = Path(..., description="Type: customers, invoices, bills"),
    start_date: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)"),
    end_date: Optional[str] = Query(None, description="End date (YYYY-MM-DD)")
):
    """
    Start an async export task. Returns operation_id for polling.
    Supported types: customers, invoices, bills
    """
    try:
        from tasks.async_helpers import start_finance_export
        
        result = start_finance_export(export_type, start_date, end_date)
        return {
            "success": True,
            "message": f"Export started for {export_type}",
            **result
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ImportError:
        raise HTTPException(status_code=503, detail="Async task system not configured")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/async/import/{import_type}")
async def start_async_import(
    import_type: str = Path(..., description="Type: customers, invoices"),
    file: UploadFile = File(...)
):
    """
    Start an async import task from CSV file. Returns operation_id for polling.
    Supported types: customers, invoices
    """
    try:
        from tasks.async_helpers import start_finance_import
        
        # Read file content
        csv_content = (await file.read()).decode('utf-8')
        
        result = start_finance_import(import_type, csv_content)
        return {
            "success": True,
            "message": f"Import started for {import_type}",
            "filename": file.filename,
            **result
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ImportError:
        raise HTTPException(status_code=503, detail="Async task system not configured")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/async/summary")
def start_async_finance_summary(
    start_date: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)"),
    end_date: Optional[str] = Query(None, description="End date (YYYY-MM-DD)")
):
    """
    Generate comprehensive finance summary report in background.
    Returns operation_id for polling progress.
    """
    try:
        from tasks.async_helpers import start_finance_summary
        
        result = start_finance_summary(start_date, end_date)
        return {
            "success": True,
            "message": "Finance summary generation started",
            **result
        }
    except ImportError:
        raise HTTPException(status_code=503, detail="Async task system not configured")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/async/customers/bulk-delete")
def start_async_bulk_delete_customers(
    data: Dict[str, Any] = Body(...)
):
    """
    Bulk delete customers in background with dependency checking.
    Returns operation_id for polling progress.
    """
    try:
        from tasks.async_helpers import start_bulk_delete_customers
        
        customer_ids = data.get("customer_ids", [])
        if not customer_ids:
            raise HTTPException(status_code=400, detail="No customer_ids provided")
        
        result = start_bulk_delete_customers(customer_ids)
        return {
            "success": True,
            "message": f"Bulk delete started for {len(customer_ids)} customers",
            **result
        }
    except HTTPException:
        raise
    except ImportError:
        raise HTTPException(status_code=503, detail="Async task system not configured")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/async/exports/{export_id}")
def get_export_file(export_id: str):
    """
    Download a completed export file.
    """
    try:
        from db import finance
        from bson import ObjectId

        exports_collection = finance()['export_files']
        export = exports_collection.find_one({'_id': ObjectId(export_id)})
        
        if not export:
            raise HTTPException(status_code=404, detail="Export not found")
        
        content = export.get('content', '')
        export_type = export.get('type', 'export')
        
        return StreamingResponse(
            io.StringIO(content),
            media_type="text/csv",
            headers={
                "Content-Disposition": f"attachment; filename={export_type}_{export_id}.csv"
            }
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ---------------------------------------------------------------------------
# Open invoice follow-up + payment reconciliation (Step 8)
# ---------------------------------------------------------------------------

@router.get("/invoices/open-followups")
def list_open_invoice_followups(
    days_overdue: int = Query(0, description="Minimum days past due"),
    limit: int = Query(100, ge=1, le=500),
):
    """List open/overdue invoices needing follow-up."""
    try:
        now = datetime.utcnow()
        query = {"status": {"$in": ["draft", "pending", "sent", "overdue", "partial"]}}
        invoices = list(invoices_collection.find(query).sort("due_date", 1).limit(limit * 2))
        results = []
        for inv in invoices:
            if hasattr(inv.get("_id"), "__str__"):
                inv["_id"] = str(inv["_id"])
            due = inv.get("due_date")
            overdue_days = 0
            if due:
                if isinstance(due, str):
                    try:
                        due = datetime.fromisoformat(due.replace("Z", ""))
                    except Exception:
                        due = None
                if isinstance(due, datetime):
                    overdue_days = max(0, (now - due).days)
            if overdue_days < days_overdue:
                continue
            total = float(inv.get("total_amount") or inv.get("total") or 0)
            paid = float(inv.get("amount_paid") or 0)
            results.append({
                "invoice_id": inv.get("_id"),
                "invoice_number": inv.get("invoice_number") or inv.get("document_number"),
                "customer_id": inv.get("customer_id"),
                "project_id": inv.get("project_id"),
                "total_amount": total,
                "amount_paid": paid,
                "balance_due": float(inv.get("balance_due") or max(0, total - paid)),
                "due_date": inv.get("due_date"),
                "overdue_days": overdue_days,
                "status": inv.get("status"),
                "followup_priority": "high" if overdue_days >= 30 else ("medium" if overdue_days >= 7 else "normal"),
            })
            if len(results) >= limit:
                break
        return {"count": len(results), "invoices": results, "as_of": now.isoformat()}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/payments/reconcile")
@require_any_permission(Permissions.FINANCE_PAYMENT_CREATE, Permissions.ADMIN_ALL)
def reconcile_payment(request: Request, payload: Dict[str, Any] = Body(...)):
    """Apply one payment (cash + TDS) to one or more invoices, oldest first as given."""
    try:
        out = _record_payment("received", payload)
        return serialize_doc({"message": "Payment reconciled", **out})
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/invoices/{invoice_id}/followup")
def record_invoice_followup(invoice_id: str, payload: Dict[str, Any] = Body(default={})):
    """Record a follow-up action on an open invoice."""
    try:
        inv = invoices_collection.find_one({"_id": ObjectId(invoice_id)})
        if not inv:
            raise HTTPException(status_code=404, detail="Invoice not found")
        now = datetime.utcnow()
        entry = {
            "at": now,
            "channel": payload.get("channel") or "email",
            "note": payload.get("note") or "Follow-up recorded",
            "by": payload.get("by") or "system",
        }
        invoices_collection.update_one(
            {"_id": ObjectId(invoice_id)},
            {"$push": {"followups": entry},
             "$set": {"last_followup_at": now, "updated_at": now}},
        )
        return {"message": "Follow-up recorded", "invoice_id": invoice_id, "entry": entry}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ---------------------------------------------------------------------------
# Actions behind the Finance row buttons that used to do nothing (2026-10-02)
# ---------------------------------------------------------------------------
_CLOSED_INVOICE = {"paid", "void", "draft", "cancelled", "canceled", "written_off"}


def _customer_or_404(customer_id: str) -> Dict[str, Any]:
    try:
        doc = customers_collection.find_one({"_id": ObjectId(customer_id)})
    except Exception:
        doc = None
    if not doc:
        raise HTTPException(status_code=404, detail="Customer not found")
    return doc


def _pending_invoices(customer_id: str) -> List[Dict[str, Any]]:
    from app.services import finance_automation as fa
    ids = [customer_id]
    try:
        ids.append(ObjectId(customer_id))
    except Exception:
        pass
    out = []
    for inv in invoices_collection.find({"customer_id": {"$in": ids}, "is_deleted": {"$ne": True}}):
        if str(inv.get("status") or "").lower() not in _CLOSED_INVOICE and fa._balance(inv) > 0:
            out.append(inv)
    return out


@router.get("/customers/{customer_id}/statement")
def customer_statement(customer_id: str):
    """The customer's statement of unpaid invoices, as on today (printable HTML)."""
    from app.services import finance_automation as fa
    customer = _customer_or_404(customer_id)
    name = customer.get("company_name") or customer.get("name") or "Client"
    invs = _pending_invoices(customer_id)
    st = fa.statement_html(name, invs, datetime.utcnow())
    return {**st, "customer_name": name, "count": len(invs), "to": fa.statement_recipient(finance_db, customer)}


@router.post("/customers/{customer_id}/statement/draft")
def customer_statement_draft(customer_id: str):
    """The same statement as a Gmail DRAFT to the client's billing contact."""
    from app.services import finance_automation as fa
    st = customer_statement(customer_id)
    if not st["count"]:
        raise HTTPException(status_code=400, detail="No unpaid invoices for this customer")
    if not st["to"]:
        raise HTTPException(status_code=400, detail="No billing email on file for this customer")
    res = fa._draft([st["to"]], st["subject"], st["plain"])
    if not res.get("success"):
        raise HTTPException(status_code=502, detail=f"Could not create the draft: {res.get('error')}")
    return {"to": st["to"], "draft_id": res.get("draft_id"), "count": st["count"]}


@router.post("/invoices/{invoice_id}/email-draft")
def invoice_email_draft(invoice_id: str):
    """A Gmail DRAFT to the client's billing contact with the invoice details.
    The official PDF lives in Zoho Books, so a person attaches it and sends."""
    from app.services import finance_automation as fa
    try:
        inv = invoices_collection.find_one({"_id": ObjectId(invoice_id)})
    except Exception:
        inv = None
    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found")
    customer = {}
    if inv.get("customer_id"):
        try:
            customer = customers_collection.find_one({"_id": ObjectId(str(inv["customer_id"]))}) or {}
        except Exception:
            customer = {}
    to = fa.statement_recipient(finance_db, customer) if customer else None
    if not to:
        raise HTTPException(status_code=400, detail="No billing email on file for this invoice's customer")
    name = customer.get("company_name") or customer.get("name") or "there"
    cur = inv.get("currency_code") or inv.get("currency") or ""
    num = inv.get("invoice_number") or invoice_id
    lines = [f"Dear {name},", "", f"Please find attached invoice {num}.", "",
             f"Invoice date: {(fa._as_dt(inv.get('invoice_date')) or datetime.utcnow()).strftime('%d %b %Y')}"]
    due = fa._as_dt(inv.get("due_date"))
    if due:
        lines.append(f"Due date: {due.strftime('%d %b %Y')}")
    lines.append(f"Amount: {cur} {float(inv.get('total_amount') or inv.get('total') or 0):,.2f}")
    if fa._balance(inv) and fa._balance(inv) != float(inv.get("total_amount") or 0):
        lines.append(f"Balance due: {cur} {fa._balance(inv):,.2f}")
    if inv.get("po_reference"):
        lines.append(f"PO reference: {inv['po_reference']}")
    lines += ["", "Please let us know if you need anything else to process the payment.", "", "Best regards,", "Accounts"]
    res = fa._draft([to], f"Invoice {num}", "\n".join(lines))
    if not res.get("success"):
        raise HTTPException(status_code=502, detail=f"Could not create the draft: {res.get('error')}")
    now = datetime.utcnow()
    invoices_collection.update_one({"_id": inv["_id"]}, {
        "$push": {"followups": {"at": now, "channel": "email", "note": f"Invoice email drafted to {to}", "by": "user"}},
        "$set": {"last_followup_at": now, "updated_at": now}})
    return {"to": to, "draft_id": res.get("draft_id")}


@router.get("/reports/{report_type:path}")
def finance_report(report_type: str, start_date: Optional[str] = None, end_date: Optional[str] = None):
    """P&L, balance sheet, cash flow, GST and aging (the Reports page asked for
    these and none existed). Amounts in INR; see app/services/finance_reports.py."""
    from app.services.finance_reports import REPORTS
    fn = REPORTS.get(report_type.strip("/"))
    if not fn:
        raise HTTPException(status_code=404, detail=f"Unknown report: {report_type}")
    return fn(finance_db, start_date, end_date)


_RECEIPT_TYPES = ("image/", "application/pdf")


@router.post("/expenses/{expense_id}/receipt")
async def upload_expense_receipt(expense_id: str, file: UploadFile = File(...)):
    """Attach a receipt (image or PDF, up to 10 MB). Stored apart from the
    expense so lists stay light; re-uploading replaces it."""
    import base64
    try:
        oid = ObjectId(expense_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Expense not found")
    if not expenses_collection.find_one({"_id": oid}, {"_id": 1}):
        raise HTTPException(status_code=404, detail="Expense not found")
    mime = file.content_type or "application/octet-stream"
    if not mime.startswith(_RECEIPT_TYPES):
        raise HTTPException(status_code=400, detail="Receipts must be an image or a PDF")
    data = await file.read()
    if len(data) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Receipt too large (max 10 MB)")
    now = datetime.utcnow()
    meta = {"filename": file.filename or "receipt", "mime_type": mime, "size_bytes": len(data), "uploaded_at": now}
    finance_db["expense_receipts"].replace_one(
        {"expense_id": expense_id}, {"expense_id": expense_id, **meta, "content_b64": base64.b64encode(data).decode()},
        upsert=True)
    expenses_collection.update_one({"_id": oid}, {"$set": {"receipt": meta, "updated_at": now}})
    return {"ok": True, **meta}


@router.get("/expenses/{expense_id}/receipt")
def get_expense_receipt(expense_id: str):
    import base64
    from fastapi.responses import Response
    doc = finance_db["expense_receipts"].find_one({"expense_id": expense_id})
    if not doc:
        raise HTTPException(status_code=404, detail="No receipt attached")
    name = (doc.get("filename") or "receipt").replace('"', "")
    return Response(content=base64.b64decode(doc["content_b64"]), media_type=doc.get("mime_type") or "application/octet-stream",
                    headers={"Content-Disposition": f'inline; filename="{name}"'})
