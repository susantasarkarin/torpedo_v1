"""Finance data fix, 2026-12-24 (owner: "fix all the problems").

Dry run by default; --apply writes. Every changed invoice gets a
finance_fix_history entry with the old values.

1. Customer and vendor totals are recomputed from their documents
   (the old $inc counters had drifted).
2. place_of_supply is filled from the client's GSTIN state code where
   missing (only when the GSTIN is valid; nothing is guessed).
3. CR/2627/008 (Hansa): the printed invoice shows sub total 60,000, IGST 18%
   10,800, payment made 54,000 and amount withheld (TDS) 6,000. Zoho's export
   only had amount_paid 60,000, so the TDS part and the line are recorded.

Usage (on the VM, from backend/):  python scripts/oneoff/finance_fix_20261224.py [--apply]
"""
import argparse
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from database import get_database  # noqa: E402
import finance_ledger as ledger  # noqa: E402

FROM_PDF = {
    "CR/2627/008": {
        "subtotal": 60000.0, "tax_total": 10800.0, "igst_total": 10800.0, "cgst_total": 0.0, "sgst_total": 0.0,
        "tds_amount": 6000.0, "tds_status": "pending_26as", "place_of_supply": "27", "payment_terms": 45,
        "items": [{"name": "Hansa cheetah",
                   "description": "Job name :- Prj House of choppers - W3\nJob number:- MU/QN/2627/0007",
                   "hsn_sac": "998371", "quantity": 400.0, "rate": 150.0, "amount": 60000.0,
                   "tax_percent": 18.0, "tax_amount": 10800.0, "igst": 10800.0, "cgst": 0.0, "sgst": 0.0}],
        "_expect": {"total": 70800.0, "amount_paid": 60000.0, "balance_due": 10800.0},
        "_source": "CR2627008.pdf shared by the owner 2026-12-24",
    },
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    fin = get_database("finance_db")
    now = datetime.utcnow()
    mode = "APPLY" if a.apply else "DRY RUN"

    # 3. invoices from the owner's PDFs
    for number, fields in FROM_PDF.items():
        inv = fin["invoices"].find_one({"invoice_number": number, "is_deleted": {"$ne": True}})
        if not inv:
            print(f"{number}: not found, skipped")
            continue
        exp = fields["_expect"]
        got = {"total": ledger.inv_total(inv), "amount_paid": float(inv.get("amount_paid") or 0),
               "balance_due": ledger.inv_balance(inv)}
        if any(abs(got[k] - exp[k]) > 0.5 for k in exp):
            print(f"{number}: amounts on file {got} differ from the PDF {exp}, skipped (check by hand)")
            continue
        upd = {k: v for k, v in fields.items() if not k.startswith("_")}
        if (inv.get("items") or []):
            upd.pop("items")  # never overwrite lines that are already there
        old = {k: inv.get(k) for k in upd}
        print(f"{number}: set {sorted(upd)}")
        if a.apply:
            fin["invoices"].update_one({"_id": inv["_id"]}, {
                "$set": {**upd, "updated_at": now},
                "$push": {"finance_fix_history": {"at": now, "source": fields["_source"], "old": old}}})

    # 2. place of supply from GSTIN
    filled = 0
    customers = {str(c["_id"]): c for c in fin["customers"].find({}, {"gstin": 1})}
    for inv in fin["invoices"].find({"place_of_supply": {"$in": [None, ""]}, "is_deleted": {"$ne": True}},
                                    {"customer_id": 1, "gstin": 1, "invoice_number": 1}):
        gstin = inv.get("gstin") or (customers.get(str(inv.get("customer_id"))) or {}).get("gstin")
        code = ledger.state_code_from_gstin(gstin)
        if not code or code not in ledger.STATE_NAMES:
            continue
        filled += 1
        if a.apply:
            fin["invoices"].update_one({"_id": inv["_id"]}, {
                "$set": {"place_of_supply": code, "updated_at": now},
                "$push": {"finance_fix_history": {"at": now, "source": "place_of_supply from GSTIN",
                                                  "old": {"place_of_supply": None}}}})
    print(f"place_of_supply filled from GSTIN: {filled}")

    # 1. party totals
    changed = 0
    for col, docs, pays, field, rec in (("customers", "invoices", "payments_received", "customer_id", True),
                                        ("vendors", "bills", "payments_made", "vendor_id", False)):
        key = "total_receivables" if rec else "total_payables"
        for party in fin[col].find({}, {key: 1}):
            if not a.apply:
                # compute without writing: use a throwaway collection wrapper
                class _NoWrite:
                    def update_one(self, *x, **k):
                        return None
                new = ledger.refresh_party_totals(fin[docs], fin[pays], field, party["_id"], _NoWrite(), rec)
            else:
                new = ledger.refresh_party_totals(fin[docs], fin[pays], field, party["_id"], fin[col], rec)
            if abs(float(party.get(key) or 0) - new.get(key, 0)) > 0.5:
                changed += 1
        print(f"{col}: {changed} {key} values corrected")
        changed = 0
    print(mode, "done")


if __name__ == "__main__":
    main()
