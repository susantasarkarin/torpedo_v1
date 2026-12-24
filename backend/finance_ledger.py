"""One set of money rules for finance_db (owner, 2026-12-24).

Everything that reads an invoice/bill amount, applies a payment, splits GST or
issues a document number goes through here, so the dashboard, the payment
endpoints, the daily automation and the invoice page agree.

Conventions, matching Zoho Books (the source of truth):
  * amount_paid includes TDS withheld by the client. tds_amount is the part of
    amount_paid that arrived as a TDS deduction, claimable via Form 26AS.
    CR/2627/008: total 70,800, paid 54,000 cash + 6,000 TDS -> amount_paid
    60,000, tds_amount 6,000, balance_due 10,800.
  * An invoice whose only open balance is its GST is "GST pending": the
    client paid the base amount and holds the GST (usually until it shows in
    their GSTR-2B).
  * Money fields have legacy spellings: total / total_amount and
    currency / currency_code. Read with inv_total() and currency_of(); new
    writes set both.

Pure functions, except next_number() and refresh_party_totals(), which take
the collections they touch.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from pymongo import ReturnDocument

# ---------------------------------------------------------------------------
# companies (branches) that issue invoices
# ---------------------------------------------------------------------------
# Only what numbering and GST need lives in code. Legal identifiers, address
# and bank details for the printed invoice are data: finance_db.company_profiles
# ({_id: branch name, legal_name, address, cin, pan, tan, gstin, email, bank{}}),
# kept on the server, never in the repo.
COMPANY_PROFILES: Dict[str, Dict[str, Any]] = {
    "Cogentix Research": {"prefix": "CR", "legal_name": "Cogentix Research Pvt Ltd.", "state_code": "29"},
    "Survey Fieldwork": {"prefix": "SF", "legal_name": "Survey Fieldwork", "state_code": ""},
}
DEFAULT_BRANCH = "Cogentix Research"

STATE_NAMES = {
    "01": "Jammu and Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh",
    "05": "Uttarakhand", "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh",
    "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur",
    "15": "Mizoram", "16": "Tripura", "17": "Meghalaya", "18": "Assam", "19": "West Bengal",
    "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh", "24": "Gujarat",
    "26": "Dadra and Nagar Haveli and Daman and Diu", "27": "Maharashtra", "29": "Karnataka",
    "30": "Goa", "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry",
    "35": "Andaman and Nicobar Islands", "36": "Telangana", "37": "Andhra Pradesh", "38": "Ladakh",
    "96": "Other Country",
}

CLOSED_STATUSES = ("draft", "cancelled", "void", "deleted", "written_off")
OPEN_STATUSES = ("sent", "partial", "overdue", "pending")
EPS = 0.01


def company_profile(branch: Optional[str], stored: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Code defaults overlaid with the stored profile (finance_db.company_profiles)."""
    base = dict(COMPANY_PROFILES.get((branch or "").strip()) or COMPANY_PROFILES[DEFAULT_BRANCH])
    for k, v in (stored or {}).items():
        if k != "_id" and v not in (None, ""):
            base[k] = v
    return base


