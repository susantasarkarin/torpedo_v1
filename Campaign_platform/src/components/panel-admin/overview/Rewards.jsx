import { Section, Facts, Note } from "./parts"
import { columns, day } from "./report"

export default function Rewards({ everyone, joined, starts, days }) {
  return (
    <Section id="rewards" title="Rewards and profiling" question="Are members redeeming, and answering profile questions?" reports={days ? [everyone, joined, starts] : [everyone, starts]}>
      {() => {
        const pq = starts.data.profileQuestions
        return (
          <div style={columns(200)}>
            <Facts title="Members who redeemed points" rows={[...(days ? [["New members", joined.data.redeemed || 0]] : []), ["All members", everyone.data.redeemed || 0]]} />
            <div>
              <Facts title="Profile questions before a survey" rows={[
                ["Asked", pq.sectionAsked], ["Answered", pq.answered], ["Skipped", pq.skipped], ["Left", pq.left], ["Quick start asked first", pq.quickStartAsked],
              ]} />
              {!starts.data.tracked && <Note>{`Recorded from ${day(starts.data.trackedFrom)}.`}</Note>}
            </div>
          </div>
        )
      }}
    </Section>
  )
}
