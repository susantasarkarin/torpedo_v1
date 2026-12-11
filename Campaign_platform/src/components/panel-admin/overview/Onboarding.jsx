import FunnelBars from "../FunnelBars"
import { Section, Note } from "./parts"
import { keptRows, stageCount } from "./overviewMath"

const STEPS = [["signup", "Signed up"], ["verified", "Email verified"], ["membership", "Membership confirmed"], ["quickDone", "Quick start done"]]

export default function Onboarding({ journey, days }) {
  return (
    <Section id="onboarding" title="Onboarding" question="Do new members get set up?" reports={[journey]}>
      {() => (
        <>
          <FunnelBars label="Onboarding funnel" valueHead="Members" noteHead="Kept"
            rows={keptRows(STEPS.map(([key, label]) => ({ key, label, count: stageCount(journey.data, key) })))} />
          <Note>{days ? `Follows the members who joined in the last ${days} days.` : "Follows every member since the Panel opened."}</Note>
        </>
      )}
    </Section>
  )
}
