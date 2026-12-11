import { useState } from "react"
import { tableQuiet, thQuiet, td, colors, countryName } from "../tokens"
import { Section, Facts, Note } from "./parts"
import { columns, fmt, day } from "./report"
import { countryRows } from "./overviewMath"

const SHOWN = 8
const right = { ...td, textAlign: "right", fontVariantNumeric: "tabular-nums" }

/** everyone: the overview of all members; joined: the same for members who joined in the time frame. */
export default function Composition({ everyone, joined, starts, days }) {
  const reports = days ? [everyone, joined, starts] : [everyone, starts]
  return (
    <Section id="composition" title="Members and rewards" question="Who are our members, and are they redeeming?" reports={reports}>
      {() => {
        const pq = starts.data.profileQuestions
        return (
          <div style={columns(360)}>
            <Countries rows={countryRows(everyone.data.countries, days ? joined.data.countries : null)} recent={days > 0} />
            <div style={columns(220)}>
              <Facts title="Redeemed points" rows={[
                ...(days ? [["New members", joined.data.redeemed || 0]] : []),
                ["All members", everyone.data.redeemed || 0],
              ]} />
              <div>
                <Facts title="Profile questions before a survey" rows={[
                  ["Asked", pq.sectionAsked], ["Answered", pq.answered], ["Skipped", pq.skipped], ["Left", pq.left], ["Quick start asked first", pq.quickStartAsked],
                ]} />
                {!starts.data.tracked && <Note>{`Recorded from ${day(starts.data.trackedFrom)}.`}</Note>}
              </div>
            </div>
          </div>
        )
      }}
    </Section>
  )
}

function Countries({ rows, recent }) {
  const [all, setAll] = useState(false)
  const folds = rows.length > SHOWN + 1
  const sum = (k) => rows.reduce((n, r) => n + r[k], 0)
  const bold = { fontWeight: 700, borderBottom: "none" }
  return (
    <div>
      <table style={tableQuiet}>
        <thead>
          <tr>
            <th scope="col" style={thQuiet}>Country</th>
            {recent && <th scope="col" style={{ ...thQuiet, textAlign: "right" }}>New members</th>}
            <th scope="col" style={{ ...thQuiet, textAlign: "right" }}>All members</th>
          </tr>
        </thead>
        <tbody>
          {(folds && !all ? rows.slice(0, SHOWN) : rows).map((r) => (
            <tr key={r.code || "unknown"} data-country={r.code || "unknown"}>
              <td style={td}>{r.code ? countryName(r.code) || r.name : "Unknown"}</td>
              {recent && <td style={{ ...right, color: r.recent ? colors.text : colors.muted }}>{fmt(r.recent)}</td>}
              <td style={{ ...right, fontWeight: 600 }}>{fmt(r.all)}</td>
            </tr>
          ))}
        </tbody>
        <tfoot>
          <tr data-country="total">
            <td style={{ ...td, ...bold }}>Total</td>
            {recent && <td style={{ ...right, ...bold }}>{fmt(sum("recent"))}</td>}
            <td style={{ ...right, ...bold }}>{fmt(sum("all"))}</td>
          </tr>
        </tfoot>
      </table>
      {folds && (
        <button type="button" aria-expanded={all} onClick={() => setAll((v) => !v)}
          style={{ marginTop: "0.5rem", padding: "0.4rem 0.6rem", border: "none", background: "none", color: colors.accent, fontFamily: "inherit", fontSize: "0.85rem", fontWeight: 600, cursor: "pointer" }}>
          {all ? "Show fewer" : `Show all ${rows.length} countries`}
        </button>
      )}
    </div>
  )
}
