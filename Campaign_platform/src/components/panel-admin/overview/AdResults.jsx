import { tableQuiet, thQuiet, td, colors } from "../tokens"
import { Section, Note } from "./parts"
import { fmt, inr, day } from "./report"
import { adRows, adTotals, stageCount, VERIFIED } from "./overviewMath"

const right = { ...td, textAlign: "right", whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }
const HEADS = ["Clicks", "Spend", "Sign-ups", "Per sign-up", "Verified", "Per verified"]

/** What each ad platform cost, next to the sign-ups and verified members it brought. */
export default function AdResults({ journey }) {
  return (
    <Section id="ads" title="Ad results" question="Which platforms bring good members at a fair cost?" reports={[journey]}>
      {() => {
        const j = journey.data
        const ads = adRows(j)
        const total = adTotals(ads)
        const loaded = ads.filter((a) => a.importedAt).map((a) => `${a.name} ${day(a.importedAt)}`).join(", ")
        const signedUp = stageCount(j, "signup")
        return (
          <div data-testid="ad-results">
            {!ads.length && <p style={{ margin: 0, fontSize: "0.875rem", color: colors.muted }}>No ad platform data for this time frame.</p>}
            {ads.length > 0 && (
              <>
                <div style={{ overflowX: "auto" }}>
                  <table style={{ ...tableQuiet, minWidth: 560 }}>
                    <thead>
                      <tr>
                        <th scope="col" style={thQuiet}>Platform</th>
                        {HEADS.map((h) => <th key={h} scope="col" style={{ ...thQuiet, textAlign: "right" }}>{h}</th>)}
                      </tr>
                    </thead>
                    <tbody>
                      {ads.map((r) => <AdLine key={r.name} r={r} />)}
                      {ads.length > 1 && <AdLine r={total} bold />}
                      <tr data-ad="other">
                        <td style={{ ...td, color: colors.muted, borderBottom: "none" }}>Other sources</td>
                        {[null, null, signedUp - total.signups, null, stageCount(j, VERIFIED) - total.verified, null].map((n, i) => (
                          <td key={HEADS[i]} style={{ ...right, color: colors.muted, borderBottom: "none" }}>{n == null ? "" : fmt(n)}</td>
                        ))}
                      </tr>
                    </tbody>
                  </table>
                </div>
                <Note>{`Clicks and spend come from the ad platforms${loaded ? ` (last loaded: ${loaded})` : ""}. Sign-ups count only people who came from an ad; everyone else is in Other sources. Verified means email and membership are confirmed.`}</Note>
              </>
            )}
          </div>
        )
      }}
    </Section>
  )
}

function AdLine({ r, bold = false }) {
  const cell = { ...right, fontWeight: bold ? 700 : 400 }
  const ctr = r.ctr == null ? null : `${r.ctr.toFixed(2)}% clicked`
  return (
    <tr data-ad={r.name}>
      <td style={td}>
        <div style={{ fontWeight: bold ? 700 : 600 }}>{r.name}</div>
        <div style={{ fontSize: "0.75rem", color: colors.muted }}>{r.impressions ? [`${fmt(r.impressions)} impressions`, ctr, r.dataTo && `last ad ${day(r.dataTo)}`].filter(Boolean).join(" · ") : "no ads in this period"}</div>
      </td>
      <td style={cell}>{fmt(r.clicks)}</td>
      <td style={cell}>{inr(r.spendInr)}</td>
      <td style={cell}>{fmt(r.signups)}</td>
      <td style={cell}>{inr(r.perSignup)}</td>
      <td style={cell}>{fmt(r.verified)}</td>
      <td style={cell}>{inr(r.perVerified)}</td>
    </tr>
  )
}
