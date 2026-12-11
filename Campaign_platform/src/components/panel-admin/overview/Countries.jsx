import { useState } from "react"
import { tableQuiet, thQuiet, td, colors, countryName } from "../tokens"
import { Section } from "./parts"
import { fmt } from "./report"
import { countryRows } from "./overviewMath"

const SHOWN = 8
const right = { ...td, textAlign: "right", whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }
const bold = { fontWeight: 700, borderBottom: "none" }

/** everyone: the overview of all members; joined: the same for members who joined in the time frame. */
export default function Countries({ everyone, joined, days }) {
  const [all, setAll] = useState(false)
  return (
    <Section id="countries" title="Panelists by country" question="Where are our members?" reports={days ? [everyone, joined] : [everyone]}>
      {() => {
        const rows = countryRows(everyone.data.countries, days ? joined.data.countries : null)
        const folds = rows.length > SHOWN + 1
        const sum = (k) => rows.reduce((n, r) => n + r[k], 0)
        const total = sum("all")
        const share = (n) => (total ? `${((n / total) * 100).toFixed(n && n / total < 0.1 ? 1 : 0)}%` : "—")
        const heads = [...(days ? ["New"] : []), "Panelists", "Share"]
        return (
          <>
            <table style={tableQuiet}>
              <thead>
                <tr>
                  <th scope="col" style={thQuiet}>Country</th>
                  {heads.map((h) => <th key={h} scope="col" style={{ ...thQuiet, textAlign: "right" }}>{h}</th>)}
                </tr>
              </thead>
              <tbody>
                {(folds && !all ? rows.slice(0, SHOWN) : rows).map((r) => (
                  <tr key={r.code || "unknown"} data-country={r.code || "unknown"}>
                    <td style={td}>{r.code ? countryName(r.code) || r.name : "Unknown"}</td>
                    {days > 0 && <td style={{ ...right, color: r.recent ? colors.text : colors.muted }}>{fmt(r.recent)}</td>}
                    <td style={{ ...right, fontWeight: 600 }}>{fmt(r.all)}</td>
                    <td style={{ ...right, color: colors.muted }}>{share(r.all)}</td>
                  </tr>
                ))}
              </tbody>
              <tfoot>
                <tr data-country="total">
                  <td style={{ ...td, ...bold }}>Total</td>
                  {days > 0 && <td style={{ ...right, ...bold }}>{fmt(sum("recent"))}</td>}
                  <td style={{ ...right, ...bold }}>{fmt(total)}</td>
                  <td style={{ ...right, ...bold }} />
                </tr>
              </tfoot>
            </table>
            {folds && (
              <button type="button" aria-expanded={all} onClick={() => setAll((v) => !v)}
                style={{ marginTop: "0.5rem", padding: "0.4rem 0.6rem", border: "none", background: "none", color: colors.accent, fontFamily: "inherit", fontSize: "0.85rem", fontWeight: 600, cursor: "pointer" }}>
                {all ? "Show fewer" : `Show all ${rows.length} countries`}
              </button>
            )}
          </>
        )
      }}
    </Section>
  )
}
