"use client"

import { useState, useEffect } from "react"
import { useParams, useNavigate, useSearchParams } from "react-router-dom"
import { buildApiUrl } from "../../config"
import { authFetch } from "../../utils/api"
import { formatCurrency } from "../../utils/currency"
import { ArrowLeft, FileText, Loader2 } from "lucide-react"
import { formatDate } from "../../utils/format"

const statusColors = {
  draft:   { background: "#f5f3ef", color: "#4a4a4a" },
  sent:    { background: "#fdf4e7", color: "#d17f08" },
  paid:    { background: "#dcfce7", color: "#15803d" },
  overdue: { background: "#fee2e2", color: "#b91c1c" },
  partial: { background: "#fef9c3", color: "#854d0e" },
}

function badge(status) {
  const s = (status || "draft").toLowerCase()
  const c = statusColors[s] || statusColors.draft
  return (
    <span style={{ ...c, padding: "0.25rem 0.75rem", borderRadius: "1rem", fontSize: "0.875rem", fontWeight: 600 }}>
      {s.charAt(0).toUpperCase() + s.slice(1)}
    </span>
  )
}

function fmt(dateStr) {
  if (!dateStr) return "—"
  try { return formatDate(dateStr) }
  catch { return dateStr }
}

export default function InvoiceDetailPage() {
  const { id } = useParams()
  const navigate = useNavigate()
  const [invoice, setInvoice] = useState(null)
  const [loading, setLoading] = useState(true)
  // ?print=1 (the Download button): print once the invoice is on screen, so
  // the browser's "Save as PDF" gives a copy
  const [searchParams] = useSearchParams()
  const printMode = searchParams.get("print") === "1"
  useEffect(() => {
    if (printMode && !loading && invoice) {
      const t = setTimeout(() => window.print(), 400)
      return () => clearTimeout(t)
    }
    return undefined
  }, [printMode, loading, invoice])
  const [error, setError] = useState("")

  useEffect(() => {
    const sessionId = localStorage.getItem("session_id")
    authFetch(buildApiUrl(`/finance/invoices/${id}`), { headers: { Authorization: sessionId || "" } })
      .then(r => r.ok ? r.json() : Promise.reject(r.status))
      .then(setInvoice)
      .catch(e => setError(e === 404 ? "Invoice not found." : "Failed to load invoice."))
      .finally(() => setLoading(false))
  }, [id])

  if (loading) return (
    <div style={{ display: "flex", justifyContent: "center", alignItems: "center", height: "50vh" }}>
      <Loader2 style={{ width: 32, height: 32, animation: "spin 1s linear infinite", color: "#a15f06" }} />
    </div>
  )

  if (error) return (
    <div style={{ padding: "2rem", color: "#b91c1c" }}>
      <button onClick={() => navigate(-1)} style={styles.backBtn}><ArrowLeft size={16} /> Back</button>
      <p style={{ marginTop: "1rem" }}>{error}</p>
    </div>
  )

  const v = invoice.view || {}
  const cur = v.currency_code || invoice.currency_code || invoice.currency || "INR"
  const items = invoice.items || []
  const co = v.company || {}
  const bank = co.bank || {}
  const cust = invoice.customer || {}
  const intra = (v.cgst_total || 0) > 0
  const custAddr = [cust.billing_address_line1, cust.billing_address_line2, cust.billing_address_city,
    cust.billing_address_state, cust.billing_address_pincode].filter(Boolean).join(", ")
  const money = (n) => formatCurrency(n || 0, cur)

  return (
    <div style={styles.page}>
      <style>{`@media print { .no-print { display: none !important } body { background: #fff } }`}</style>
      <div style={styles.topBar} className="no-print">
        <button onClick={() => navigate("/admin/finance/invoices")} style={styles.backBtn}>
          <ArrowLeft size={16} style={{ marginRight: 6 }} />Back to Invoices
        </button>
        <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
          {badge(invoice.status)}
          {v.gst_pending && <span style={{ ...statusColors.partial, ...styles.pill }}>GST pending</span>}
          <button onClick={() => window.print()} style={styles.backBtn}>
            <FileText size={16} style={{ marginRight: 6 }} />Print / Save PDF
          </button>
        </div>
      </div>

      <div style={styles.card}>
        {/* Company header */}
        <div style={styles.headRow}>
          <div style={{ fontSize: "0.85rem", color: "#333", lineHeight: 1.5 }}>
            <div style={{ fontWeight: 700, fontSize: "1rem", color: "#111" }}>{co.legal_name || invoice.branch || ""}</div>
            {co.address && <div>{co.address}</div>}
            {co.cin && <div>CIN No: {co.cin}</div>}
            {co.pan && <div>PAN No: {co.pan}</div>}
            {co.tan && <div>TAN No: {co.tan}</div>}
            {co.gstin && <div>GST No: {co.gstin}</div>}
            {co.email && <div>Email: {co.email}</div>}
          </div>
          <h2 className="cx-page-title" style={{ margin: 0, fontSize: "1.8rem", fontWeight: 400, color: "#111" }}>
            {invoice.status === "draft" ? "DRAFT INVOICE" : "TAX INVOICE"}
          </h2>
        </div>

        {/* Invoice meta + place of supply */}
        <div style={styles.twoCol}>
          <div style={styles.kv}>
            <span>Invoice Number</span><b>{invoice.invoice_number || "—"}</b>
            <span>Invoice Date</span><b>{fmt(invoice.invoice_date)}</b>
            <span>Terms</span><b>{invoice.payment_terms ? `Net ${invoice.payment_terms}` : "—"}</b>
            <span>Due Date</span><b>{fmt(invoice.due_date)}</b>
          </div>
          <div style={styles.kv}>
            <span>Place Of Supply</span>
            <b>{v.place_of_supply_name ? `${v.place_of_supply_name} (${invoice.place_of_supply})` : (invoice.place_of_supply || "—")}</b>
            {invoice.po_reference && (<><span>PO Reference</span><b>{invoice.po_reference}</b></>)}
          </div>
        </div>

        {/* Bill to + bank */}
        <div style={styles.twoCol}>
          <div>
            <div style={styles.sectionTitle}>Bill To</div>
            <div style={{ fontWeight: 700 }}>{cust.company_name || invoice.customer_name || cust.name || "—"}</div>
            {custAddr && <div style={styles.small}>{custAddr}</div>}
            {(cust.gstin || invoice.gstin) && <div style={styles.small}>GSTIN {cust.gstin || invoice.gstin}</div>}
          </div>
          <div>
            <div style={styles.sectionTitle}>Banking Details</div>
            {bank.bank ? (
              <div style={styles.small}>
                Bank: {bank.bank}<br />Account Number: {bank.account_number}<br />
                NEFT/IFSC Code: {bank.ifsc}<br />SWIFT Code: {bank.swift}
              </div>
            ) : <div style={styles.small}>Not on file for this company.</div>}
          </div>
        </div>

        {/* Line items */}
        <div style={{ overflowX: "auto", marginTop: "1rem" }}>
          <table style={styles.table}>
            <thead>
              <tr style={styles.thead}>
                <th style={styles.th}>#</th>
                <th style={styles.th}>Item &amp; Description</th>
                <th style={styles.th}>HSN/SAC</th>
                <th style={{ ...styles.th, textAlign: "right" }}>Qty</th>
                <th style={{ ...styles.th, textAlign: "right" }}>Rate</th>
                <th style={{ ...styles.th, textAlign: "right" }}>{intra ? "CGST + SGST" : "IGST"} %</th>
                <th style={{ ...styles.th, textAlign: "right" }}>Tax</th>
                <th style={{ ...styles.th, textAlign: "right" }}>Amount</th>
              </tr>
            </thead>
            <tbody>
              {items.length === 0 && (
                <tr><td colSpan={8} style={{ ...styles.td, color: "#6f6f6f" }}>No line items on file (imported total only).</td></tr>
              )}
              {items.map((item, i) => (
                <tr key={i} style={{ borderBottom: "1px solid #f5f3ef" }}>
                  <td style={styles.td}>{i + 1}</td>
                  <td style={styles.td}>
                    <div>{item.name || "—"}</div>
                    {item.description && <div style={{ ...styles.small, whiteSpace: "pre-wrap" }}>{item.description}</div>}
                  </td>
                  <td style={styles.td}>{item.hsn_sac || item.hsn_sac_code || "—"}</td>
                  <td style={{ ...styles.td, textAlign: "right" }}>{item.quantity ?? 1}</td>
                  <td style={{ ...styles.td, textAlign: "right" }}>{money(item.rate)}</td>
                  <td style={{ ...styles.td, textAlign: "right" }}>{item.tax_percent ?? item.tax_rate ?? 0}%</td>
                  <td style={{ ...styles.td, textAlign: "right" }}>{money(item.tax_amount)}</td>
                  <td style={{ ...styles.td, textAlign: "right", fontWeight: 600 }}>{money(item.amount)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {/* Words + totals */}
        <div style={{ ...styles.twoCol, alignItems: "flex-start" }}>
          <div>
            <div style={styles.small}>Total In Words</div>
            <div style={{ fontWeight: 600, fontStyle: "italic" }}>{v.amount_in_words || "—"}</div>
          </div>
          <div style={styles.totalsBox}>
            <div style={styles.totalRow}><span>Sub Total</span><span>{money(v.subtotal ?? invoice.subtotal)}</span></div>
            {intra ? (<>
              <div style={styles.totalRow}><span>CGST</span><span>{money(v.cgst_total)}</span></div>
              <div style={styles.totalRow}><span>SGST</span><span>{money(v.sgst_total)}</span></div>
            </>) : (v.igst_total > 0 || v.tax_total > 0) && (
              <div style={styles.totalRow}><span>IGST</span><span>{money(v.igst_total || v.tax_total)}</span></div>
            )}
            {invoice.discount_value > 0 && (
              <div style={styles.totalRow}><span>Discount</span><span>(-) {money(invoice.discount_value)}</span></div>
            )}
            <div style={{ ...styles.totalRow, fontWeight: 700, borderTop: "2px solid #e8e4dc", paddingTop: "0.5rem" }}>
              <span>Total</span><span>{money(v.total_amount ?? invoice.total_amount ?? invoice.total)}</span>
            </div>
            {v.cash_received > 0 && (
              <div style={styles.totalRow}><span>Payment Made</span><span style={{ color: "#b91c1c" }}>(-) {money(v.cash_received)}</span></div>
            )}
            {v.tds_amount > 0 && (
              <div style={styles.totalRow}><span>Amount Withheld (TDS)</span><span style={{ color: "#b91c1c" }}>(-) {money(v.tds_amount)}</span></div>
            )}
            <div style={{ ...styles.totalRow, fontWeight: 700, fontSize: "1.05rem", borderTop: "1px solid #e8e4dc", paddingTop: "0.4rem" }}>
              <span>Balance Due</span><span>{money(v.balance_due ?? invoice.balance_due)}</span>
            </div>
          </div>
        </div>

        <div style={{ textAlign: "right", marginTop: "3rem", fontSize: "0.85rem" }}>
          <div style={{ fontWeight: 700 }}>For {(co.legal_name || "").toUpperCase()}</div>
          <div style={{ marginTop: "2.5rem", borderTop: "1px solid #999", display: "inline-block", paddingTop: 4, minWidth: 180 }}>
            Authorized Signature
          </div>
        </div>

        {invoice.notes && (
          <div style={{ marginTop: "1.5rem" }} className="no-print">
            <h3 style={styles.sectionTitle}>Notes</h3>
            <p style={{ color: "#4a4a4a", lineHeight: 1.6, whiteSpace: "pre-wrap" }}>{invoice.notes}</p>
          </div>
        )}
      </div>
    </div>
  )
}

const styles = {
  page: { padding: "1.5rem", maxWidth: 900, margin: "0 auto" },
  topBar: { marginBottom: "1rem", display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.5rem" },
  pill: { padding: "0.25rem 0.75rem", borderRadius: "1rem", fontSize: "0.875rem", fontWeight: 600 },
  headRow: { display: "flex", justifyContent: "space-between", alignItems: "flex-end", gap: "1rem", flexWrap: "wrap", borderBottom: "1px solid #e8e4dc", paddingBottom: "1rem" },
  twoCol: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: "1.5rem", padding: "1rem 0", borderBottom: "1px solid #e8e4dc" },
  kv: { display: "grid", gridTemplateColumns: "auto 1fr", columnGap: "1rem", rowGap: 4, fontSize: "0.875rem" },
  small: { fontSize: "0.85rem", color: "#4a4a4a", lineHeight: 1.5 },
  backBtn: {
    display: "inline-flex", alignItems: "center", gap: 4,
    background: "none", border: "1px solid #d4cec3", borderRadius: 6,
    padding: "0.4rem 0.9rem", cursor: "pointer", fontSize: "0.875rem", color: "#4a4a4a",
  },
  card: { background: "#fff", borderRadius: 10, padding: "2rem", boxShadow: "0 1px 4px rgba(0,0,0,0.08)" },
  metaGrid: { display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(180px, 1fr))", gap: "1rem", background: "#faf9f7", borderRadius: 8, padding: "1rem" },
  metaBlock: { display: "flex", flexDirection: "column", gap: 2 },
  metaLabel: { fontSize: "0.875rem", color: "#6f6f6f", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em" },
  metaValue: { fontSize: "0.95rem", color: "#1a1a1a", fontWeight: 500 },
  sectionTitle: { fontSize: "0.9rem", fontWeight: 700, color: "#4a4a4a", textTransform: "uppercase", letterSpacing: "0.05em", marginBottom: "0.75rem" },
  table: { width: "100%", borderCollapse: "collapse", fontSize: "0.875rem" },
  thead: { background: "#faf9f7" },
  th: { padding: "0.6rem 0.75rem", textAlign: "left", fontWeight: 600, color: "#4a4a4a", borderBottom: "2px solid #e8e4dc", whiteSpace: "nowrap" },
  td: { padding: "0.6rem 0.75rem", color: "#1a1a1a" },
  totalsBox: { marginLeft: "auto", width: "100%", maxWidth: 340, display: "flex", flexDirection: "column", gap: "0.4rem" },
  totalRow: { display: "flex", justifyContent: "space-between", fontSize: "0.9rem", color: "#4a4a4a", padding: "0.15rem 0" },
}
