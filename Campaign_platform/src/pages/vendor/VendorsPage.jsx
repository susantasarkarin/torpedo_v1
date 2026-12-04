"use client"

/**
 * Vendor > All Vendors. One list of everyone we buy from (GET /api/vendors/unified):
 *   panel    routing suppliers (Operations > Vendors: VID + redirect links)
 *   billing  finance vendors we hold bills for (Finance > Vendors)
 *   company  any other vendor company: marked vendor, or with people in
 *            Vendor > Leads. Its row opens those people; "Not a vendor"
 *            moves them back to Sales > Leads.
 */
import { useState, useEffect } from "react"
import { useNavigate } from "react-router-dom"
import "./VendorPages.css"
import { buildApiUrl } from "../../config"
import { confirmAction, notify } from "../../utils/notify"
import { authFetch } from "../../utils/api"

const TYPE_LABEL = { panel: "🎯 Panel", billing: "💰 Billing", company: "🏢 Company" }
const TYPE_STYLE = {
  panel: { backgroundColor: "#fdf4e7", color: "#d17f08" },
  billing: { backgroundColor: "#fef3c7", color: "#92400e" },
  company: { backgroundColor: "#f1f5f9", color: "#334155" },
}
const STATUS_STYLE = {
  active: { backgroundColor: "#dcfce7", color: "#166534" },
  inactive: { backgroundColor: "#fee2e2", color: "#991b1b" },
}
const emptyForm = { name: "", email: "", contact_person: "", phone: "", status: "active", address: "" }
const inputStyle = { padding: "10px", borderRadius: "8px", border: "1px solid #e8e4dc" }

const nameOf = (v) => v.display_name || v.vendor_name || v.name || ""

async function readError(res, fallback) {
  try { return (await res.json()).detail || fallback } catch (_) { return fallback }
}

