import { colors } from "./tokens"

const FILL = "#e8910a"
const TRACK = "#f7f4ee"
const num = { textAlign: "right", whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }
const fmt = (n) => (typeof n === "number" ? n.toLocaleString("en-IN") : "—")

/**
 * Counts as slim horizontal bars on one shared scale, every value written out.
 * rows: { key, label, hint, count, extra, note, strong }. `extra` is an optional second
 * count (shown when extraHead is set), `note` the last column, `strong` marks the row to look at.
 */
export default function FunnelBars({ rows, label, firstHead = "Step", valueHead, extraHead, noteHead }) {
  const max = Math.max(...rows.map((r) => r.count || 0), 1)
  const grid = {
    display: "grid", alignItems: "center", columnGap: "0.75rem",
    gridTemplateColumns: `minmax(104px, 10rem) minmax(24px, 1fr) 3.75rem ${extraHead ? "3.75rem " : ""}4.25rem`,
  }
  const head = { ...num, fontSize: "0.75rem", color: colors.muted, whiteSpace: "normal", lineHeight: 1.25 }
  return (
    <div role="table" aria-label={label}>
      <div role="row" style={{ ...grid, alignItems: "end", marginBottom: "0.35rem" }}>
        <span role="columnheader" style={{ ...head, textAlign: "left" }}>{firstHead}</span>
        <span role="presentation" />
        <span role="columnheader" style={head}>{valueHead}</span>
        {extraHead && <span role="columnheader" style={head}>{extraHead}</span>}
        <span role="columnheader" style={head}>{noteHead}</span>
      </div>
      {rows.map((r) => (
        <div key={r.key} role="row" data-step={r.key} style={{ ...grid, minHeight: "2.1rem" }}>
          <span role="rowheader" style={{ fontSize: "0.875rem", color: colors.text, lineHeight: 1.25, padding: "0.2rem 0" }}>
            {r.label}
            {r.hint && <span style={{ display: "block", fontSize: "0.75rem", color: colors.muted }}>{r.hint}</span>}
          </span>
          <span role="presentation" style={{ height: 10, borderRadius: "0 4px 4px 0", background: TRACK }}>
            {r.count > 0 && (
              <span data-bar style={{ display: "block", height: "100%", minWidth: 3, width: `${(r.count / max) * 100}%`, borderRadius: "0 4px 4px 0", background: FILL }} />
            )}
          </span>
          <span role="cell" style={{ ...num, fontSize: "0.9rem", fontWeight: 600, color: colors.text }}>{fmt(r.count)}</span>
          {extraHead && <span role="cell" style={{ ...num, fontSize: "0.85rem", color: colors.muted }}>{r.extra == null ? "" : fmt(r.extra)}</span>}
          <span role="cell" style={{ ...num, fontSize: "0.85rem", fontWeight: r.strong ? 600 : 400, color: r.strong ? colors.bad : colors.muted }}>{r.note}</span>
        </div>
      ))}
    </div>
  )
}
