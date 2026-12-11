import FunnelBars from "../FunnelBars"
import { Section, Note } from "./parts"
import { fmt, day } from "./report"

// Where a survey start can end. The hint says what would fix the loss.
const ENDS = [
  { key: "complete", label: "Completed" },
  { key: "screened_out", label: "Screened out", hint: "profiling and survey matching" },
  { key: "quota_full", label: "Quota full", hint: "survey matching" },
  { key: "no_result", label: "No result", hint: "left the survey or still in it" },
  { key: "leftBeforeQuestionPage", label: "Left before the question page", hint: "page experience" },
  { key: "leftAtQuestionPage", label: "Left on the question page", hint: "page experience" },
]

/** How every survey start of every member in the time frame ended. */
export default function Outcomes({ starts }) {
  return (
    <Section id="outcomes" title="How survey starts ended" question="Why do members not complete surveys?" reports={[starts]}>
      {() => {
        const { steps, outcomes, beforeSurvey: before, tracked, trackedFrom } = starts.data
        if (!steps.some((s) => s.starts > 0)) return <p style={{ margin: 0, fontSize: "0.875rem" }}>No surveys started in this time frame.</p>
        const counts = { ...outcomes, ...(tracked ? before : {}) }
        const ends = ENDS.filter((e) => counts[e.key] != null).map((e) => ({ ...e, count: counts[e.key] }))
        const total = ends.reduce((n, e) => n + e.count, 0)
        const worst = Math.max(...ends.filter((e) => e.key !== "complete").map((e) => e.count))
        return (
          <>
            <FunnelBars label="Outcome of survey starts" firstHead="Outcome" valueHead="Surveys" noteHead="Share"
              rows={ends.map((e) => ({ ...e, note: total ? `${Math.round((e.count / total) * 100)}%` : "—", strong: e.key !== "complete" && e.count > 0 && e.count === worst }))} />
            {!tracked && (
              <Note>
                {`Clicks before the survey are recorded from ${day(trackedFrom)}, so this time frame leaves out starts that never reached a survey. Of ${fmt(before.clicks)} clicks since then, ${fmt(before.leftBeforeQuestionPage)} ended before the question page and ${fmt(before.leftAtQuestionPage)} on it. Choose 7 days to see them.`}
              </Note>
            )}
          </>
        )
      }}
    </Section>
  )
}
