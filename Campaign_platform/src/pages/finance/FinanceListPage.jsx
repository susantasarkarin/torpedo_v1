/**
 * Every Finance tab: the Panel › Members list look (owner 2026-12-04, was the
 * Sales LeadTable), server paging / search / sort, no row actions — a row opens
 * the record in a new tab, where it is edited.
 */
import { useEffect, useState } from "react"
import { useNavigate } from "react-router-dom"
import { buildApiUrl } from "../../config"
import { authFetch } from "../../utils/api"
import { L, Th, Row, Pager } from "../../components/ui/ListTable"
import { FINANCE_KINDS, apiKind } from "../../components/finance/financeKinds"
import "../../styles/SalesPages.css"

const NUMERIC = /total|amount|balance|payable|rate|_count$/
const DATE = /date$|^date$/

export default function FinanceListPage({ kind, importPath }) {
  const cfg = FINANCE_KINDS[kind]
  const navigate = useNavigate()
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [pages, setPages] = useState(1)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(25)
  const [search, setSearch] = useState("")
  const [statusFilter, setStatusFilter] = useState("")
  const [sort, setSort] = useState({ by: null, order: null })
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState("")
  const [reload, setReload] = useState(0)

  useEffect(() => {
    let live = true
    const t = setTimeout(async () => {
      setLoading(true)
      setError("")
      const qs = new URLSearchParams({ page, page_size: pageSize })
      if (search.trim()) qs.set("search", search.trim())
      if (statusFilter) qs.set("status", statusFilter)
      if (sort.by) { qs.set("sort", sort.by); qs.set("order", sort.order) }
      try {
        const r = await authFetch(buildApiUrl(`/finance/records/${apiKind(kind)}?${qs}`))
        if (!r.ok) throw new Error(`HTTP ${r.status}`)
        const d = await r.json()
        if (!live) return
        setRows(d.records || [])
        setTotal(d.total || 0)
        setPages(d.pages || 1)
      } catch (e) {
        if (live) setError(`Could not load ${cfg.title.toLowerCase()} (${e.message}).`)
      } finally {
        if (live) setLoading(false)
      }
    }, search ? 300 : 0)
    return () => { live = false; clearTimeout(t) }
  }, [kind, page, pageSize, search, statusFilter, sort, reload])

  // Click cycles a column: ascending → descending → unsorted.
  const sortBy = (key) => {
    const next = sort.by !== key ? { by: key, order: "asc" } : sort.order === "asc" ? { by: key, order: "desc" } : { by: null, order: null }
    setSort(next)
    setPage(1)
  }

  const open = (id) => window.open(`/admin/finance/record/${kind}/${id}`, "_blank", "noopener")

  return (
    <div className="sales-page">
      <div className="page-header">
        <div className="header-left">
          <h1 className="cx-page-title">{cfg.title}</h1>
          <p className="subtitle">{total.toLocaleString("en-IN")} {cfg.title.toLowerCase()} · {cfg.subtitle}</p>
        </div>
        <div className="header-actions">
          {importPath && <button className="btn btn-secondary" onClick={() => navigate(importPath)}>Import</button>}
          <button className="btn btn-primary" onClick={() => open("new")}>+ New {cfg.singular.toLowerCase()}</button>
        </div>
      </div>

      {error && <div className="error-alert">{error}</div>}

      <div className="card">
        <div style={L.filters}>
          <input type="text" placeholder={`Search ${cfg.title.toLowerCase()}…`} value={search} style={L.search}
                 onChange={(e) => { setSearch(e.target.value); setPage(1) }} aria-label={`Search ${cfg.title}`} />
          {cfg.statuses && (
            <select value={statusFilter} style={L.select} onChange={(e) => { setStatusFilter(e.target.value); setPage(1) }} aria-label="Status">
              <option value="">All statuses</option>
              {cfg.statuses.map((s) => <option key={s} value={s}>{s.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase())}</option>)}
            </select>
          )}
          <button style={L.refresh} onClick={() => setReload((n) => n + 1)}>↻ Refresh</button>
        </div>
        <div style={L.count}>{loading ? "Loading…" : `${total.toLocaleString("en-IN")} ${cfg.title.toLowerCase()}`}</div>

        <div style={L.scroll}>
          <table style={L.table}>
            <thead>
              <tr style={L.headRow}>
                {cfg.columns.map((c) => (
                  <Th key={c.key} style={NUMERIC.test(c.key) ? { textAlign: "right" } : undefined}
                      active={sort.by === c.key} dir={sort.order}
                      onSort={c.sortable === false ? undefined : () => sortBy(c.key)}>{c.label}</Th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr><td colSpan={cfg.columns.length} style={L.empty}>
                  {loading ? `Loading ${cfg.title.toLowerCase()}…` : `No ${cfg.title.toLowerCase()} found`}
                </td></tr>
              ) : rows.map((r) => (
                <Row key={r._id} onClick={() => open(r._id)}>
                  {cfg.columns.map((c, i) => (
                    <td key={c.key} style={{ ...L.td, ...(i === 0 ? L.first : {}), ...(NUMERIC.test(c.key) ? L.num : {}),
                                             ...(DATE.test(c.key) ? L.muted : {}) }}>
                      {c.render(r)}
                    </td>
                  ))}
                </Row>
              ))}
            </tbody>
          </table>
        </div>

        <Pager page={page} pages={pages} total={total} noun={cfg.title.toLowerCase()} onPage={setPage}
               pageSize={pageSize} onPageSize={(v) => { setPageSize(v); setPage(1) }} />
      </div>
    </div>
  )
}
