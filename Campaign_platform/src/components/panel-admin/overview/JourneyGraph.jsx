import { useState } from "react"
import { colors, control } from "../tokens"
import { Segmented } from "../ui"
import { Section, Note } from "./parts"
import { fmt } from "./report"
import { ADS, EVERYONE, MIN_SAMPLE, completedBridge, graphSteps, sources } from "./overviewMath"

const FILL = "#e8910a"
const PALE = "#f3d9ad"
const PLOT = 220
const GUTTER = "7.5rem"
const TICKS = [100, 75, 50, 25, 0]
const VIEWS = [{ key: "step", label: "% of step before" }, { key: "start", label: "% of landed" }]
const money = (n) => (n == null ? "—" : `₹${n < 10 ? n.toFixed(1) : Math.round(n).toLocaleString("en-IN")}`)
const share = (v) => (v == null ? "—" : `${v > 0 && v < 10 ? v.toFixed(1) : Math.round(v)}%`)

/**
 * The whole path in one graph: share of people on the y axis, steps on the x axis,
 * and under each step how many got there and what each of them cost in ads.
 */
export default function JourneyGraph({ journey, starts, days }) {
  const [view, setView] = useState("step")
  const [source, setSource] = useState(ADS)
  return (
    <Section id="journey" title="From ad click to completed survey" question="Where do people drop off, and what does each step cost?" reports={[journey]}>
      {() => {
        const options = sources(journey.data)
        const picked = options.some((o) => o.key === source) ? source : options[0].key
        const steps = graphSteps(journey.data, picked, view)
        const paid = picked !== EVERYONE
        const bridge = days ? completedBridge(journey.data, starts.data?.completed) : null
        const cols = { display: "grid", gridTemplateColumns: `${GUTTER} repeat(${steps.length}, minmax(0, 1fr))`, minWidth: 120 + steps.length * 84 }
        const label = { fontSize: "0.75rem", color: colors.muted, alignSelf: "center" }
        const cell = { textAlign: "center", fontVariantNumeric: "tabular-nums", padding: "0.3rem 0.2rem" }
        return (
          <>
            <div style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem", alignItems: "center", marginBottom: "1.25rem" }}>
              <Segmented label="Percentage" options={VIEWS} value={view} onChange={setView} />
              <select aria-label="Source" value={picked} onChange={(e) => setSource(e.target.value)} style={{ ...control, minWidth: 170 }}>
                {options.map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}
              </select>
            </div>
            <div style={{ overflowX: "auto" }}>
              <div role="table" aria-label="Journey from ad click to completed survey">
                <div role="row" style={{ ...cols, position: "relative" }}>
                  <div aria-hidden="true" style={{ position: "relative", height: PLOT, marginTop: 26 }}>
                    {TICKS.map((t) => (
                      <span key={t} style={{ position: "absolute", right: 12, bottom: `${t}%`, transform: "translateY(50%)", fontSize: "0.75rem", color: colors.muted, fontVariantNumeric: "tabular-nums" }}>{`${t}%`}</span>
                    ))}
                  </div>
                  <div aria-hidden="true" style={{ position: "absolute", left: GUTTER, right: 0, bottom: 0, height: PLOT }}>
                    {TICKS.map((t) => <span key={t} style={{ position: "absolute", left: 0, right: 0, bottom: `${t}%`, borderTop: `1px solid ${t ? "#f1ede5" : "#d4cec3"}` }} />)}
                  </div>
                  {steps.map((s) => (
                    <div key={s.key} role="cell" data-share={s.key} style={{ position: "relative", height: PLOT + 26, display: "flex", flexDirection: "column", justifyContent: "flex-end", alignItems: "center" }}>
                      <span style={{ marginBottom: 4, padding: "0 4px", background: "#fff", lineHeight: 1.2, fontSize: "0.85rem", fontWeight: 600, color: s.worst ? colors.bad : s.lowBase ? colors.muted : colors.text, fontVariantNumeric: "tabular-nums" }}>{s.key === "adClicks" ? <span style={{ fontSize: "0.75rem", fontWeight: 400, color: colors.muted }}>counted by the platform</span> : share(s.share)}</span>
                      {s.share > 0 && <span data-bar style={{ width: "min(44px, 60%)", height: `${(Math.min(s.share, 100) / 100) * PLOT}px`, minHeight: 2, borderRadius: "4px 4px 0 0", background: s.lowBase ? PALE : FILL }} />}
                    </div>
                  ))}
                </div>
                <div role="row" style={{ ...cols, paddingTop: "0.5rem" }}>
                  <span />
                  {steps.map((s) => <span key={s.key} role="columnheader" style={{ ...cell, fontSize: "0.8rem", lineHeight: 1.25, color: colors.text }}>{s.label}</span>)}
                </div>
                <div role="row" style={cols}>
                  <span role="rowheader" style={label}>Count</span>
                  {steps.map((s) => <span key={s.key} role="cell" data-count={s.key} style={{ ...cell, fontSize: "0.9rem", color: colors.muted }}>{fmt(s.count)}</span>)}
                </div>
                {paid && (
                  <div role="row" style={{ ...cols, borderTop: "1px solid #f1ede5", marginTop: "0.25rem" }}>
                    <span role="rowheader" style={label}>Cost per person reaching this step</span>
                    {steps.map((s) => (
                      <span key={s.key} role="cell" data-cost={s.key} style={{ ...cell, fontSize: "0.95rem", fontWeight: s.lowSample ? 400 : 700, color: s.lowSample ? colors.muted : colors.text }}>
                        {money(s.cost)}
                        {s.lowSample && <span style={{ display: "block", fontSize: "0.75rem" }}>low sample</span>}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>
            <Note>
              {paid
                ? `Counts only people who came from an ad${days ? ` in the last ${days} days` : ""}. Ad clicks are the platform's own count, so they are not compared with landings: some ads open a survey first, and one person can click twice. Low sample means fewer than ${MIN_SAMPLE} people.`
                : "Cost is not shown for all sources, because many of these people did not come from ads."}
              {bridge && ` ${bridge}`}
            </Note>
          </>
        )
      }}
    </Section>
  )
}
