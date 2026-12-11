import { tableQuiet, thQuiet as th, td, colors } from "./tokens"

const fmt = (n) => (typeof n === "number" ? n.toLocaleString("en-IN") : "—")
const cell = { ...td, textAlign: "right", whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }

/** Platforms side by side: one column each, one row per step. */
export default function JourneyCompare({ stages, channels }) {
  return (
    <div style={{ overflowX: "auto" }} data-testid="journey-compare">
      <table style={{ ...tableQuiet, minWidth: 180 + channels.length * 96 }}>
        <thead>
          <tr>
            <th scope="col" style={th}>Step</th>
            {channels.map((c) => <th key={c.name} scope="col" style={{ ...th, textAlign: "right" }}>{c.name}</th>)}
          </tr>
        </thead>
        <tbody>
          {stages.map((s, i) => (
            <tr key={s.key} data-stage={s.key}>
              <td style={{ ...td, whiteSpace: "nowrap" }}>{s.label}</td>
              {channels.map((c) => {
                const n = c.counts?.[i] || 0
                return <td key={c.name} style={{ ...cell, fontWeight: n ? 600 : 400, color: n ? colors.text : colors.muted }}>{fmt(n)}</td>
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
