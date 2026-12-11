import FunnelBars from "../FunnelBars"
import { tableQuiet, thQuiet, td, colors } from "../tokens"
import { Section, SubHead, Note } from "./parts"
import { fmt, inr, day } from "./report"
import { adRows, adTotals, keptRows, stageCount } from "./overviewMath"

const right = { ...td, textAlign: "right", whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }
const HEADS = ["Clicks", "Spend", "Sign-ups", "Per sign-up", "Verified", "Per verified"]

export default function Acquisition({ journey }) {
  return (
    <Section id="acquisition" title="Acquisition" question="Are ads bringing good members at a fair cost?" reports={[journey]}>
      {() => {
        const j = journey.data
        const ads = adRows(j)
        const total = adTotals(ads)
        const signedUp = stageCount(j, "signup")
        const steps = [
          ...(ads.length ? [{ key: "adClicks", label: "Ad clicks", count: total.clicks }] : []),
          // Landings include unpaid visitors, so they are not a share of ad clicks.
          { key: "landed", label: "Landed", hint: "ads and all other visits", count: stageCount(j, "landed"), fresh: true },
          { key: "formStarted", label: "Started signup", count: stageCount(j, "formStarted") },
          { key: "signup", label: "Signed up", count: signedUp },
        ]
        return (
          <div style={{ display: "flex", flexWrap: "wrap", gap: "2rem 3rem" }}>
            <div style={{ flex: "1 1 min(100%, 340px)", minWidth: 0 }}>
              <FunnelBars label="Acquisition funnel" valueHead="Count" noteHead="Kept" rows={keptRows(steps)} />
            </div>
            <div data-testid="ad-results" style={{ flex: "2 1 min(100%, 620px)", minWidth: 0 }}>
              <SubHead>Ad results</SubHead>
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
                          {[null, null, signedUp - total.signups, null, stageCount(j, "verified") - total.verified, null].map((n, i) => (
                            <td key={HEADS[i]} style={{ ...right, color: colors.muted, borderBottom: "none" }}>{n == null ? "" : fmt(n)}</td>
                          ))}
                        </tr>
                      </tbody>
                    </table>
                  </div>
                  <Note>{`Clicks and spend come from the ad platforms${j.ads.importedAt ? `, loaded ${day(j.ads.importedAt)}` : ""}. Sign-ups include unpaid visits from the same platform. Verified means the email is confirmed.`}</Note>
                </>
              )}
            </div>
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
        <div style={{ fontSize: "0.75rem", color: colors.muted }}>{[`${fmt(r.impressions)} impressions`, ctr, r.dataTo && `last ad ${day(r.dataTo)}`].filter(Boolean).join(" · ")}</div>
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