function VendorsPage() {
  const navigate = useNavigate()
  const [vendors, setVendors] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [search, setSearch] = useState("")
  const [typeFilter, setTypeFilter] = useState("")
  const [currentPage, setCurrentPage] = useState(1)
  const [recordsPerPage, setRecordsPerPage] = useState(20)
  const [showForm, setShowForm] = useState(false)
  const [editingVendor, setEditingVendor] = useState(null)
  const [formData, setFormData] = useState(emptyForm)
  const [saving, setSaving] = useState(false)

  useEffect(() => { fetchVendors() }, [])

  const fetchVendors = async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await authFetch(buildApiUrl("/api/vendors/unified"))
      if (!res.ok) throw new Error(await readError(res, `HTTP ${res.status}`))
      setVendors(await res.json())
    } catch (err) {
      setError(`Could not load vendors: ${err.message}`)
      setVendors([])
    } finally {
      setLoading(false)
    }
  }

  const searchLower = search.toLowerCase()
  const filteredVendors = vendors.filter(v =>
    (!typeFilter || v.vendor_type === typeFilter) && (
      nameOf(v).toLowerCase().includes(searchLower) ||
      (v.domains || [v.domain]).join(" ").toLowerCase().includes(searchLower) ||
      (v.email || "").toLowerCase().includes(searchLower) ||
      (v.contact_person || "").toLowerCase().includes(searchLower)))

  const totalPages = Math.max(1, Math.ceil(filteredVendors.length / recordsPerPage))
  const page = Math.min(currentPage, totalPages)
  const paginatedVendors = filteredVendors.slice((page - 1) * recordsPerPage, page * recordsPerPage)

  const count = (t) => vendors.filter(v => v.vendor_type === t).length
  const stats = {
    total: vendors.length, panel: count("panel"), billing: count("billing"), company: count("company"),
    contacts: vendors.reduce((n, v) => n + (v.contacts || 0), 0),
  }

  const openCreate = () => {
    setEditingVendor(null)
    setFormData(emptyForm)
    setShowForm(true)
  }

  // Panel vendors carry routing links: they are edited on Operations > Vendors.
  // A vendor company has no record of its own: it opens its people.
  const openVendor = (vendor) => {
    if (vendor.vendor_type === "company") {
      navigate(`/admin/vendor/leads?search=${encodeURIComponent(vendor.domain || nameOf(vendor))}`)
    } else if (vendor.vendor_type === "panel") {
      navigate("/admin/operations/vendors")
    } else {
      const o = vendor.original_data || {}
      setEditingVendor(vendor)
      setFormData({
        name: o.name || nameOf(vendor), email: o.email || vendor.email || "",
        contact_person: o.contact_person || "", phone: o.phone || vendor.phone || "",
        status: o.status || vendor.status || "active",
        address: typeof o.billing_address === "string" ? o.billing_address : (o.address || ""),
      })
      setShowForm(true)
    }
  }

  const saveVendor = async () => {
    if (!formData.name.trim()) { notify("Vendor name is required"); return }
    setSaving(true)
    try {
      const body = JSON.stringify({ ...formData, name: formData.name.trim() })
      const res = editingVendor
        ? await authFetch(buildApiUrl(`/finance/vendors/${editingVendor.source_id}`), {
            method: "PUT", headers: { "Content-Type": "application/json" }, body })
        : await authFetch(buildApiUrl("/finance/vendors/"), {
            method: "POST", headers: { "Content-Type": "application/json" }, body })
      if (!res.ok) throw new Error(await readError(res, `HTTP ${res.status}`))
      setShowForm(false)
      await fetchVendors()
    } catch (err) {
      notify(`Could not save the vendor: ${err.message}`)
    } finally {
      setSaving(false)
    }
  }

  const deleteVendor = async (vendor) => {
    if (!(await confirmAction(`Delete the billing vendor "${nameOf(vendor)}"?`))) return
    try {
      const res = await authFetch(buildApiUrl(`/finance/vendors/${vendor.source_id}`), { method: "DELETE" })
      if (!res.ok) throw new Error(await readError(res, `HTTP ${res.status}`))
      setVendors(vs => vs.filter(v => v._id !== vendor._id))
    } catch (err) {
      notify(`Could not delete: ${err.message}`)
    }
  }

  const notVendor = async (vendor) => {
    const n = vendor.contacts || 0
    if (!(await confirmAction(`${nameOf(vendor)} is not a vendor? Its ${n} ${n === 1 ? "person moves" : "people move"} back to Sales > Leads.`))) return
    try {
      const res = await authFetch(buildApiUrl("/api/vendors/company/not-vendor"), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: nameOf(vendor), domains: vendor.domains || [] }),
      })
      if (!res.ok) throw new Error(await readError(res, `HTTP ${res.status}`))
      const r = await res.json()
      notify(`${nameOf(vendor)}: ${(r.returned || 0) + (r.created || 0)} moved back to Sales > Leads`)
      setVendors(vs => vs.filter(v => v._id !== vendor._id))
    } catch (err) {
      notify(`Could not change it: ${err.message}`)
    }
  }

  if (loading) {
    return (
      <div className="vendor-page">
        <div className="loading-spinner">Loading vendors…</div>
      </div>
    )
  }

  return (
    <div className="vendor-page">
      <div className="page-header">
        <div className="header-left">
          <h1 className="cx-page-title">Vendors</h1>
          <p className="subtitle">Everyone we buy from: panel and billing vendors, and vendor companies with their people</p>
        </div>
        <div className="header-actions">
          <button className="btn btn-primary" onClick={openCreate}>+ Add Billing Vendor</button>
        </div>
      </div>

      {error && <div className="error-alert">{error}</div>}

      <div className="stats-row">
        <div className="stat-card primary">
          <div className="stat-value">{stats.total}</div>
          <div className="stat-label">Total Vendors</div>
        </div>
        <div className="stat-card">
          <div className="stat-value">{stats.panel}</div>
          <div className="stat-label">🎯 Panel</div>
        </div>
        <div className="stat-card warning">
          <div className="stat-value">{stats.billing}</div>
          <div className="stat-label">💰 Billing</div>
        </div>
        <div className="stat-card">
          <div className="stat-value">{stats.company}</div>
          <div className="stat-label">🏢 Vendor companies</div>
        </div>
        <div className="stat-card success">
          <div className="stat-value">{stats.contacts}</div>
          <div className="stat-label">👥 People in Vendor Leads</div>
        </div>
      </div>

      <div className="filters-bar">
        <input
          className="search-input"
          type="text"
          placeholder="Search by name, domain, email, contact…"
          value={search}
          onChange={e => { setSearch(e.target.value); setCurrentPage(1) }}
        />
        <select value={typeFilter} onChange={e => { setTypeFilter(e.target.value); setCurrentPage(1) }}
                style={{ padding: "10px 16px", borderRadius: "8px", border: "1px solid #e8e4dc" }} aria-label="Type">
          <option value="">All types</option>
          <option value="panel">🎯 Panel</option>
          <option value="billing">💰 Billing</option>
          <option value="company">🏢 Company</option>
        </select>
        <select
          className="records-select"
          value={recordsPerPage}
          onChange={e => { setRecordsPerPage(parseInt(e.target.value)); setCurrentPage(1) }}
          style={{ padding: "10px 16px", borderRadius: "8px", border: "1px solid #e8e4dc" }}
        >
          <option value={20}>20 per page</option>
          <option value={50}>50 per page</option>
          <option value={100}>100 per page</option>
        </select>
      </div>

      <div className="table-container">
        <table className="data-table">
          <thead>
            <tr>
              <th>Name</th>
              <th>Email</th>
              <th>Contact Person</th>
              <th>Type</th>
              <th>Status</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {paginatedVendors.length === 0 ? (
              <tr>
                <td colSpan="6" style={{ textAlign: "center", padding: "48px" }}>No vendors found</td>
              </tr>
            ) : paginatedVendors.map(vendor => {
              const t = vendor.vendor_type
              return (
                <tr key={vendor._id}>
                  <td className="name-cell">
                    <span className="name-link" onClick={() => openVendor(vendor)}>{nameOf(vendor) || "-"}</span>
                    {vendor.domain && (
                      <div style={{ fontSize: "0.8rem", color: "#6f6f6f" }} title={(vendor.domains || []).join(", ")}>
                        {vendor.domain}{vendor.domains?.length > 1 ? ` +${vendor.domains.length - 1}` : ""}
                      </div>
                    )}
                  </td>
                  <td>{vendor.email || "-"}</td>
                  <td>{vendor.contact_person || "-"}</td>
                  <td>
                    <span className="stage-badge" style={TYPE_STYLE[t] || TYPE_STYLE.company}>
                      {TYPE_LABEL[t] || t}{t === "company" ? ` · ${vendor.contacts || 0}` : ""}
                    </span>
                  </td>
                  <td>
                    <span className="status-badge" style={STATUS_STYLE[vendor.status] || { backgroundColor: "#f5f3ef", color: "#4a4a4a" }}>
                      {vendor.status || "active"}
                    </span>
                  </td>
                  <td>
                    <div className="actions-cell">
                      <button className="action-btn" onClick={() => openVendor(vendor)}
                              title={t === "company" ? "Show its people in Vendor Leads" : t === "panel" ? "Open in Operations > Vendors" : "Edit"}>→</button>
                      {t === "billing" && <>
                        <button className="action-btn edit" onClick={() => openVendor(vendor)} title="Edit">✏️</button>
                        <button className="action-btn delete" onClick={() => deleteVendor(vendor)} title="Delete">🗑️</button>
                      </>}
                      {t === "company" && (
                        <button className="action-btn" onClick={() => notVendor(vendor)}
                                title="Not a vendor: move its people back to Sales > Leads">↩︎</button>
                      )}
                    </div>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>

      {totalPages > 1 && (
        <div className="pagination-bar">
          <button className="btn btn-outline" onClick={() => setCurrentPage(Math.max(1, page - 1))} disabled={page === 1}>
            Previous
          </button>
          <span className="page-info">Page {page} of {totalPages} · {filteredVendors.length} vendors</span>
          <button className="btn btn-outline" onClick={() => setCurrentPage(Math.min(totalPages, page + 1))} disabled={page === totalPages}>
            Next
          </button>
        </div>
      )}

      {showForm && (
        <div className="modal-overlay" onClick={() => setShowForm(false)}>
          <div className="modal-content" onClick={e => e.stopPropagation()} style={{ maxWidth: "500px", padding: "24px" }}>
            <h2 style={{ marginBottom: "8px" }}>{editingVendor ? "Edit Billing Vendor" : "Add Billing Vendor"}</h2>
            <p style={{ margin: "0 0 16px", color: "#6f6f6f", fontSize: "0.85rem" }}>
              Panel (routing) vendors are added on <a href="/admin/operations/vendors">Operations › Vendors</a>.
            </p>
            <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
              <input type="text" placeholder="Vendor Name" value={formData.name} style={inputStyle}
                     onChange={e => setFormData({ ...formData, name: e.target.value })} />
              <input type="email" placeholder="Email" value={formData.email} style={inputStyle}
                     onChange={e => setFormData({ ...formData, email: e.target.value })} />
              <input type="text" placeholder="Contact Person" value={formData.contact_person} style={inputStyle}
                     onChange={e => setFormData({ ...formData, contact_person: e.target.value })} />
              <input type="text" placeholder="Phone" value={formData.phone} style={inputStyle}
                     onChange={e => setFormData({ ...formData, phone: e.target.value })} />
              <select value={formData.status} style={inputStyle}
                      onChange={e => setFormData({ ...formData, status: e.target.value })}>
                <option value="active">Active</option>
                <option value="inactive">Inactive</option>
              </select>
              <div style={{ display: "flex", gap: "12px", marginTop: "8px" }}>
                <button className="btn btn-outline" onClick={() => setShowForm(false)}>Cancel</button>
                <button className="btn btn-primary" onClick={saveVendor} disabled={saving}>
                  {saving ? "Saving…" : editingVendor ? "Update" : "Create"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

export default VendorsPage
