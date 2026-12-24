"""finance_ledger: the shared money rules (owner, 2026-12-24)."""
from datetime import datetime

import finance_ledger as ledger
from routers.finance import dashboard_figures


# ---- the owner's sample invoice CR/2627/008 --------------------------------
HANSA = {"invoice_number": "CR/2627/008", "total": 70800, "subtotal": 60000, "tax_total": 10800,
         "amount_paid": 0, "balance_due": 70800, "status": "sent", "currency_code": "INR",
         "place_of_supply": "27", "branch": "Cogentix Research"}


def test_cash_plus_tds_settles_the_base_and_leaves_the_gst():
    res = ledger.apply_payment(HANSA, cash=54000, tds=6000)
    assert res["set"]["amount_paid"] == 60000
    assert res["set"]["balance_due"] == 10800
    assert res["set"]["tds_amount"] == 6000
    assert res["set"]["status"] == "partial"
    assert res["unapplied"] == 0


def test_gst_pending_when_only_the_gst_is_open():
    inv = {**HANSA, "amount_paid": 60000, "balance_due": 10800, "tds_amount": 6000}
    assert ledger.gst_pending(inv)
    assert not ledger.gst_pending({**inv, "balance_due": 16800})


def test_overpayment_becomes_unapplied_credit_not_a_negative_balance():
    res = ledger.apply_payment({"total": 1000, "amount_paid": 900}, cash=500)
    assert res["set"]["balance_due"] == 0
    assert res["set"]["status"] == "paid"
    assert res["applied_cash"] == 100 and res["unapplied"] == 400


def test_amount_in_words_matches_the_printed_invoice():
    assert ledger.amount_in_words(70800, "INR") == "Indian Rupee Seventy Thousand Eight Hundred Only"
    assert ledger.amount_in_words(12345678.5, "INR") == \
        "Indian Rupee One Crore Twenty Three Lakh Forty Five Thousand Six Hundred Seventy Eight and Fifty Paise Only"


def test_document_view_prints_the_zoho_lines():
    v = ledger.document_view({**HANSA, "amount_paid": 60000, "balance_due": 10800, "tds_amount": 6000},
                             {"_id": "Cogentix Research", "gstin": "29TESTX0000X1ZX", "pan": ""})
    assert v["cash_received"] == 54000 and v["tds_amount"] == 6000
    assert v["igst_total"] == 10800 and v["cgst_total"] == 0
    assert v["place_of_supply_name"] == "Maharashtra"
    assert v["company"]["gstin"] == "29TESTX0000X1ZX"      # stored profile wins
    assert v["company"]["prefix"] == "CR"                  # empty stored values don't erase defaults


# ---- GST split -------------------------------------------------------------
LINE = [{"name": "Hansa cheetah", "quantity": 400, "rate": 150, "tax_percent": 18}]


def test_other_state_is_igst():
    c = ledger.compute_lines(LINE, "27", "29")
    assert (c["subtotal"], c["igst_total"], c["cgst_total"], c["total_amount"]) == (60000, 10800, 0, 70800)


def test_same_state_is_cgst_plus_sgst():
    c = ledger.compute_lines(LINE, "29", "29")
    assert (c["cgst_total"], c["sgst_total"], c["igst_total"]) == (5400, 5400, 0)


def test_export_without_a_rate_is_zero_rated():
    c = ledger.compute_lines([{"quantity": 1, "rate": 100}], "96", "29", export=True)
    assert c["tax_total"] == 0 and c["total_amount"] == 100


# ---- numbering -------------------------------------------------------------
def test_financial_year_runs_april_to_march():
    assert ledger.fy_label(datetime(2026, 12, 24)) == "26-27"
    assert ledger.fy_label(datetime(2027, 3, 31)) == "26-27"
    assert ledger.fy_label(datetime(2027, 4, 1)) == "27-28"


def test_series_continues_across_both_spellings():
    used = ["CR/2627/008", "CR/26-27/032", "CR/25-26/099", "SF/26-27/050"]
    assert ledger.invoice_series_max(used, "CR", "26-27") == 32


class _Counters:
    def __init__(self):
        self.seq = {}

    def update_one(self, q, u, upsert=False):
        k = q["_id"]
        self.seq[k] = max(self.seq.get(k, 0), u["$max"]["seq"])

    def find_one_and_update(self, q, u, return_document=None):
        self.seq[q["_id"]] += u["$inc"]["seq"]
        return {"seq": self.seq[q["_id"]]}


def test_counter_never_repeats_and_starts_above_existing():
    c = _Counters()
    assert ledger.next_number(c, "k", 32) == 33
    assert ledger.next_number(c, "k", 32) == 34   # a delete can't make 33 come back
    assert ledger.next_number(c, "k", 40) == 41   # Zoho moved ahead: jump past it


# ---- dashboard ---------------------------------------------------------------
def test_dashboard_counts_issued_invoices_before_gst_and_skips_noise():
    now = datetime(2026, 12, 24)
    invoices = [
        {**HANSA, "status": "overdue", "amount_paid": 60000, "balance_due": 10800, "tds_amount": 6000,
         "due_date": datetime(2026, 8, 14)},
        {"total": 1000, "status": "partial", "amount_paid": 500, "balance_due": 500, "currency_code": "INR",
         "due_date": datetime(2027, 1, 30)},
        {"total": 999, "status": "draft", "balance_due": 999, "currency_code": "INR"},
        {"total": 5000, "status": "paid", "balance_due": 0, "currency_code": "INR", "is_deleted": True},
        {"total": 7000, "status": "paid", "balance_due": 0, "currency_code": "INR", "intercompany": True},
        {"total": 300, "status": "sent", "balance_due": 300, "currency_code": "USD"},
    ]
    bills = [{"total": 1180, "tax_total": 180, "status": "pending", "balance_due": 1180, "currency_code": "INR"},
             {"total": 500, "status": "pending", "balance_due": 0, "currency_code": "INR",
              "verification_status": "pending_verification"}]
    k = dashboard_figures(invoices, bills, [], [], [], now, "INR")
    assert k["revenue"]["total_sales"] == 61000          # 60,000 + 1,000, no GST, no draft/deleted/inter-co/USD
    assert k["revenue"]["total_invoices"] == 2
    assert k["expenses"]["bills"] == 1000                # GST on the bill is input credit
    assert k["receivables"]["outstanding"] == 11300
    assert k["receivables"]["overdue_count"] == 1        # due_date is a datetime, compared as one
    assert k["receivables"]["gst_pending_amount"] == 10800
    assert k["tds"]["receivable"] == 6000
    assert k["payables"]["outstanding"] == 1180
