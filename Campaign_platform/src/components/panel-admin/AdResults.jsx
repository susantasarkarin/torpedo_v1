import { th, td, colors } from "./tokens"
import { adTotals } from "./journeyMath"

const fmt = (n) => (typeof n === "number" ? Math.round(n).toLocaleString("en-IN") : "—")
const inr = (n) => (typeof n === "number" ? `₹${Math.round(n).toLocaleString("en-IN")}` : "—")
const pct = (n) => (typeof n === "number" ? `${n.toFixed(2)}%` : "—")
const day = (iso) => {
  const d = new Date(`${iso}T00:00:00`)
  return Number.isNaN(d.getTime()) ? "—" : d.toLocaleDateString("en-IN", { day: "numeric", month: "short" })
}
const right = { ...td, textAlign: "right", whiteSpace: "nowrap" }

/** What the ad platforms report for the chosen time frame, next to the sign-ups they brought. */
export default function AdResults({ rows, importedAt }) {
  if (!rows.length) return <p style={{ margin: "0.9rem 0 0", fontSize: "0.8rem", color: colors.muted }}>No ad platform data for this time frame.</p>
  const total = adTotals(rows)
  const line = (r, last) => (
    <tr key={r.name} data-ad={r.name} style={last ? { fontWeight: 700 } : undefined}>
      <td style={{ ...td, fontWeight: 600 }}>{r.name}</td>
      <td style={right}>{fmt(r.impressions)}</td>
      <td style={right}>{fmt(r.clicks)}</td>
      <td style={right}>{pct(r.ctr)}</td>
      <td style={right}>{inr(r.spendInr)}</td>
      <td style={right}>{fmt(r.signups)}</td>
      <td style={right}>{inr(r.costPerSignup)}</td>
      <td style={{ ...right, color: colors.muted }}>{r.dataTo ? day(r.dataTo) : ""}</td>
    </tr>
  )
  return (
    <div style={{ marginTop: "1rem" }} data-testid="ad-results">
      <h3 style={{ margin: "0 0 0.4rem", fontSize: "0.875rem", color: colors.text }}>Ad platforms</h3>
      <div style={{ overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 640 }}>
          <thead>
            <tr>
              <th scope="col" style={th}>Platform</th>
              {["Impressions", "Ad clicks", "Click rate", "Spend", "Sign-ups", "Cost per sign-up", "Last ad day"].map((h) => (
                <th key={h} scope="col" style={{ ...th, textAlign: "right" }}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => line(r, false))}
            {rows.length > 1 && line(total, true)}
          </tbody>
        </table>
      </div>
      <p style={{ margin: "0.5rem 0 0", fontSize: "0.75rem", color: colors.muted }}>
        {`Impressions, clicks and spend come from the ad platforms${importedAt ? `, last loaded ${day(importedAt.slice(0, 10))}` : ""}. Some ads open a survey first, so not every click lands on the Panel. Sign-ups include unpaid visits from the same platform.`}
      </p>
    </div>
  )
}
