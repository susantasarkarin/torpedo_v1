import { useState } from "react"
import { humanize, EMPTY_FILTERS } from "./kbApi"

// Shared filter bar for Search and Ask.
export default function Filters({ facets, value, onChange }) {
  const [typesOpen, setTypesOpen] = useState(false)
  const set = (patch) => onChange({ ...value, ...patch })
  const types = facets?.doc_type || []
  const years = (facets?.year || []).map((y) => y.value).filter(Boolean).sort((a, b) => b - a)
  const toggleType = (t) =>
    set({ doc_type: value.doc_type.includes(t) ? value.doc_type.filter((x) => x !== t) : [...value.doc_type, t] })
  const active = value.doc_type.length || value.source || value.project || value.counterparty || value.year_from || value.year_to

  return (
    <div className="kb-filters">
      <div className="kb-multi">
        <button type="button" className="kb-select-btn" onClick={() => setTypesOpen((o) => !o)}>
          {value.doc_type.length ? `${value.doc_type.length} type${value.doc_type.length > 1 ? "s" : ""}` : "All document types"} ▾
        </button>
        {typesOpen && (
          <div className="kb-multi-menu" onMouseLeave={() => setTypesOpen(false)}>
            {types.length === 0 && <div className="kb-muted kb-pad">No types loaded</div>}
            {types.map((t) => (
              <label key={t.value} className="kb-check">
                <input type="checkbox" checked={value.doc_type.includes(t.value)} onChange={() => toggleType(t.value)} />
                <span>{humanize(t.value)}</span>
                <span className="kb-count">{t.count?.toLocaleString()}</span>
              </label>
            ))}
          </div>
        )}
      </div>

      <div className="kb-seg" role="group" aria-label="Source">
        {[["", "All"], ["document", "Documents"], ["email", "Emails"]].map(([v, l]) => (
          <button key={l} type="button" className={value.source === v ? "on" : ""} onClick={() => set({ source: v })}>{l}</button>
        ))}
      </div>

      <select value={value.year_from} onChange={(e) => set({ year_from: e.target.value })} aria-label="Year from">
        <option value="">From year</option>
        {years.map((y) => <option key={y} value={y}>{y}</option>)}
      </select>
      <select value={value.year_to} onChange={(e) => set({ year_to: e.target.value })} aria-label="Year to">
        <option value="">To year</option>
        {years.map((y) => <option key={y} value={y}>{y}</option>)}
      </select>

      <input className="kb-input-sm" placeholder="Project" value={value.project} onChange={(e) => set({ project: e.target.value })} />
      <input className="kb-input-sm" placeholder="Client / counterparty" value={value.counterparty} onChange={(e) => set({ counterparty: e.target.value })} />

      {active ? <button type="button" className="kb-link" onClick={() => onChange(EMPTY_FILTERS)}>Clear</button> : null}

      {value.doc_type.length > 0 && (
        <div className="kb-chips">
          {value.doc_type.map((t) => (
            <span key={t} className="kb-chip">{humanize(t)} <button type="button" onClick={() => toggleType(t)} aria-label="Remove">×</button></span>
          ))}
        </div>
      )}
    </div>
  )
}
