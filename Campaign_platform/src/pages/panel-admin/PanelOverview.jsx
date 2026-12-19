import { useState } from "react"
import { useNavigate } from "react-router-dom"
import { Segmented, StatTile, TileRow } from "../../components/panel-admin/ui"
import { colors } from "../../components/panel-admin/tokens"
import StaleNote from "../../components/panel-admin/StaleNote"
import JourneyGraph from "../../components/panel-admin/overview/JourneyGraph"
import AdResults from "../../components/panel-admin/overview/AdResults"
import Countries from "../../components/panel-admin/overview/Countries"
import Outcomes from "../../components/panel-admin/overview/Outcomes"
import Rewards from "../../components/panel-admin/overview/Rewards"
import { fmt, inr, useReport } from "../../components/panel-admin/overview/report"
import { activeMembers, adRows, adTotals, stageCount } from "../../components/panel-admin/overview/overviewMath"

const API = "/api/panel-admin"
const TIME_FRAMES = [{ key: 7, label: "7 days" }, { key: 30, label: "30 days" }, { key: 90, label: "90 days" }, { key: 0, label: "All time" }]
// Cards side by side share one height.
const row = { display: "flex", flexWrap: "wrap", gap: "1.25rem", marginTop: "1.25rem" }
const stretch = { display: "grid", minWidth: 0 }

/**
 * Overview (owner, 2026-12-11): one journey graph from ad click to completed survey with
 * the cost of each step, then ad results, panelists by country, survey outcomes and rewards.
 * One time frame drives all of them.
 */
export default function PanelOverview() {
  const navigate = useNavigate()
  const [days, setDays] = useState(30)
  const journey = useReport(`${API}/journey?days=${days}`)
  const starts = useReport(`${API}/start-funnel?days=${days}`)
  const everyone = useReport(`${API}/member-funnel`)
  const joined = useReport(days ? `${API}/member-funnel?days=${days}` : null)

  const stale = [journey, everyone, joined].map((r) => r.data).find((d) => d?.stale)
  const active = activeMembers(everyone.data?.kpis, days)
  const ads = adTotals(adRows(journey.data))
  const done = starts.data?.completed
  // The "please verify" reminder email (live 2026-12-10), for members who joined in the time frame.
  const reminder = (days ? joined : everyone).data?.kpis?.verifyReminder
  const dim = (r) => ({ display: "grid", opacity: r.loading && r.data ? 0.5 : 1, transition: "opacity 0.15s" })

  return (
    <div style={{ width: "100%", minWidth: 0, boxSizing: "border-box" }}>
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: "0.5rem 1rem", marginBottom: "1rem" }}>
        <p style={{ margin: 0, fontSize: "0.875rem", color: colors.muted }}>
          {days ? `Covers the last ${days} days, except where it says total or all members.` : "Covers all time."}
        </p>
        <Segmented label="Time frame" options={TIME_FRAMES} value={days} onChange={setDays} />
      </div>
      <StaleNote data={stale} />

      <TileRow min={170}>
        <StatTile label="Total members" value={fmt(everyone.data?.total)} onClick={() => navigate("/admin/panel-admin/members")} />
        <div style={dim(journey)}><StatTile label="New members" value={journey.data ? fmt(stageCount(journey.data, "signup")) : "—"} /></div>
        <div style={dim(everyone)}><StatTile label="Active members" value={fmt(active.count)} sub={active.pct == null ? null : `${active.pct}% of all members`} /></div>
        <div style={dim(starts)}><StatTile label="Completed a survey" value={fmt(done?.members)} color={colors.good} sub={done ? `all members, ${fmt(done.surveys)} surveys` : null} /></div>
        <div style={dim(journey)}><StatTile label="Cost per sign-up" value={inr(ads.perSignup)} sub={ads.spendInr == null ? null : `${inr(ads.spendInr)} spent on ads`} /></div>
        <div style={dim(joined)}><StatTile label="Verified after reminder" value={reminder ? `${reminder.pct ?? 0}%` : "—"} sub={reminder ? `${fmt(reminder.verifiedAfter)} of ${fmt(reminder.sent)} reminded` : null} /></div>
      </TileRow>

      <JourneyGraph journey={journey} starts={starts} days={days} />
      <div style={row}>
        <div style={{ ...stretch, flex: "2 1 min(100%, 640px)" }}><AdResults journey={journey} /></div>
        <div style={{ ...stretch, flex: "1 1 min(100%, 340px)" }}><Countries everyone={everyone} joined={joined} days={days} /></div>
      </div>
      <div style={{ ...row, marginBottom: "1.25rem" }}>
        <div style={{ ...stretch, flex: "1 1 min(100%, 440px)" }}><Outcomes starts={starts} /></div>
        <div style={{ ...stretch, flex: "1 1 min(100%, 440px)" }}><Rewards everyone={everyone} joined={joined} starts={starts} days={days} /></div>
      </div>
    </div>
  )
}
