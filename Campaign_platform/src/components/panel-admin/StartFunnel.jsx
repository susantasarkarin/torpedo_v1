import { useEffect, useState } from "react"
import { buildApiUrl } from "../../config"
import { authFetch } from "../../utils/api"
import { card, colors } from "./tokens"
import { Segmented } from "./ui"
import FunnelBars from "./FunnelBars"

// Drop-off per screen for Panel members' "Start survey" clicks (backend
// services/start_funnel.py): Panel profile questions -> Torpedo question page ->
// survey -> result. Recorded from 29 Nov 2026; earlier clicks are not in it.
const PERIODS = [{ key: 7, label: "7 days" }, { key: 30, label: "30 days" }]
const fmt = (n) => (typeof n === "number" ? n.toLocaleString("en-IN") : "—")
const pct = (n, d) => (d ? `${(Math.round((n / d) * 1000) / 10).toFixed(1)}%` : "—")

export default function StartFunnel() {
  const [days, setDays] = useState(7)
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)

  useEffect(() => {
    let off = false
    setError(null)
    authFetch(buildApiUrl(`/api/panel-admin/start-funnel?days=${days}`), { headers: { Authorization: localStorage.getItem("session_id") } })
      .then(async (r) => { if (!r.ok) throw new Error(`Could not load the drop-off report (HTTP ${r.status})`); return r.json() })
      .then((d) => { if (!off) setData(d) })
      .catch((e) => { if (!off) setError(e.message) })
    return () => { off = true }
  }, [days])

  const pq = data?.profileQuestions || {}
  const res = data?.results || {}
  const entered = data?.steps?.find((s) => s.key === "entered")?.count || 0
  const worst = Math.max(0, ...(data?.steps || []).slice(1).map((s) => s.lostFromPrevious || 0))

  return (
    <div style={card} data-testid="start-funnel">
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "baseline", justifyContent: "space-between", gap: "0.5rem", marginBottom: "1.5rem" }}>
        <div>
          <h2 style={{ margin: 0, fontSize: "1rem", color: colors.text }}>Where survey starts drop off</h2>
          <p style={{ margin: "0.25rem 0 0", fontSize: "0.8rem", color: colors.muted }}>
            Every "Start survey" click by a Panel member, screen by screen. Tracked from 29 Nov 2026.
          </p>
        </div>
        <Segmented label="Period" options={PERIODS} value={days} onChange={setDays} />
      </div>

      {error && <p style={{ color: colors.bad, fontSize: "0.875rem" }}>{error}</p>}
      {!data && !error && <p style={{ color: colors.muted, fontSize: "0.875rem" }}>Loading…</p>}
      {data && data.starts === 0 && <p style={{ color: colors.muted, fontSize: "0.875rem" }}>No start clicks recorded in this period yet.</p>}

      {data && data.starts > 0 && (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 440px), 1fr))", gap: "2rem 3.5rem", alignItems: "start" }}>
          <FunnelBars
            label="Survey starts by screen" valueHead="Starts" noteHead="Lost here"
            rows={data.steps.map((s, i) => ({ key: s.key, label: s.label, count: s.count, note: i ? fmt(s.lostFromPrevious) : "—", strong: i > 0 && s.lostFromPrevious > 0 && s.lostFromPrevious === worst }))}
          />
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 210px), 1fr))", gap: "1.5rem 2rem" }}>
            <Facts title="Survey results" rows={[
              ["Completed", res.complete, pct(res.complete, entered)],
              ["Screened out", res.screened_out, pct(res.screened_out, entered)],
              ["Quota full", res.quota_full, pct(res.quota_full, entered)],
              ["No result yet or left", res.no_result],
            ]} />
            <Facts title="Profile questions first" rows={[
              ["Asked", pq.sectionAsked],
              ["Answered", pq.answered],
              ["Skipped", pq.skipped],
              ["Left", pq.left, pct(pq.left, pq.sectionAsked)],
              ["Quick start asked first", pq.quickStartAsked],
            ]} />
            <Facts title="Never reached a survey" rows={[
              ["Left before the question page", data.lostBeforeQuestionPage],
              ["Left at the question page", data.lostAtQuestionPage],
            ]} />
          </div>
        </div>
      )}
    </div>
  )
}

function Facts({ title, rows }) {
  return (
    <div>
      <h3 style={{ margin: "0 0 0.35rem", fontSize: "0.875rem", fontWeight: 600, color: colors.text }}>{title}</h3>
      <dl style={{ margin: 0 }}>
        {rows.map(([label, n, share]) => (
          <div key={label} style={{ display: "flex", justifyContent: "space-between", gap: "0.75rem", padding: "0.35rem 0", fontSize: "0.85rem" }}>
            <dt style={{ color: colors.muted }}>{label}</dt>
            <dd style={{ margin: 0, whiteSpace: "nowrap", fontWeight: 600, color: colors.text, fontVariantNumeric: "tabular-nums" }}>
              {fmt(n)}{share && <span style={{ fontWeight: 400, color: colors.muted }}>{` (${share})`}</span>}
            </dd>
          </div>
        ))}
      </dl>
    </div>
  )
}
