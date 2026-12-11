import { tableQuiet, thQuiet as th, td, colors } from "./tokens"
import { adTotals } from "./journeyMath"

const fmt = (n) => (typeof n === "number" ? Math.round(n).toLocaleString("en-IN") : "—")
const inr = (n) => (typeof n === "number" ? `₹${Math.round(n).toLocaleString("en-IN")}` : "—")
const pct = (n) => (typeof n === "number" ? `${n.toFixed(2)}%` : "—")
const day = (iso) => {
  const d = new Date(`${iso}T00:00:00`)
  return Number.isNaN(d.getTime()) ? "—" : d.toLocaleDateString("en-IN", { day: "numeric", month: "short" })
}
const right = { ...td, textAlign: "right", whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }

/** What the ad platforms report for the chosen time frame, next to the sign-ups they brought. */
export default function AdResults({ rows, importedAt }) {
  return (
    <section data-testid="ad-results" aria-label="Ad results">
      <h3 style={{ margin: "0 0 0.75rem", fontSize: "0.9rem", fontWeight: 600, color: colors.text }}>Ad results</h3>
      {!rows.length && <p style={{ margin: 0, fontSize: "0.85rem", color: colors.muted }}>No ad platform data for this time frame.</p>}
      {rows.length === 1 && <OnePlatform r={rows[0]} />}
      {rows.length > 1 && <Platforms rows={rows} />}
      {rows.length > 0 && (
        <p style={{ margin: "0.9rem 0 0", fontSize: "0.75rem", lineHeight: 1.5, color: colors.muted }}>
          {`Reported by the ad platforms${importedAt ? `, loaded ${day(importedAt.slice(0, 10))}` : ""}. Some ads open a survey first, so not every click reaches the Panel. Sign-ups include unpaid visits.`}
        </p>
      )}
    </section>
  )
}

// A single platform reads better as figures than as a one-row table.
function OnePlatform({ r }) {
  const main = [["Spend", inr(r.spendInr)], ["Cost per sign-up", inr(r.costPerSignup)]]
  const rest = [["Impressions", fmt(r.impressions)], ["Ad clicks", fmt(r.clicks)], ["Click rate", pct(r.ctr)], ["Sign-ups", fmt(r.signups)], ["Last ad day", r.dataTo ? day(r.dataTo) : "—"]]
  return (
    <div data-ad={r.name} style={{ maxWidth: "30rem" }}>
      <dl style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "1rem", margin: "0 0 0.75rem" }}>
        {main.map(([k, v]) => (
          <div key={k}>
            <dt style={{ fontSize: "0.8rem", color: colors.muted }}>{k}</dt>
            <dd style={{ margin: "0.15rem 0 0", fontSize: "1.6rem", fontWeight: 700, color: colors.text }}>{v}</dd>
          </div>
        ))}
      </dl>
      <dl style={{ margin: 0 }}>
        {rest.map(([k, v]) => (
          <div key={k} style={{ display: "flex", justifyContent: "space-between", gap: "1rem", padding: "0.5rem 0", borderTop: "1px solid #f5f3ef", fontSize: "0.875rem" }}>
            <dt style={{ color: colors.muted }}>{k}</dt>
            <dd style={{ margin: 0, fontWeight: 600, color: colors.text, fontVariantNumeric: "tabular-nums" }}>{v}</dd>
          </div>
        ))}
      </dl>
    </div>
  )
}

function Platforms({ rows }) {
  const line = (r, total) => {
    const cell = { ...right, ...(total ? { fontWeight: 700, borderBottom: "none" } : {}) }
    const detail = [`${fmt(r.impressions)} impressions`, `${pct(r.ctr)} clicked`, r.dataTo && `last ad ${day(r.dataTo)}`].filter(Boolean).join(" · ")
    return (
      <tr key={r.name} data-ad={r.name}>
        <td style={{ ...td, ...(total ? { borderBottom: "none" } : {}) }}>
          <div style={{ fontWeight: total ? 700 : 600 }}>{r.name}</div>
          <div style={{ fontSize: "0.75rem", color: colors.muted }}>{detail}</div>
        </td>
        <td style={cell}>{fmt(r.clicks)}</td>
        <td style={cell}>{inr(r.spendInr)}</td>
        <td style={cell}>{fmt(r.signups)}</td>
        <td style={cell}>{inr(r.costPerSignup)}</td>
      </tr>
    )
  }
  return (
    <div style={{ overflowX: "auto" }}>
      <table style={{ ...tableQuiet, minWidth: 480 }}>
        <thead>
          <tr>
            <th scope="col" style={th}>Platform</th>
            {["Clicks", "Spend", "Sign-ups", "Per sign-up"].map((h) => <th key={h} scope="col" style={{ ...th, textAlign: "right" }}>{h}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => line(r, false))}
          {line(adTotals(rows), true)}
        </tbody>
      </table>
    </div>
  )
}
