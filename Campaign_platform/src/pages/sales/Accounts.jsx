"use client"

import { useState, useEffect, useCallback } from "react"
import { Link } from "react-router-dom"
import { buildApiUrl } from "../../config"
import { formatDate } from "../../utils/format"
import { formatMoney as sharedFormatMoney } from "../../utils/currency"
import { authFetch } from "../../utils/api"
import "./Accounts.css"
import "../../styles/SalesPages.css"

const getAuthToken = () => localStorage.getItem("session_id") || sessionStorage.getItem("token")

const STATE_LABELS = {
  open: "Open",
  won: "Won",
  lost: "Lost",
  closed: "Closed",
}

const formatMoney = (value, currency = "INR") => sharedFormatMoney(value || 0, currency)



function Accounts() {
  const [accounts, setAccounts] = useState([])
  const [loading, setLoading] = useState(true)
  const [search, setSearch] = useState("")
  const [statusFilter, setStatusFilter] = useState("")
  const [error, setError] = useState("")

  const [selectedId, setSelectedId] = useState(null)
  const [overview, setOverview] = useState(null)
  const [overviewLoading, setOverviewLoading] = useState(false)
  const [tab, setTab] = useState("contacts")

  const loadAccounts = useCallback(async () => {
    setLoading(true)
    setError("")
    try {
      const token = getAuthToken()
      const params = new URLSearchParams({ limit: "1000" })
      if (search) params.append("search", search)
      if (statusFilter) params.append("status", statusFilter)

      const response = await authFetch(buildApiUrl(`/sales/accounts?${params.toString()}`), {
        headers: { Authorization: token },
      })
      if (!response.ok) throw new Error(`Failed to load accounts (${response.status})`)

      const data = await response.json()
      setAccounts(Array.isArray(data) ? data : [])
    } catch (e) {
      console.error("Error loading accounts:", e)
      setError(e.message)
    } finally {
      setLoading(false)
    }
  }, [search, statusFilter])

  useEffect(() => {
    const debounce = setTimeout(loadAccounts, 300)
    return () => clearTimeout(debounce)
  }, [loadAccounts])

  const loadOverview = async (accountId) => {
    setOverviewLoading(true)
    setOverview(null)
    try {
      const token = getAuthToken()
      const response = await authFetch(
        buildApiUrl(`/sales/accounts/${accountId}/overview`),
        { headers: { Authorization: token } }
      )
      if (!response.ok) throw new Error(`Failed to load account (${response.status})`)
      const data = await response.json()
      setOverview(data)
      // Opened by a CRM id from a link: actions on this page need its own id.
      if (data.account?._id && data.account._id !== accountId) setSelectedId(data.account._id)
    } catch (e) {
      console.error("Error loading account overview:", e)
      setOverview({ error: e.message })
    } finally {
      setOverviewLoading(false)
    }
  }

  // ?account=<id> opens that account straight away (the RFQ page links here
  // with the CRM account id; the overview endpoint resolves either id).
  useEffect(() => {
    const linked = new URLSearchParams(window.location.search).get("account")
    if (linked) {
      setSelectedId(linked)
      setTab("contacts")
      loadOverview(linked)
    }
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const selectAccount = (account) => {
    setSelectedId(account._id)
    setTab("contacts")
    loadOverview(account._id)
  }

  // Parent company + offices (owner 2026-12-05): an office whose parent is
  // also listed is shown under the parent, collapsed until opened. When
  // searching, every match is shown flat so nothing is hidden.
  const [openParents, setOpenParents] = useState({})
  const listed = new Set(accounts.map((a) => a._id))
  const officesOf = {}
  accounts.forEach((a) => {
    if (a.parent_sales_account_id && listed.has(a.parent_sales_account_id) && !search) {
      ;(officesOf[a.parent_sales_account_id] = officesOf[a.parent_sales_account_id] || []).push(a)
    }
  })
  const rowsToShow = []
  accounts.forEach((a) => {
    if (a.parent_sales_account_id && listed.has(a.parent_sales_account_id) && !search) return
    rowsToShow.push({ account: a, office: false })
    if (openParents[a._id]) (officesOf[a._id] || []).forEach((o) => rowsToShow.push({ account: o, office: true }))
  })

  // ---- list ------------------------------------------------------------
  if (!selectedId) {
    return (
      <div className="sales-page accounts-page">
        <div className="sales-page-header">
          <div>
            <h1 className="cx-page-title">Accounts</h1>
            <p className="sales-page-subtitle">
              Companies across sales, finance and operations
            </p>
          </div>
          <div className="accounts-filters">
            <input
              type="text"
              className="accounts-search"
              placeholder="Search name, company or email…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
              <option value="">All statuses</option>
              <option value="customer">Customer</option>
              <option value="prospect">Prospect</option>
            </select>
          </div>
        </div>

        {error && <div className="accounts-error">{error}</div>}

        {loading ? (
          <div className="accounts-empty">Loading accounts…</div>
        ) : accounts.length === 0 ? (
          <div className="accounts-empty">
            <p>No accounts yet.</p>
            <p className="accounts-empty-hint">
              Accounts are created automatically from mailbox traffic by the mail-pool
              AI pipeline, then adopted into Sales by the nightly CRM reconcile.
            </p>
          </div>
        ) : (
          <div className="accounts-table-wrap">
            <table className="accounts-table">
              <thead>
                <tr>
                  <th>Account</th>
                  <th>Industry</th>
                  <th>Country</th>
                  <th>Status</th>
                  <th>Links</th>
                  <th>Source</th>
                </tr>
              </thead>
              <tbody>
                {rowsToShow.map(({ account, office }) => (
                  <tr
                    key={account._id}
                    className={`accounts-row${office ? " accounts-row-office" : ""}`}
                    onClick={() => selectAccount(account)}
                  >
                    <td style={office ? { paddingLeft: 28 } : undefined}>
                      <span className="accounts-name">
                        {office ? "↳ " : ""}
                        {account.account_name || account.company_name || "Unnamed"}
                      </span>
                      {(officesOf[account._id] || []).length > 0 && (
                        <button
                          type="button"
                          className="accounts-chip"
                          style={{ marginLeft: 8, cursor: "pointer" }}
                          onClick={(e) => {
                            e.stopPropagation()
                            setOpenParents((p) => ({ ...p, [account._id]: !p[account._id] }))
                          }}
                        >
                          {openParents[account._id] ? "Hide" : "Show"} {officesOf[account._id].length} offices
                        </button>
                      )}
                      {account.parent_account_name && (office || search || !listed.has(account.parent_sales_account_id)) && (
                        <span className="accounts-website">Office of {account.parent_account_name}</span>
                      )}
                      {account.website && (
                        <span className="accounts-website">{account.website}</span>
                      )}
                    </td>
                    <td>{account.industry || "—"}</td>
                    <td>{account.country || "—"}</td>
                    <td>
                      <span className={`accounts-badge status-${account.status || "active"}`}>
                        {account.status || "active"}
                      </span>
                    </td>
                    <td>
                      <div className="accounts-links">
                        {account.linked_finance_customer_id && (
                          <span className="accounts-chip chip-finance">Finance</span>
                        )}
                        {account.linked_operations_client_id && (
                          <span className="accounts-chip chip-ops">Ops</span>
                        )}
                        {account.crm_account_id && (
                          <span className="accounts-chip chip-spine">CRM</span>
                        )}
                      </div>
                    </td>
                    <td className="accounts-source">{account.source || "manual"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    )
  }

  // ---- detail ----------------------------------------------------------
  const account = overview?.account || {}
  const rfqs = overview?.rfqs || {}
  const finance = overview?.finance || {}
  const operations = overview?.operations || {}
  const contacts = overview?.contacts || []

  return (
    <div className="sales-page accounts-page">
      <button className="accounts-back" onClick={() => { setSelectedId(null); setOverview(null) }}>
        ← All accounts
      </button>

      {overviewLoading ? (
        <div className="accounts-empty">Loading account…</div>
      ) : overview?.error ? (
        <div className="accounts-error">{overview.error}</div>
      ) : (
        <>
          <div className="sales-page-header">
            <div>
              <h1>{account.account_name || account.company_name || "Account"}</h1>
              <p className="sales-page-subtitle">
                {[account.industry, account.country, account.website]
                  .filter(Boolean)
                  .join(" · ") || "No company details recorded"}
              </p>
              {account.parent_account_name && (
                <p className="sales-page-subtitle">
                  Office of{" "}
                  {account.parent_sales_account_id ? (
                    <a href="#" onClick={(e) => { e.preventDefault(); setSelectedId(account.parent_sales_account_id); loadOverview(account.parent_sales_account_id) }}>
                      {account.parent_account_name}
                    </a>
                  ) : account.parent_account_name}
                </p>
              )}
              {(overview?.offices || []).length > 0 && (
                <p className="sales-page-subtitle">
                  {overview.offices.length} offices (figures below include them):{" "}
                  {overview.offices.slice(0, 12).map((o, i) => (
                    <span key={o.crm_account_id}>
                      {i > 0 && ", "}
                      {o.sales_account_id ? (
                        <a href="#" onClick={(e) => { e.preventDefault(); setSelectedId(o.sales_account_id); loadOverview(o.sales_account_id) }}>{o.name}</a>
                      ) : o.name}
                    </span>
                  ))}
                  {overview.offices.length > 12 && ` and ${overview.offices.length - 12} more`}
                </p>
              )}
            </div>
          </div>

          <div className="accounts-summary">
            <div className="accounts-stat">
              <span className="accounts-stat-label">Contacts</span>
              <span className="accounts-stat-value">{contacts.length}</span>
            </div>
            <div className="accounts-stat">
              <span className="accounts-stat-label">RFQs</span>
              <span className="accounts-stat-value">{rfqs.total || 0}</span>
            </div>
            <div className="accounts-stat">
              <span className="accounts-stat-label">Open pipeline</span>
              <span className="accounts-stat-value">
                {formatMoney(rfqs.stats?.open_value)}
              </span>
            </div>
            <div className="accounts-stat">
              <span className="accounts-stat-label">Lifetime billed</span>
              <span className="accounts-stat-value">
                {formatMoney(finance.totals?.lifetime_billed)}
              </span>
            </div>
            <div className="accounts-stat">
              <span className="accounts-stat-label">Outstanding</span>
              <span className="accounts-stat-value accounts-stat-warn">
                {formatMoney(finance.totals?.outstanding)}
              </span>
            </div>
            <div className="accounts-stat">
              <span className="accounts-stat-label">Projects</span>
              <span className="accounts-stat-value">
                {operations.totals?.project_count || 0}
              </span>
            </div>
          </div>

          <div className="accounts-tabs">
            {["contacts", "rfqs", "finance", "operations"].map((key) => (
              <button
                key={key}
                className={`accounts-tab ${tab === key ? "active" : ""}`}
                onClick={() => setTab(key)}
              >
                {key === "rfqs" ? "RFQs" : key.charAt(0).toUpperCase() + key.slice(1)}
              </button>
            ))}
          </div>

          <div className="accounts-panel">
            {tab === "contacts" && (
              contacts.length === 0 ? (
                <p className="accounts-empty-hint">No contacts found for this account.</p>
              ) : (
                <table className="accounts-table">
                  <thead>
                    <tr>
                      <th>Name</th><th>Email</th><th>Designation</th>
                      <th>Country</th><th>Last seen</th><th>Source</th>
                    </tr>
                  </thead>
                  <tbody>
                    {contacts.map((c) => (
                      <tr key={c._id}>
                        <td>{c.name || "—"}</td>
                        <td>{c.email || "—"}</td>
                        <td>{c.designation || "—"}</td>
                        <td>{c.country || "—"}</td>
                        <td>{formatDate(c.last_seen_date)}</td>
                        <td className="accounts-source">{c.source}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )
            )}

            {tab === "rfqs" && (
              rfqs.reason || rfqs.error ? (
                <p className="accounts-empty-hint">{rfqs.reason || rfqs.error}</p>
              ) : (rfqs.items || []).length === 0 ? (
                <p className="accounts-empty-hint">No RFQs recorded for this account.</p>
              ) : (
                <table className="accounts-table">
                  <thead>
                    <tr>
                      <th>RFQ</th><th>Title</th><th>State</th>
                      <th>Stage</th><th>Value</th><th>Received</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(rfqs.items || []).map((r) => (
                      <tr key={r._id}>
                        <td>
                          <Link to={`/admin/sales/rfq?rfq=${r.rfq_id}`}>{r.rfq_id}</Link>
                        </td>
                        <td>{r.title || "—"}</td>
                        <td>
                          <span className={`accounts-badge state-${r.state}`}>
                            {STATE_LABELS[r.state] || r.state}
                          </span>
                        </td>
                        <td>{r.stage || "—"}</td>
                        <td>{formatMoney(r.final_value, r.final_currency)}</td>
                        <td>{formatDate(r.received_date)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )
            )}

            {tab === "finance" && (
              !finance.linked ? (
                <p className="accounts-empty-hint">{finance.reason || finance.error}</p>
              ) : (
                <>
                  <h3 className="accounts-subhead">
                    Invoices ({finance.totals?.invoice_count || 0})
                  </h3>
                  <table className="accounts-table">
                    <thead>
                      <tr>
                        <th>Invoice</th><th>Status</th><th>Total</th>
                        <th>Balance due</th><th>Date</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(finance.invoices || []).map((inv) => (
                        <tr key={inv._id}>
                          <td>{inv.invoice_number || inv._id}</td>
                          <td>
                            <span className={`accounts-badge status-${inv.status}`}>
                              {inv.status || "—"}
                            </span>
                          </td>
                          <td>{formatMoney(inv.total_amount ?? inv.total, inv.currency_code)}</td>
                          <td>{formatMoney(inv.balance_due, inv.currency_code)}</td>
                          <td>{formatDate(inv.created_at || inv.invoice_date)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>

                  <h3 className="accounts-subhead">
                    Estimates ({finance.totals?.estimate_count || 0})
                  </h3>
                  <table className="accounts-table">
                    <thead>
                      <tr><th>Estimate</th><th>Status</th><th>Total</th><th>Date</th></tr>
                    </thead>
                    <tbody>
                      {(finance.estimates || []).map((est) => (
                        <tr key={est._id}>
                          <td>{est.estimate_number || est._id}</td>
                          <td>
                            <span className={`accounts-badge status-${est.status}`}>
                              {est.status || "—"}
                            </span>
                          </td>
                          <td>{formatMoney(est.total_amount ?? est.total, est.currency_code)}</td>
                          <td>{formatDate(est.created_at)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </>
              )
            )}

            {tab === "operations" && (
              !operations.linked ? (
                <p className="accounts-empty-hint">{operations.reason || operations.error}</p>
              ) : (
                <table className="accounts-table">
                  <thead>
                    <tr><th>Project</th><th>Status</th><th>Client</th><th>Created</th></tr>
                  </thead>
                  <tbody>
                    {(operations.projects || []).map((p) => (
                      <tr key={p._id}>
                        <td>{p.name || p.project_name || p._id}</td>
                        <td>
                          <span className={`accounts-badge status-${p.status}`}>
                            {p.status || "—"}
                          </span>
                        </td>
                        <td>{p.client || "—"}</td>
                        <td>{formatDate(p.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )
            )}
          </div>
        </>
      )}
    </div>
  )
}

export default Accounts
