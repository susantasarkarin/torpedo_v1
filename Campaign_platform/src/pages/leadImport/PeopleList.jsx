import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { useNavigate } from "react-router-dom"
import LeadTable, { LEAD_COLUMNS_NO_ICP, businessColumn } from "../../components/leads/LeadTable"
import ColdMailDialog from "./ColdMailDialog"
import { UNITS, get, n, setBusiness } from "./leadImportApi"

const COLUMNS_BEFORE = ["lead", "email", "company"]
const COLUMNS_AFTER = ["fit", "reply", "status"]
const PAGE = 50

export default function PeopleList({ summary, initialOrigin = "", reloadKey = 0, onChanged }) {
  const navigate = useNavigate()
  const [leads, setLeads] = useState([])
  const [total, setTotal] = useState(0)
  const [pages, setPages] = useState(1)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState("")
  const [notice, setNotice] = useState("")
  const [page, setPage] = useState(1)
  const [typed, setTyped] = useState("")
  const [search, setSearch] = useState("")
  const [business, setBusinessFilter] = useState("")
  const [origin, setOrigin] = useState(initialOrigin)
  const [leadStatus, setLeadStatus] = useState("")
  const [sort, setSort] = useState({ by: null, order: null })
  const [picked, setPicked] = useState(() => new Set())
  const [bulk, setBulk] = useState("")
  const [bulkBusy, setBulkBusy] = useState(false)
  const [coldOpen, setColdOpen] = useState(false)
  const latest = useRef(0)
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false; latest.current++ } }, [])

  // search waits for a pause in typing, so each key does not start a request
  useEffect(() => {
    const t = setTimeout(() => { setSearch(typed.trim()); setPage(1) }, 300)
    return () => clearTimeout(t)
  }, [typed])

  const load = useCallback(async () => {
    const mine = ++latest.current
    setLoading(true)
    try {
      const d = await get("/records", {
        page, limit: PAGE, search, business, origin, lead_status: leadStatus,
        sort_by: sort.by, sort_order: sort.order,
      })
      if (mine !== latest.current) return // a newer request is on its way
      setLeads(d.leads || [])
      setTotal(d.total || 0)
      setPages(d.pages || 1)
      setError("")
      setLoading(false)
    } catch (e) {
      if (mine !== latest.current) return
      setError(e.message)
      setLoading(false)
    }
  }, [page, search, business, origin, leadStatus, sort])
  useEffect(() => { load() }, [load, reloadKey])

  const filter = setter => value => { setter(value); setPage(1); setPicked(new Set()) }

  const saveOne = async (lead, value) => {
    const before = lead.business_unit || ""
    if (value === before) return
    setNotice("")
    const put = v => setLeads(prev => prev.map(l => (l._id === lead._id ? { ...l, business_unit: v } : l)))
    put(value)
    try {
      await setBusiness([lead._id], value)
      onChanged?.()
    } catch (e) {
      if (alive.current) { put(before); setNotice(`Could not save the Business unit, so it was put back. ${e.message}`) }
    }
  }
  const saveRef = useRef(saveOne)
  saveRef.current = saveOne
  const column = useMemo(() => businessColumn((lead, value) => saveRef.current(lead, value)), [])

  const applyBulk = async () => {
    const ids = [...picked]
    if (!ids.length) return
    setBulkBusy(true)
    setNotice("")
    try {
      await setBusiness(ids, bulk)
      if (!alive.current) return
      setPicked(new Set())
      setNotice(`Business unit changed for ${n(ids.length)} ${ids.length === 1 ? "person" : "people"}.`)
    } catch (e) {
      if (alive.current) setNotice(`Could not save all of them${e.done ? ` (${n(e.done)} saved)` : ""}. ${e.message}`)
    } finally {
      if (alive.current) { setBulkBusy(false); load(); onChanged?.() }
    }
  }

  const ids = leads.map(l => l._id)
  const selection = {
    isSelected: id => picked.has(id),
    onToggle: id => setPicked(prev => { const next = new Set(prev); if (!next.delete(id)) next.add(id); return next }),
    onToggleAll: () => setPicked(prev => {
      const next = new Set(prev)
      if (ids.length && ids.every(id => next.has(id))) ids.forEach(id => next.delete(id))
      else ids.forEach(id => next.add(id))
      return next
    }),
    allSelected: ids.length > 0 && ids.every(id => picked.has(id)),
  }

  const by = summary?.by_business || {}
  const tiles = [["", "Everyone", summary?.total], ...UNITS.map(([k, l]) => [k, l, by[k]]), ["none", "Not set", by.none]]
  const columns = [...COLUMNS_BEFORE, column, ...COLUMNS_AFTER]

  return (
    <div>
      <div className="li-tiles" role="group" aria-label="Filter by business unit">
        {tiles.map(([k, label, count]) => (
          <button key={k || "all"} type="button" className="li-tile" aria-pressed={business === k}
                  onClick={() => filter(setBusinessFilter)(k)}>
            <strong>{count == null ? "–" : n(count)}</strong><span>{label}</span>
          </button>
        ))}
      </div>

      {notice && <p className="li-note" role="status">{notice}</p>}
      {error && <p className="li-error" role="alert">{error} <button type="button" onClick={load}>Retry</button></p>}

      <LeadTable
        leads={leads}
        columns={columns}
        catalog={LEAD_COLUMNS_NO_ICP}
        storageKey="lead_import_cols"
        onRowClick={lead => navigate(`/admin/sales/leads/${lead._id}`)}
        onStatusUpdated={(id, status) => setLeads(prev => prev.map(l => (l._id === id ? { ...l, lead_status: status } : l)))}
        selection={selection}
        sort={sort}
        onSort={(by2, order) => { setSort({ by: by2, order }); setPage(1) }}
        toolbar={
          <>
            <input type="search" placeholder="Search name, email, company…" value={typed} style={{ minWidth: 240 }}
                   onChange={e => setTyped(e.target.value)} aria-label="Search people" />
            <select value={origin} onChange={e => filter(setOrigin)(e.target.value)} aria-label="Came from">
              <option value="">Came from: anywhere</option>
              <option value="file">An uploaded file</option>
            </select>
            <select value={leadStatus} onChange={e => filter(setLeadStatus)(e.target.value)} aria-label="Status">
              <option value="">Any status</option>
              <option value="Positive">Positive</option>
              <option value="Needs Human">Needs Human</option>
              <option value="Neutral">Neutral</option>
              <option value="Nurture">Nurture</option>
              <option value="Negative">Negative</option>
            </select>
            {loading && <span className="li-sub" role="status">Loading…</span>}
          </>
        }
        empty={
          <div className="li-empty">
            <p>{loading ? "Loading people…" : "No people match. Upload a file, or clear the filters."}</p>
          </div>
        }
      />

      {picked.size > 0 && (
        <div className="li-bulk" role="region" aria-label="Selected people">
          <span>{n(picked.size)} selected</span>
          <label>Business unit
            <select value={bulk} onChange={e => setBulk(e.target.value)} disabled={bulkBusy} aria-label="Business unit for the selected people">
              <option value="">Not set</option>
              {UNITS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select>
          </label>
          <button type="button" className="li-btn" onClick={applyBulk} disabled={bulkBusy}>
            {bulkBusy ? "Saving…" : "Apply to selected"}
          </button>
          <button type="button" className="li-btn secondary" onClick={() => setColdOpen(true)} disabled={bulkBusy}>Add to cold mail</button>
          <button type="button" className="li-link" onClick={() => setPicked(new Set())} disabled={bulkBusy}>Clear selection</button>
        </div>
      )}

      {coldOpen && (
        <ColdMailDialog ids={[...picked]} onClose={() => setColdOpen(false)}
                        onAdded={count => {
                          setColdOpen(false)
                          setPicked(new Set())
                          setNotice(`${n(count)} ${count === 1 ? "person" : "people"} added to cold mail.`)
                        }} />
      )}

      {pages > 1 && (
        <div className="li-pager">
          <button type="button" className="li-btn secondary" disabled={page <= 1} onClick={() => setPage(p => p - 1)} aria-label="Previous page">←</button>
          <span>Page {page} of {pages} · {n(total)} people</span>
          <button type="button" className="li-btn secondary" disabled={page >= pages} onClick={() => setPage(p => p + 1)} aria-label="Next page">→</button>
        </div>
      )}
    </div>
  )
}
