"use client";

import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { API_BASE_URL } from "../../config"; // adjust path if needed
import "./VendorsPage.css";
import { buildApiUrl } from "../../config"
import { confirmAction, notify } from "../../utils/notify"
import { authFetch } from "../../utils/api"

// Router link: no pid; Torpedo qualifies the respondent and picks the survey.
// Panel / single-project traffic keeps using the project's pid entry link.
const routerLinkFor = (vid) =>
  `${window.location.origin}/takesurvey?api=false&route=1&vid=${vid}&cc=[%CC%]&rid=[%RID%]`;

function VendorsPage() {
  const navigate = useNavigate(); // ✅ must be defined first
  const [vendors, setVendors] = useState([]);
  const [showForm, setShowForm] = useState(false);
  const [editingId, setEditingId] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [search, setSearch] = useState("");
  const [currentPage, setCurrentPage] = useState(1);
  const [recordsPerPage, setRecordsPerPage] = useState(10);

  const emptyForm = {
    vid: "",
    vendorName: "",
    vendorEmail: "",
    vendorVariable: "",
    vendorType: "Panel",
    adPlatform: "",
    status: "Active",
    completeRD: [],
    terminateRD: [],
    quotaFullRD: [],
  };

  const [formData, setFormData] = useState(emptyForm);

  // 🔹 Fetch Vendors (with session + 401 handling)
  useEffect(() => {
    const sessionId = localStorage.getItem("session_id");
    if (!sessionId) {
      navigate("/login");
      return;
    }

    const fetchVendors = async () => {
      try {
        const res = await authFetch(buildApiUrl(`/api/vendors/`), {
          headers: {
            "Content-Type": "application/json",
            Authorization: sessionId,
          },
        });

        if (res.status === 401) {
          notify("Session expired. Please login again.");
          localStorage.removeItem("session_id");
          navigate("/login");
          return;
        }

        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Failed to load vendors");
        setVendors(data.vendors || []);
      } catch (e) {
        setError(e.message || "Failed to load vendors");
      }
    };
    fetchVendors();
  }, [navigate]);

  // 🔹 Create or Update Vendor
  const saveVendor = async () => {
    // Validate required fields
    if (!formData.vendorName || !formData.vendorName.trim()) {
      setError("❌ Vendor Name is required");
      return;
    }
    if (!formData.vendorVariable || !formData.vendorVariable.trim()) {
      setError("❌ Vendor Variable is required");
      return;
    }
    if (!formData.vendorType || !formData.vendorType.trim()) {
      setError("❌ Vendor Type is required");
      return;
    }
    if (formData.vendorType === "Paid Ads" && !formData.adPlatform) {
      setError("❌ Choose the ad platform for a Paid Ads vendor");
      return;
    }
    if (!formData.status || !formData.status.trim()) {
      setError("❌ Status is required");
      return;
    }

    setLoading(true);
    setError(null);

    const sessionId = localStorage.getItem("session_id");
    if (!sessionId) {
      navigate("/login");
      return;
    }

    try {
      const payload = {
        ...formData,
        completeRD: formData.completeRD.filter(Boolean),
        terminateRD: formData.terminateRD.filter(Boolean),
        quotaFullRD: formData.quotaFullRD.filter(Boolean),
      };
      delete payload.vid;

      const url = editingId
        ? buildApiUrl(`/api/vendors/${editingId}`)
        : buildApiUrl(`/api/vendors/`);
      const method = editingId ? "PUT" : "POST";

      const res = await authFetch(url, {
        method,
        headers: {
          "Content-Type": "application/json",
          Authorization: sessionId,
        },
        body: JSON.stringify(payload),
      });

      if (res.status === 401) {
        notify("Session expired. Please login again.");
        localStorage.removeItem("session_id");
        navigate("/login");
        return;
      }

      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Failed to save vendor");

      if (editingId) {
        setVendors((prev) =>
          prev.map((v) => (v._id === editingId ? { ...v, ...payload } : v))
        );
      } else {
        setVendors((prev) => [...prev, data.vendor]);
      }

      setShowForm(false);
      setEditingId(null);
      setFormData(emptyForm);
    } catch (e) {
      setError(e.message || "Save failed");
    } finally {
      setLoading(false);
    }
  };

  // 🔹 Delete Vendor
  const deleteVendor = async (id) => {
    if (!(await confirmAction("Delete this vendor?"))) return;
    const sessionId = localStorage.getItem("session_id");
    if (!sessionId) {
      navigate("/login");
      return;
    }

    try {
      const res = await authFetch(buildApiUrl(`/api/vendors/${id}`), {
        method: "DELETE",
        headers: {
          "Content-Type": "application/json",
          Authorization: sessionId,
        },
      });

      if (res.status === 401) {
        notify("Session expired. Please login again.");
        localStorage.removeItem("session_id");
        navigate("/login");
        return;
      }

      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Failed to delete vendor");
      setVendors((prev) => prev.filter((v) => v._id !== id));
    } catch (e) {
      setError(e.message || "Delete failed");
    }
  };

  // 🔹 Open modals
  const openCreate = () => {
    setEditingId(null);
    setFormData(emptyForm);
    setShowForm(true);
  };

  const openEdit = (v) => {
    setEditingId(v._id);
    setFormData({
      vid: v.vid || "",
      vendorName: v.vendorName || "",
      vendorEmail: v.vendorEmail || "",
      vendorVariable: v.vendorVariable || "",
      vendorType: v.vendorType || "Panel",
      adPlatform: v.adPlatform || "",
      status: v.status || "Active",
      completeRD: Array.isArray(v.completeRD)
        ? v.completeRD
        : [v.completeRD].filter(Boolean),
      terminateRD: Array.isArray(v.terminateRD)
        ? v.terminateRD
        : [v.terminateRD].filter(Boolean),
      quotaFullRD: Array.isArray(v.quotaFullRD)
        ? v.quotaFullRD
        : [v.quotaFullRD].filter(Boolean),
    });
    setShowForm(true);
  };

  // 🔹 Search filter
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return vendors;
    return vendors.filter((v) =>
      ["vid", "vendorName", "vendorEmail", "vendorVariable", "vendorType"].some(
        (field) => String(v[field] || "").toLowerCase().includes(q)
      )
    );
  }, [vendors, search]);

  const totalPages = Math.ceil(filtered.length / recordsPerPage);
  const startIdx = (currentPage - 1) * recordsPerPage;
  const endIdx = startIdx + recordsPerPage;
  const paginatedVendors = filtered.slice(startIdx, endIdx);

  const handleSearch = (value) => {
    setSearch(value);
    setCurrentPage(1);
  };

  const handleRecordsPerPageChange = (value) => {
    setRecordsPerPage(parseInt(value));
    setCurrentPage(1);
  };

  return (
    <div style={styles.container}>
      <div style={styles.header}>
        <div>
          <h2 className="cx-page-title" style={styles.title}>Vendors</h2>
          <p style={styles.subtitle}>Manage your survey vendors and their information</p>
        </div>
        <button style={styles.btnPrimary} onClick={openCreate}>
          + Add New Vendor
        </button>
      </div>

      {error && (
        <div style={styles.errorAlert}>
          {error}
        </div>
      )}

      <div style={styles.searchSection}>
        <input
          style={styles.searchInput}
          value={search}
          onChange={(e) => handleSearch(e.target.value)}
          placeholder="Search vendors by VID, name, email, variable, type..."
        />
        <select
          style={styles.recordsPerPageSelect}
          value={recordsPerPage}
          onChange={e => handleRecordsPerPageChange(e.target.value)}
        >
          <option value={10}>10 per page</option>
          <option value={20}>20 per page</option>
          <option value={50}>50 per page</option>
          <option value={100}>100 per page</option>
          <option value={200}>200 per page</option>
        </select>
        <div style={styles.stats}>
          <span>Total Vendors: <strong>{vendors.length}</strong></span>
          <span>Active: <strong>{vendors.filter(v => v.status === 'Active').length}</strong></span>
          <span>Inactive: <strong>{vendors.filter(v => v.status === 'Inactive').length}</strong></span>
        </div>
      </div>

      <div style={styles.tableContainer}>
        <table style={styles.table}>
          <thead style={styles.thead}>
            <tr>
              <th style={styles.th}>Vendor No</th>
              <th style={styles.th}>VID</th>
              <th style={styles.th}>Vendor Name</th>
              <th style={styles.th}>Email</th>
              <th style={styles.th}>Variable</th>
              <th style={styles.th}>Type</th>
              <th style={styles.th}>Status</th>
              <th style={styles.th}>Actions</th>
            </tr>
          </thead>
          <tbody>
            {paginatedVendors.map(v => (
              <tr key={v._id} style={styles.tr}>
                <td style={styles.td}>
                  <span style={styles.vid}>{v.vendorNo || 'N/A'}</span>
                </td>
                <td style={styles.td}>
                  <span style={styles.vid}>{v.vid || 'N/A'}</span>
                </td>
                <td style={styles.td}>{v.vendorName}</td>
                <td style={styles.td}>{v.vendorEmail}</td>
                <td style={styles.td}>{v.vendorVariable}</td>
                <td style={styles.td}>
                  <span style={{
                    ...styles.typeBadge,
                    ...(v.vendorType === 'Panel' ? styles.typePanel : 
                        v.vendorType === 'Affiliate' ? styles.typeAffiliate : 
                        styles.typeAPI)
                  }}>
                    {v.vendorType}{v.vendorType === "Paid Ads" && v.adPlatform ? ` · ${v.adPlatform}` : ""}
                  </span>
                </td>
                <td style={styles.td}>
                  <span style={{
                    ...styles.statusBadge,
                    ...(v.status === 'Active' ? styles.statusActive : styles.statusInactive)
                  }}>
                    {v.status}
                  </span>
                </td>
                <td style={styles.td}>
                  <div style={styles.actionButtons}>
                    <button style={styles.btnEdit} onClick={() => openEdit(v)}>✏️</button>
                    <button style={styles.btnDelete} onClick={() => deleteVendor(v._id)}>🗑️</button>
                  </div>
                </td>
              </tr>
            ))}
            {paginatedVendors.length === 0 && filtered.length === 0 && (
              <tr>
                <td colSpan={7} style={styles.emptyState}>
                  No vendors found.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {totalPages > 1 && (
        <div style={styles.paginationContainer}>
          <button
            style={{...styles.paginationBtn, ...(currentPage === 1 ? styles.paginationBtnDisabled : {})}}
            onClick={() => setCurrentPage(Math.max(1, currentPage - 1))}
            disabled={currentPage === 1}
          >
            ← Previous
          </button>
          <div style={styles.pageInfo}>
            Page <strong>{currentPage}</strong> of <strong>{totalPages}</strong>
          </div>
          <button
            style={{...styles.paginationBtn, ...(currentPage === totalPages ? styles.paginationBtnDisabled : {})}}
            onClick={() => setCurrentPage(Math.min(totalPages, currentPage + 1))}
            disabled={currentPage === totalPages}
          >
            Next →
          </button>
        </div>
      )}

      {/* Add/Edit Modal */}
      {showForm && (
        <div style={styles.modal} onClick={(e) => {
          if (e.target === e.currentTarget) setShowForm(false)
        }}>
          <div style={styles.modalContent} onClick={(e) => e.stopPropagation()}>
            <div style={styles.modalHeader}>
              <h3 style={styles.modalTitle}>{editingId ? "Edit Vendor" : "Add New Vendor"}</h3>
              <button style={styles.closeBtn} onClick={() => setShowForm(false)}>×</button>
            </div>

            <div style={styles.modalBody}>
              <div style={styles.section}>
                <h4 style={styles.sectionTitle}>Basic Information</h4>
                
                <div style={styles.formGroup}>
                  <label style={styles.label}>VID {!editingId && "(Auto-generated)"}</label>
                  <input
                    style={{...styles.input, backgroundColor: editingId ? '#f5f3ef' : '#fff', cursor: editingId ? 'not-allowed' : 'default'}}
                    value={editingId ? (formData.vid || "") : ""}
                    disabled={editingId}
                    readOnly
                    placeholder={!editingId ? "Will be auto-generated" : ""}
                  />
                </div>

                {editingId && formData.vid && (
                  <div style={styles.formGroup}>
                    <label style={styles.label}>Router link (no pid)</label>
                    <div style={{ display: "flex", gap: 8 }}>
                      <input style={{ ...styles.input, backgroundColor: "#f5f3ef" }} value={routerLinkFor(formData.vid)} readOnly />
                      <button
                        type="button"
                        style={{ ...styles.input, width: "auto", cursor: "pointer" }}
                        onClick={() => {
                          navigator.clipboard?.writeText(routerLinkFor(formData.vid));
                          notify("Router link copied");
                        }}
                      >
                        Copy
                      </button>
                    </div>
                    <small style={{ color: "#6f6f6f", fontSize: 12 }}>
                      For sources that don't target one project: Torpedo qualifies each respondent and routes them to an
                      eligible live survey in their country. Replace [%CC%] / [%RID%] with this vendor's own macros.
                      Your panel and single-project traffic keep using each project's entry link (with pid).
                    </small>
                  </div>
                )}

                <div style={styles.formGroup}>
                  <label style={styles.label}>Vendor Name <span style={styles.required}>*</span></label>
                  <input
                    style={styles.input}
                    name="vendorName"
                    value={formData.vendorName}
                    onChange={e => setFormData({ ...formData, vendorName: e.target.value })}
                    placeholder="Enter vendor name"
                  />
                </div>

                <div style={styles.formRow}>
                  <div style={styles.formGroup}>
                    <label style={styles.label}>Vendor Variable <span style={styles.required}>*</span></label>
                    <input
                      style={styles.input}
                      name="vendorVariable"
                      value={formData.vendorVariable}
                      onChange={e => setFormData({ ...formData, vendorVariable: e.target.value })}
                      placeholder="Variable name"
                      required
                    />
                  </div>

                  <div style={styles.formGroup}>
                    <label style={styles.label}>Vendor Type <span style={styles.required}>*</span></label>
                    <select
                      style={styles.select}
                      name="vendorType"
                      value={formData.vendorType}
                      onChange={e => setFormData({ ...formData, vendorType: e.target.value })}
                    >
                      <option>Panel</option>
                      <option>DIY Platform</option>
                      <option>API</option>
                      <option>Paid Ads</option>
                    </select>
                  </div>

                  {formData.vendorType === "Paid Ads" && (
                    <div style={styles.formGroup}>
                      <label style={styles.label}>Ad Platform <span style={styles.required}>*</span></label>
                      <select
                        style={styles.select}
                        name="adPlatform"
                        value={formData.adPlatform}
                        onChange={e => setFormData({ ...formData, adPlatform: e.target.value })}
                      >
                        <option value="">Select…</option>
                        <option value="multi">All ad sources (Ad Traffic module)</option>
                        <option value="meta">Meta (Facebook / Instagram)</option>
                        <option value="google_ads">Google Ads</option>
                        <option value="tiktok">TikTok</option>
                        <option value="other">Other</option>
                      </select>
                      <small style={{ color: "#6f6f6f", fontSize: 12 }}>
                        Paid Ads respondents are asked for name, email, phone and panel consent on the landing page.
                      </small>
                    </div>
                  )}
                </div>

                <div style={styles.formGroup}>
                  <label style={styles.label}>Status <span style={styles.required}>*</span></label>
                  <select
                    style={styles.select}
                    name="status"
                    value={formData.status}
                    onChange={e => setFormData({ ...formData, status: e.target.value })}
                    required
                  >
                    <option>Active</option>
                    <option>Inactive</option>
                  </select>
                </div>
              </div>

              <div style={styles.section}>
                <h4 style={styles.sectionTitle}>Redirect Links</h4>
                <div style={styles.formGroup}>
                  <label style={styles.label}>Complete RD (one per line)</label>
                  <textarea
                    style={styles.textarea}
                    value={formData.completeRD.join("\n")}
                    onChange={e => setFormData({ ...formData, completeRD: e.target.value.split("\n") })}
                    placeholder="Enter complete redirect URLs, one per line"
                    rows="4"
                  />
                </div>

                <div style={styles.formGroup}>
                  <label style={styles.label}>Terminate RD (one per line)</label>
                  <textarea
                    style={styles.textarea}
                    value={formData.terminateRD.join("\n")}
                    onChange={e => setFormData({ ...formData, terminateRD: e.target.value.split("\n") })}
                    placeholder="Enter terminate redirect URLs, one per line"
                    rows="4"
                  />
                </div>

                <div style={styles.formGroup}>
                  <label style={styles.label}>Quota Full RD (one per line)</label>
                  <textarea
                    style={styles.textarea}
                    value={formData.quotaFullRD.join("\n")}
                    onChange={e => setFormData({ ...formData, quotaFullRD: e.target.value.split("\n") })}
                    placeholder="Enter quota full redirect URLs, one per line"
                    rows="4"
                  />
                </div>
              </div>
            </div>

            <div style={styles.modalFooter}>
              <button style={styles.btnCancel} onClick={() => setShowForm(false)} disabled={loading}>
                Cancel
              </button>
              <button style={styles.btnSave} onClick={saveVendor} disabled={loading}>
                {loading ? "Saving…" : editingId ? "Save Changes" : "Add Vendor"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

const styles = {
  container: {
    maxWidth: '1400px',
    margin: '0 auto',
    padding: '2rem',
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif',
    backgroundColor: '#faf9f7',
    minHeight: '100vh',
  },
  header: {
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'flex-start',
    marginBottom: '2rem',
  },
  title: {
    fontSize: '2rem',
    fontWeight: '700',
    margin: '0 0 0.5rem 0',
    color: '#1a1a1a',
  },
  subtitle: {
    color: '#5c5c5c',
    margin: '0',
    fontSize: '0.95rem',
  },
  btnPrimary: {
    padding: '0.75rem 1.5rem',
    backgroundColor: '#e8910a',
    color: 'white',
    border: 'none',
    borderRadius: '0.5rem',
    fontSize: '0.95rem',
    fontWeight: '500',
    cursor: 'pointer',
    transition: 'all 0.2s',
  },
  errorAlert: {
    padding: '1rem',
    marginBottom: '1.5rem',
    backgroundColor: '#fee2e2',
    color: '#991b1b',
    borderRadius: '0.5rem',
    border: '1px solid #fecaca',
  },
  searchSection: {
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: '1.5rem',
    padding: '1.25rem',
    backgroundColor: 'white',
    borderRadius: '0.75rem',
    boxShadow: '0 1px 3px rgba(0,0,0,0.1)',
  },
  searchInput: {
    flex: '1',
    maxWidth: '400px',
    padding: '0.75rem 1rem',
    border: '1px solid #d4cec3',
    borderRadius: '0.5rem',
    fontSize: '0.95rem',
  },
  recordsPerPageSelect: {
    padding: '0.75rem 1rem',
    border: '1px solid #d4cec3',
    borderRadius: '0.5rem',
    fontSize: '0.95rem',
    backgroundColor: 'white',
    cursor: 'pointer',
  },
  stats: {
    display: 'flex',
    gap: '2rem',
    fontSize: '0.9rem',
    color: '#5c5c5c',
  },
  tableContainer: {
    backgroundColor: 'white',
    borderRadius: '0.75rem',
    overflow: 'hidden',
    boxShadow: '0 1px 3px rgba(0,0,0,0.1)',
  },
  table: {
    width: '100%',
    borderCollapse: 'collapse',
  },
  thead: {
    backgroundColor: '#faf9f7',
    borderBottom: '2px solid #e8e4dc',
  },
  th: {
    padding: '1rem',
    textAlign: 'left',
    fontSize: '0.875rem',
    fontWeight: '600',
    textTransform: 'uppercase',
    color: '#5c5c5c',
    letterSpacing: '0.05em',
  },
  tr: {
    borderBottom: '1px solid #e8e4dc',
    transition: 'background-color 0.15s',
  },
  td: {
    padding: '1rem',
    fontSize: '0.9rem',
    color: '#4a4a4a',
  },
  vid: {
    fontWeight: '600',
    color: '#a15f06',
    fontFamily: 'monospace',
    fontSize: '0.95rem',
  },
  statusBadge: {
    display: 'inline-block',
    padding: '0.375rem 0.75rem',
    borderRadius: '0.375rem',
    fontSize: '0.875rem',
    fontWeight: '600',
    textTransform: 'capitalize',
  },
  statusActive: {
    backgroundColor: '#dcfce7',
    color: '#166534',
  },
  statusInactive: {
    backgroundColor: '#e8e4dc',
    color: '#5c5c5c',
  },
  typeBadge: {
    display: 'inline-block',
    padding: '0.375rem 0.75rem',
    borderRadius: '0.375rem',
    fontSize: '0.875rem',
    fontWeight: '600',
  },
  typePanel: {
    backgroundColor: '#fdf4e7',
    color: '#d17f08',
  },
  typeAffiliate: {
    backgroundColor: '#fce7f3',
    color: '#9f1239',
  },
  typeAPI: {
    backgroundColor: '#fdf4e7',
    color: '#d17f08',
  },
  actionButtons: {
    display: 'flex',
    gap: '0.5rem',
  },
  btnEdit: {
    padding: '0.5rem 0.75rem',
    backgroundColor: '#5c5c5c',
    color: 'white',
    border: 'none',
    borderRadius: '0.375rem',
    cursor: 'pointer',
    fontSize: '1rem',
  },
  btnDelete: {
    padding: '0.5rem 0.75rem',
    backgroundColor: '#dc2626',
    color: 'white',
    border: 'none',
    borderRadius: '0.375rem',
    cursor: 'pointer',
    fontSize: '1rem',
  },
  emptyState: {
    textAlign: 'center',
    padding: '3rem',
    color: '#6f6f6f',
  },
  modal: {
    position: 'fixed',
    top: '0',
    left: '0',
    right: '0',
    bottom: '0',
    backgroundColor: 'rgba(0, 0, 0, 0.5)',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    zIndex: '1000',
    padding: '1rem',
  },
  modalContent: {
    backgroundColor: 'white',
    borderRadius: '0.75rem',
    width: '100%',
    maxWidth: '700px',
    maxHeight: '90vh',
    overflow: 'hidden',
    display: 'flex',
    flexDirection: 'column',
    boxShadow: '0 25px 50px -12px rgba(0, 0, 0, 0.25)',
  },
  modalHeader: {
    padding: '1.5rem',
    borderBottom: '1px solid #e8e4dc',
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'center',
    backgroundColor: 'white',
  },
  modalTitle: {
    fontSize: '1.5rem',
    fontWeight: '600',
    color: '#1a1a1a',
    margin: '0',
  },
  closeBtn: {
    background: 'none',
    border: 'none',
    fontSize: '2rem',
    color: '#6f6f6f',
    cursor: 'pointer',
    padding: '0',
    width: '2rem',
    height: '2rem',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    lineHeight: '1',
  },
  modalBody: {
    padding: '1.5rem',
    overflowY: 'auto',
    flex: '1',
  },
  section: {
    marginBottom: '2rem',
    paddingBottom: '1.5rem',
    borderBottom: '1px solid #e8e4dc',
  },
  sectionTitle: {
    fontSize: '1.1rem',
    fontWeight: '600',
    color: '#1a1a1a',
    marginBottom: '1rem',
  },
  formRow: {
    display: 'grid',
    gridTemplateColumns: '1fr 1fr',
    gap: '1rem',
  },
  formGroup: {
    display: 'flex',
    flexDirection: 'column',
    marginBottom: '1rem',
  },
  label: {
    marginBottom: '0.5rem',
    fontSize: '0.875rem',
    fontWeight: '500',
    color: '#4a4a4a',
  },
  required: {
    color: '#dc2626',
  },
  input: {
    padding: '0.75rem',
    border: '1px solid #d4cec3',
    borderRadius: '0.5rem',
    fontSize: '0.95rem',
    transition: 'all 0.2s',
    backgroundColor: 'white',
  },
  select: {
    padding: '0.75rem',
    border: '1px solid #d4cec3',
    borderRadius: '0.5rem',
    fontSize: '0.95rem',
    transition: 'all 0.2s',
    cursor: 'pointer',
    backgroundColor: 'white',
  },
  textarea: {
    padding: '0.75rem',
    border: '1px solid #d4cec3',
    borderRadius: '0.5rem',
    fontSize: '0.95rem',
    transition: 'all 0.2s',
    fontFamily: 'inherit',
    resize: 'vertical',
  },
  modalFooter: {
    padding: '1rem 1.5rem',
    borderTop: '1px solid #e8e4dc',
    display: 'flex',
    justifyContent: 'flex-end',
    gap: '0.75rem',
    backgroundColor: 'white',
  },
  btnCancel: {
    padding: '0.75rem 1.5rem',
    backgroundColor: '#5c5c5c',
    color: 'white',
    border: 'none',
    borderRadius: '0.5rem',
    fontSize: '0.95rem',
    fontWeight: '500',
    cursor: 'pointer',
  },
  btnSave: {
    padding: '0.75rem 1.5rem',
    backgroundColor: '#e8910a',
    color: 'white',
    border: 'none',
    borderRadius: '0.5rem',
    fontSize: '0.95rem',
    fontWeight: '500',
    cursor: 'pointer',
  },
  paginationContainer: {
    display: 'flex',
    justifyContent: 'center',
    alignItems: 'center',
    gap: '1rem',
    marginTop: '2rem',
    padding: '1rem',
    backgroundColor: 'white',
    borderRadius: '0.75rem',
    boxShadow: '0 1px 3px rgba(0,0,0,0.1)',
  },
  paginationBtn: {
    padding: '0.5rem 1rem',
    backgroundColor: '#e8910a',
    color: 'white',
    border: 'none',
    borderRadius: '0.375rem',
    fontSize: '0.9rem',
    fontWeight: '500',
    cursor: 'pointer',
    transition: 'all 0.2s',
  },
  paginationBtnDisabled: {
    backgroundColor: '#d4cec3',
    cursor: 'not-allowed',
    opacity: '0.6',
  },
  pageInfo: {
    fontSize: '0.9rem',
    color: '#5c5c5c',
    minWidth: '150px',
    textAlign: 'center',
  },
}

export default VendorsPage
