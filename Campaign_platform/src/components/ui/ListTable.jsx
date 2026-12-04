/**
 * The Panel › Members list look (owner 2026-12-04), shared by the Vendor and
 * Finance lists: a card with a filter row (search, selects, orange Refresh),
 * a count line, a plain table with sortable "↕" headers and hover rows, and
 * "Page X of Y · N" paging.
 */
import { useState } from "react"

export const L = {
  filters: { display: "flex", gap: "0.75rem", marginBottom: "1rem", flexWrap: "wrap", alignItems: "center" },
  search: { flex: 1, minWidth: 220, padding: "0.5rem 0.75rem", border: "1px solid #d4cec3", borderRadius: 6, fontSize: "0.875rem" },
  select: { padding: "0.5rem 0.75rem", border: "1px solid #d4cec3", borderRadius: 6, fontSize: "0.875rem", background: "#fff" },
  refresh: { padding: "0.5rem 1rem", background: "#f97316", color: "#fff", border: "none", borderRadius: 6,
             fontSize: "0.875rem", fontWeight: 600, cursor: "pointer" },
  secondary: { padding: "0.5rem 1rem", background: "#fff", color: "#1a1a1a", border: "1px solid #d4cec3", borderRadius: 6,
               fontSize: "0.875rem", fontWeight: 600, cursor: "pointer" },
  count: { fontSize: "0.875rem", color: "#6f6f6f", marginBottom: "0.75rem" },
  scroll: { overflowX: "auto" },
  table: { width: "100%", borderCollapse: "collapse", fontSize: "0.875rem" },
  headRow: { background: "#faf9f7", borderBottom: "2px solid #e8e4dc" },
  th: { textAlign: "left", padding: "0.75rem", fontSize: "0.8rem", color: "#5c5c5c", textTransform: "uppercase",
        letterSpacing: "0.03em", fontWeight: 600, whiteSpace: "nowrap" },
  td: { padding: "0.75rem", fontSize: "0.875rem", verticalAlign: "top" },
  first: { color: "#1a1a1a", fontWeight: 600 },
  muted: { color: "#5c5c5c", whiteSpace: "nowrap" },
  num: { textAlign: "right", whiteSpace: "nowrap" },
  empty: { textAlign: "center", padding: "3rem", color: "#5c5c5c" },
  del: { padding: "0.3rem 0.6rem", border: "1px solid #fecaca", background: "#fff", color: "#dc2626",
         borderRadius: 6, fontSize: "0.8rem", cursor: "pointer" },
  action: { padding: "0.3rem 0.6rem", border: "1px solid #d4cec3", background: "#fff", color: "#1a1a1a",
            borderRadius: 6, fontSize: "0.8rem", cursor: "pointer" },
}

/** A header cell; with onSort it shows "↕" and turns orange while it sorts. */
export function Th({ children, active, dir, onSort, style }) {
  return (
    <th onClick={onSort}
        style={{ ...L.th, ...(onSort ? { cursor: "pointer", userSelect: "none" } : {}),
                 ...(active ? { color: "#f97316" } : {}), ...style }}>
      {children}{onSort && <span style={{ marginLeft: 4 }}>{active ? (dir === "desc" ? "↓" : "↑") : "↕"}</span>}
    </th>
  )
}

/** A body row that highlights on hover and opens on click. */
export function Row({ children, onClick, style }) {
  const [hover, setHover] = useState(false)
  return (
    <tr onClick={onClick} onMouseEnter={() => setHover(true)} onMouseLeave={() => setHover(false)}
        style={{ borderBottom: "1px solid #f5f3ef", cursor: onClick ? "pointer" : "default",
                 background: hover ? "#fdf4e7" : "transparent", ...style }}>
      {children}
    </tr>
  )
}

/** "Page X of Y · N noun" with ← Prev / Next →, and an optional page-size select. */
export function Pager({ page, pages, total, noun, onPage, pageSize, onPageSize, sizes = [25, 50, 100] }) {
  const btn = (disabled) => ({ padding: "0.4rem 0.8rem", border: "1px solid #d4cec3", borderRadius: 6, background: "#fff",
                               cursor: disabled ? "default" : "pointer", opacity: disabled ? 0.4 : 1, fontSize: "0.875rem" })
  const last = Math.max(1, pages)
  return (
    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: "1rem",
                  fontSize: "0.875rem", color: "#5c5c5c", flexWrap: "wrap", gap: "0.75rem" }}>
      <span>Page {page} of {last} · {Number(total || 0).toLocaleString("en-IN")} {noun}</span>
      <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
        {onPageSize && (
          <select value={pageSize} onChange={(e) => onPageSize(parseInt(e.target.value, 10))} style={L.select} aria-label="Rows per page">
            {sizes.map((s) => <option key={s} value={s}>{s} per page</option>)}
          </select>
        )}
        <button style={btn(page <= 1)} disabled={page <= 1} onClick={() => onPage(page - 1)}>← Prev</button>
        <button style={btn(page >= last)} disabled={page >= last} onClick={() => onPage(page + 1)}>Next →</button>
      </div>
    </div>
  )
}