# ---------------------------------------------------------------------------
# reading amounts
# ---------------------------------------------------------------------------
def _f(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def inv_total(doc: Dict[str, Any]) -> float:
    """Gross total (incl. GST). total_amount wins; total is the Zoho spelling."""
    if doc.get("total_amount") not in (None, ""):
        return _f(doc.get("total_amount"))
    return _f(doc.get("total"))


def inv_tax(doc: Dict[str, Any]) -> float:
    for key in ("tax_total", "tax_amount"):
        if doc.get(key) not in (None, ""):
            return _f(doc.get(key))
    sub = doc.get("subtotal")
    if sub not in (None, "") and inv_total(doc) > 0:
        return max(0.0, round(inv_total(doc) - _f(sub), 2))
    return 0.0


def inv_net(doc: Dict[str, Any]) -> float:
    """Total before GST: GST is not income or cost (input credit / output liability)."""
    return round(inv_total(doc) - inv_tax(doc), 2)


def inv_balance(doc: Dict[str, Any]) -> float:
    if doc.get("balance_due") not in (None, ""):
        return max(0.0, _f(doc.get("balance_due")))
    return max(0.0, round(inv_total(doc) - _f(doc.get("amount_paid")), 2))


def currency_of(doc: Dict[str, Any]) -> str:
    return (doc.get("currency_code") or doc.get("currency") or "INR").strip().upper() or "INR"


def gst_pending(doc: Dict[str, Any]) -> bool:
    """The open balance is exactly the invoice's GST (client paid the base, held the tax)."""
    tax, bal = inv_tax(doc), inv_balance(doc)
    return tax > 0 and bal > 0 and abs(bal - tax) <= 1.0


# ---------------------------------------------------------------------------
# applying a payment (the single rule for every payment path)
# ---------------------------------------------------------------------------
def apply_payment(doc: Dict[str, Any], cash: float, tds: float = 0.0) -> Dict[str, Any]:
    """Apply cash + TDS withheld to one invoice or bill.

    Never over-applies: what exceeds the balance comes back as unapplied cash
    (TDS is applied first, since a deduction can't be a credit). Returns the
    fields to $set plus applied_cash / applied_tds / unapplied.
    """
    total = inv_total(doc)
    paid = _f(doc.get("amount_paid"))
    due = max(0.0, round(total - paid, 2))
    tds = max(0.0, _f(tds))
    cash = max(0.0, _f(cash))
    applied_tds = min(tds, due)
    applied_cash = min(cash, max(0.0, due - applied_tds))
    new_paid = round(paid + applied_tds + applied_cash, 2)
    balance = max(0.0, round(total - new_paid, 2))
    if balance <= EPS:
        status = "paid"
    elif new_paid > 0:
        status = "partial"
    else:
        status = doc.get("status") or "sent"
    fields = {
        "amount_paid": new_paid,
        "balance_due": balance,
        "status": status,
        "payment_status": "paid" if status == "paid" else ("partial" if new_paid > 0 else "unpaid"),
    }
    if applied_tds:
        fields["tds_amount"] = round(_f(doc.get("tds_amount")) + applied_tds, 2)
        fields["tds_status"] = doc.get("tds_status") or "pending_26as"
    return {"set": fields, "applied_cash": round(applied_cash, 2), "applied_tds": round(applied_tds, 2),
            "unapplied": round(cash - applied_cash + (tds - applied_tds), 2)}


# ---------------------------------------------------------------------------
# GST split by place of supply
# ---------------------------------------------------------------------------
def state_code_from_gstin(gstin: Optional[str]) -> str:
    g = (gstin or "").strip()
    return g[:2] if re.match(r"^\d{2}", g) else ""


def compute_lines(items: Iterable[Dict[str, Any]], place_of_supply: str,
                  company_state: str = "29", export: bool = False) -> Dict[str, Any]:
    """Per-line amount and GST, and totals. Same state -> CGST+SGST halves;
    other state -> IGST; export (place of supply 96 / foreign) -> no GST unless
    the line sets one (LUT exports are zero-rated)."""
    pos = (place_of_supply or "").strip()[:2]
    intra = bool(pos) and pos == company_state
    out, subtotal, cgst, sgst, igst = [], 0.0, 0.0, 0.0, 0.0
    for raw in items or []:
        it = dict(raw)
        qty = _f(it.get("quantity", 1))
        rate = _f(it.get("rate"))
        amount = round(qty * rate, 2) if (qty or rate) else round(_f(it.get("amount")), 2)
        pct = _f(it.get("tax_percent", it.get("tax_rate", 0)))
        if export and not it.get("tax_percent") and not it.get("tax_rate"):
            pct = 0.0
        tax = round(amount * pct / 100, 2)
        it.update({"quantity": qty, "rate": rate, "amount": amount, "tax_percent": pct, "tax_amount": tax})
        if intra:
            half = round(tax / 2, 2)
            it.update({"cgst": half, "sgst": round(tax - half, 2), "igst": 0.0})
            cgst += half
            sgst += tax - half
        else:
            it.update({"cgst": 0.0, "sgst": 0.0, "igst": tax})
            igst += tax
        subtotal += amount
        out.append(it)
    tax_total = round(cgst + sgst + igst, 2)
    return {"items": out, "subtotal": round(subtotal, 2), "cgst_total": round(cgst, 2),
            "sgst_total": round(sgst, 2), "igst_total": round(igst, 2), "tax_total": tax_total,
            "total_amount": round(subtotal + tax_total, 2), "tax_type": "intra" if intra else "inter"}


# ---------------------------------------------------------------------------
# amount in words (Indian numbering: lakh, crore)
# ---------------------------------------------------------------------------
_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten",
         "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen",
         "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]
CURRENCY_WORDS = {"INR": ("Indian Rupee", "Paise"), "USD": ("US Dollar", "Cents"),
                  "GBP": ("Pound Sterling", "Pence"), "EUR": ("Euro", "Cents")}


def _two(n: int) -> str:
    return _ONES[n] if n < 20 else (_TENS[n // 10] + (" " + _ONES[n % 10] if n % 10 else ""))


def _three(n: int) -> str:
    h, r = divmod(n, 100)
    return " ".join(p for p in ((_ONES[h] + " Hundred") if h else "", _two(r) if r else "") if p)


def number_in_words(n: int) -> str:
    if n == 0:
        return "Zero"
    parts = []
    crore, n = divmod(n, 10_000_000)
    lakh, n = divmod(n, 100_000)
    thousand, n = divmod(n, 1000)
    if crore:
        parts.append(number_in_words(crore) + " Crore")
    if lakh:
        parts.append(_two(lakh) + " Lakh")
    if thousand:
        parts.append(_two(thousand) + " Thousand")
    if n:
        parts.append(_three(n))
    return " ".join(parts)


def amount_in_words(amount: float, currency: str = "INR") -> str:
    """70800 -> 'Indian Rupee Seventy Thousand Eight Hundred Only' (as Zoho prints it)."""
    major, minor = CURRENCY_WORDS.get((currency or "INR").upper(), (currency or "", "Cents"))
    whole = int(round(_f(amount), 2))
    frac = int(round((round(_f(amount), 2) - whole) * 100))
    words = f"{major} {number_in_words(whole)}".strip()
    if frac:
        words += f" and {_two(frac)} {minor}"
    return words + " Only"


# ---------------------------------------------------------------------------
# document numbers
# ---------------------------------------------------------------------------
def fy_label(on: Optional[datetime] = None) -> str:
    """Indian financial year April-March: 2026-12-24 -> '26-27', 2027-03-31 -> '26-27'."""
    on = on or datetime.utcnow()
    start = on.year if on.month >= 4 else on.year - 1
    return f"{start % 100:02d}-{(start + 1) % 100:02d}"


def invoice_series_max(numbers: Iterable[str], prefix: str, fy: str) -> int:
    """Highest serial already used in this FY, in either spelling
    (CR/2627/008 early 2026-27, CR/26-27/032 later)."""
    compact = fy.replace("-", "")
    pat = re.compile(rf"^{re.escape(prefix)}/(?:{re.escape(fy)}|{re.escape(compact)})/(\d+)$")
    best = 0
    for num in numbers:
        m = pat.match((num or "").strip())
        if m:
            best = max(best, int(m.group(1)))
    return best


def next_number(counters, key: str, floor: int) -> int:
    """Atomic serial: raise the counter to at least `floor` (what the data
    already uses), then increment. Two concurrent callers never get the same
    value, and a deleted record can't make a number repeat."""
    counters.update_one({"_id": key}, {"$max": {"seq": int(floor)}}, upsert=True)
    doc = counters.find_one_and_update({"_id": key}, {"$inc": {"seq": 1}},
                                       return_document=ReturnDocument.AFTER)
    return int(doc["seq"])


def next_invoice_number(invoices, counters, branch: Optional[str] = None,
                        on: Optional[datetime] = None) -> str:
    prefix = company_profile(branch)["prefix"]
    fy = fy_label(on)
    compact = fy.replace("-", "")
    used = [d.get("invoice_number") for d in invoices.find(
        {"invoice_number": {"$regex": f"^{prefix}/({fy}|{compact})/"}}, {"invoice_number": 1})]
    seq = next_number(counters, f"invoice:{prefix}:{fy}", invoice_series_max(used, prefix, fy))
    return f"{prefix}/{fy}/{seq:03d}"


def next_simple_number(collection, counters, field: str, prefix: str, width: int = 4,
                       on: Optional[datetime] = None) -> str:
    """PREFIX-YYYYMM-NNNN numbers (estimates, bills, POs, expenses, payments)."""
    period = f"{prefix}-{(on or datetime.utcnow()).strftime('%Y%m')}-"
    best = 0
    for d in collection.find({field: {"$regex": f"^{re.escape(period)}\\d+$"}}, {field: 1}):
        try:
            best = max(best, int(str(d.get(field))[len(period):]))
        except ValueError:
            pass
    seq = next_number(counters, f"{field}:{period}", best)
    return f"{period}{str(seq).zfill(width)}"


# ---------------------------------------------------------------------------
# customer / vendor totals: recomputed, never $inc'd
# ---------------------------------------------------------------------------
def refresh_party_totals(docs, payments, party_field: str, party_id, parties,
                         receivable: bool = True) -> Dict[str, float]:
    """Recompute a customer's (or vendor's) totals from its live documents.

    $inc counters drifted: deletes subtracted balance not total, payments
    without an invoice still decremented receivables, imports never added.
    """
    if not party_id:
        return {}
    pid = str(party_id)
    total, balance = 0.0, 0.0
    for d in docs.find({party_field: {"$in": [pid, _oid(pid)]}, "is_deleted": {"$ne": True},
                        "status": {"$nin": list(CLOSED_STATUSES)}}):
        if d.get("verification_status") == "pending_verification":
            continue
        total += inv_total(d)
        balance += inv_balance(d)
    paid = sum(_f(p.get("amount")) + _f(p.get("tds_amount"))
               for p in payments.find({party_field: {"$in": [pid, _oid(pid)]}}))
    key_open, key_paid = ("total_receivables", "total_paid") if receivable else ("total_payables", "total_paid")
    fields = {key_open: round(balance, 2), key_paid: round(paid, 2), "total_billed": round(total, 2),
              "totals_refreshed_at": datetime.utcnow()}
    oid = _oid(pid)
    if oid is not None:
        parties.update_one({"_id": oid}, {"$set": fields})
    return fields


def _oid(value):
    try:
        from bson import ObjectId
        return ObjectId(str(value))
    except Exception:
        return None


def document_view(doc: Dict[str, Any], stored_profile: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Derived fields the invoice page prints: words, GST split, TDS, company."""
    cur = currency_of(doc)
    profile = company_profile(doc.get("branch"), stored_profile)
    pos = (doc.get("place_of_supply") or "").strip()[:2]
    tax = inv_tax(doc)
    split = {k: _f(doc.get(k)) for k in ("cgst_total", "sgst_total", "igst_total")}
    if tax and not any(split.values()) and pos:
        if pos == profile.get("state_code"):
            split["cgst_total"] = round(tax / 2, 2)
            split["sgst_total"] = round(tax - split["cgst_total"], 2)
        else:
            split["igst_total"] = tax
    tds = _f(doc.get("tds_amount"))
    paid = _f(doc.get("amount_paid"))
    return {
        "currency_code": cur,
        "total_amount": inv_total(doc),
        "subtotal": inv_net(doc),
        "tax_total": tax,
        **split,
        "balance_due": inv_balance(doc),
        "cash_received": round(max(0.0, paid - tds), 2),
        "tds_amount": tds,
        "gst_pending": gst_pending(doc),
        "amount_in_words": amount_in_words(inv_total(doc), cur),
        "place_of_supply_name": STATE_NAMES.get(pos, ""),
        "company": profile,
    }
