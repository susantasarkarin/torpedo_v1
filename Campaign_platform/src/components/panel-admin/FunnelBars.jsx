import { colors } from "./tokens"

const FILL = "#e8910a"
const TRACK = "#f7f4ee"
const num = { textAlign: "right", whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }
const fmt = (n) => (typeof n === "number" ? n.toLocaleString("en-IN") : "—")

/**
 * Steps of a funnel as slim horizontal bars on one shared scale, every value written out.
 * rows: { key, label, count, note, strong, gap } - note is the last column, strong marks it
 * as the one to look at, gap adds space above to group related steps.
 */
export default function FunnelBars({ rows, label, valueHead, noteHead, rowAttr = "data-step" }) {
  const max = Math.max(...rows.map((r) => r.count || 0), 1)
  const grid = { display: "grid", gridTemplateColumns: "minmax(112px, 10.5rem) minmax(24px, 1fr) 3.75rem 5.5rem", columnGap: "0.75rem", alignItems: "center" }
  const head = { ...num, fontSize: "0.75rem", color: colors.muted, whiteSpace: "normal", lineHeight: 1.25 }
  return (
    <div role="table" aria-label={label}>
      <div role="row" style={{ ...grid, alignItems: "end", marginBottom: "0.35rem" }}>
        <span role="columnheader" style={{ ...head, textAlign: "left" }}>Step</span>
        <span role="presentation" />
        <span role="columnheader" style={head}>{valueHead}</span>
        <span role="columnheader" style={head}>{noteHead}</span>
      </div>
      {rows.map((r) => (
        <div key={r.key} role="row" {...{ [rowAttr]: r.key }} style={{ ...grid, minHeight: "2rem", marginTop: r.gap ? "0.75rem" : 0 }}>
          <span role="rowheader" style={{ fontSize: "0.875rem", color: colors.text, lineHeight: 1.25 }}>{r.label}</span>
          <span role="presentation" style={{ height: 10, borderRadius: "0 4px 4px 0", background: TRACK }}>
            {r.count > 0 && (
              <span data-bar style={{ display: "block", height: "100%", minWidth: 3, width: `${(r.count / max) * 100}%`, borderRadius: "0 4px 4px 0", background: FILL }} />
            )}
          </span>
          <span role="cell" style={{ ...num, fontSize: "0.9rem", fontWeight: 600, color: colors.text }}>{fmt(r.count)}</span>
          <span role="cell" style={{ ...num, fontSize: "0.85rem", fontWeight: r.strong ? 600 : 400, color: r.strong ? colors.bad : colors.muted }}>{r.note}</span>
        </div>
      ))}
    </div>
  )
}
