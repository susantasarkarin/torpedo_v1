import { useState } from "react"
import { colors, control } from "../tokens"
import { Segmented } from "../ui"
import { Section, Note } from "./parts"
import { fmt } from "./report"
import { ADS, EVERYONE, MIN_SAMPLE, comparedWith, completedBridge, graphScale, graphSteps, sources } from "./overviewMath"

const LINE = "#e8890b"
const PLOT = 260
const HEAD = 34   // room above the plot for the label of the highest point
const GUTTER = "7.5rem"
const money = (n) => (n == null ? "—" : `₹${n < 10 ? n.toFixed(1) : Math.round(n).toLocaleString("en-IN")}`)
// Small shares keep two digits: 0.063%, 0.0018%.
const share = (v) => (v == null ? "—" : `${v === 0 || v >= 10 ? Math.round(v) : v >= 1 ? v.toFixed(1) : Number(v.toPrecision(2))}%`)

/** A number, highlighted when it differs from the comparison with over 90% confidence. */
function Marked({ differs, from, children }) {
  if (!differs) return children
  const title = from ? `${differs === "higher" ? "Higher" : "Lower"} than ${from}, with more than 90% confidence` : undefined
  return (
    <mark data-differs={differs} title={title} style={{ padding: "1px 5px", borderRadius: 4, background: "#ffe9a8", color: "inherit", whiteSpace: "nowrap" }}>
      {children}
      {from && <span role="img" aria-label={`, ${title}`} style={{ marginLeft: 3, fontSize: "0.65em", verticalAlign: "0.15em" }}>{differs === "higher" ? "▲" : "▼"}</span>}
    </mark>
  )
}

/**
 * The whole path in one graph: share of people on the y axis, steps on the x axis,
 * and under each step how many got there and what each of them cost in ads.
 */
export default function JourneyGraph({ journey, starts, days }) {
  const [view, setView] = useState("start")
  const [source, setSource] = useState(ADS)
  return (
    <Section id="journey" title="From ad impression to completed survey" question="Where do people drop off, and what does each step cost?" reports={[journey]}>
      {() => {
        const options = sources(journey.data)
        const picked = options.some((o) => o.key === source) ? source : options[0].key
        const steps = graphSteps(journey.data, picked, view)
        const paid = picked !== EVERYONE
        const scale = graphScale(steps, view)
        const views = [{ key: "start", label: paid ? "% of impressions" : "% of landed" }, { key: "step", label: "% of step before" }]
        const points = steps.map((s, i) => ({ ...s, x: ((i + 0.5) / steps.length) * 100, y: scale.at(s.share) * 100 }))
        const drawn = points.filter((p) => p.share != null)
        const bridge = days ? completedBridge(journey.data, starts.data?.completed) : null
        const others = comparedWith(journey.data, picked, view)
        const cols = { display: "grid", gridTemplateColumns: `${GUTTER} repeat(${steps.length}, minmax(0, 1fr))`, minWidth: 120 + steps.length * 84 }
        const label = { fontSize: "0.75rem", color: colors.muted, alignSelf: "center" }
        const cell = { textAlign: "center", fontVariantNumeric: "tabular-nums", padding: "0.3rem 0.2rem" }
        return (
          <>
            <div style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem", alignItems: "center", marginBottom: "1.25rem" }}>
              <Segmented label="Percentage" options={views} value={view} onChange={setView} />
              <select aria-label="Source" value={picked} onChange={(e) => setSource(e.target.value)} style={{ ...control, minWidth: 170 }}>
                {options.map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}
              </select>
            </div>
            <div style={{ overflowX: "auto" }}>
              <div role="table" aria-label="Journey from ad impression to completed survey">
                <div role="row" style={{ ...cols, position: "relative" }}>
                  <div aria-hidden="true" style={{ position: "relative", height: PLOT, marginTop: HEAD }}>
                    {scale.ticks.map((v) => (
                      <span key={v} style={{ position: "absolute", right: 12, bottom: `${scale.at(v) * 100}%`, transform: "translateY(50%)", fontSize: "0.75rem", color: colors.muted, fontVariantNumeric: "tabular-nums" }}>{`${Number(v.toPrecision(3))}%`}</span>
                    ))}
                  </div>
                  <div aria-hidden="true" style={{ position: "absolute", left: GUTTER, right: 0, bottom: 0, height: PLOT }}>
                    {scale.ticks.map((v, i) => <span key={v} style={{ position: "absolute", left: 0, right: 0, bottom: `${scale.at(v) * 100}%`, borderTop: `1px solid ${i === scale.ticks.length - 1 ? "#d4cec3" : "#f1ede5"}` }} />)}
                    <svg viewBox="0 0 100 100" preserveAspectRatio="none" style={{ position: "absolute", inset: 0, width: "100%", height: "100%", overflow: "visible" }}>
                      <polyline data-line fill="none" stroke={LINE} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke"
                        points={drawn.map((p) => `${p.x},${100 - p.y}`).join(" ")} />
                    </svg>
                  </div>
                  {points.map((s) => (
                    <div key={s.key} role="cell" data-share={s.key} title={`${s.label}: ${fmt(s.count)}`} style={{ position: "relative", height: PLOT + HEAD }}>
                      {s.share != null && (
                        <span data-point aria-hidden="true" style={{ position: "absolute", left: "50%", bottom: `${(s.y / 100) * PLOT}px`, width: 10, height: 10, boxSizing: "content-box", borderRadius: "50%", border: "2px solid #fff", background: s.lowBase ? "#f3d9ad" : LINE, transform: "translate(-50%, 50%)" }} />
                      )}
                      <span style={{ position: "absolute", left: "50%", bottom: `${(s.y / 100) * PLOT + 11}px`, transform: "translateX(-50%)", padding: "0 3px", borderRadius: 4, background: "#fff", lineHeight: 1.2, fontSize: "0.85rem", fontWeight: 600, whiteSpace: "nowrap", color: s.worst ? colors.bad : s.lowBase ? colors.muted : colors.text, fontVariantNumeric: "tabular-nums" }}>
                        <Marked differs={s.shareSig} from={others}>{share(s.share)}</Marked>
                      </span>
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
                        <Marked differs={s.costSig} from={others}>{money(s.cost)}</Marked>
                        {s.key === "impressions" && s.cost != null && <span style={{ display: "block", fontSize: "0.75rem", fontWeight: 400, color: colors.muted }}>per 1,000</span>}
                        {s.lowSample && <span style={{ display: "block", fontSize: "0.75rem" }}>low sample</span>}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>
            {others && steps.some((s) => s.shareSig || s.costSig) && (
              <p style={{ margin: "0.9rem 0 0", fontSize: "0.8rem", lineHeight: 1.6, color: colors.text }}>
                <Marked differs="higher">Highlighted</Marked>
                {` numbers are higher (▲) or lower (▼) than ${others}, with more than 90% confidence.`}
              </p>
            )}
            <Note>
              {paid && !steps[0].count && "No ads were shown in this period. "}
              {view === "start" && "Each line of the scale is ten times smaller than the one above it. "}
              {paid
                ? `Impressions and ad clicks are the platform's own counts; from Landed on, we count people who came from an ad${days ? ` in the last ${days} days` : ""}. More people can land than clicked, because the two are counted differently. Low sample means fewer than ${MIN_SAMPLE} people.`
                : "Cost is not shown for all sources, because many of these people did not come from ads."}
              {bridge && ` ${bridge}`}
            </Note>
          </>
        )
      }}
    </Section>
  )
}
