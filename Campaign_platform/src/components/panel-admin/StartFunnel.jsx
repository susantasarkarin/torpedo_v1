import { useEffect, useState } from "react"
import { buildApiUrl } from "../../config"
import { authFetch } from "../../utils/api"
import { card, th, td, colors } from "./tokens"

// Drop-off per screen for Panel members' "Start survey" clicks (backend
// services/start_funnel.py): Panel profile questions -> Torpedo question page ->
// survey -> result. Recorded from 29 Nov 2026; earlier clicks are not in it.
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

  return (
    <div style={card} data-testid="start-funnel">
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "baseline", justifyContent: "space-between", gap: "0.5rem", marginBottom: "0.75rem" }}>
        <div>
          <h2 style={{ margin: 0, fontSize: "1rem", color: colors.text }}>Where survey starts drop off</h2>
          <p style={{ margin: "0.25rem 0 0", fontSize: "0.8rem", color: colors.muted }}>
            Every "Start survey" click by a Panel member, screen by screen. Tracked from 29 Nov 2026.
          </p>
        </div>
        <div role="group" aria-label="Period" style={{ display: "flex", gap: "0.25rem" }}>
          {[7, 30].map((d) => (
            <button key={d} type="button" onClick={() => setDays(d)} aria-pressed={days === d}
              style={{ padding: "0.3rem 0.7rem", borderRadius: 6, border: `1px solid ${colors.border}`, cursor: "pointer",
                background: days === d ? "#1a1a1a" : "#fff", color: days === d ? "#fff" : colors.text, fontSize: "0.8rem", fontWeight: 600 }}>
              {d} days
            </button>
          ))}
        </div>
      </div>

      {error && <p style={{ color: colors.bad, fontSize: "0.875rem" }}>{error}</p>}
      {!data && !error && <p style={{ color: colors.muted, fontSize: "0.875rem" }}>Loading…</p>}
      {data && data.starts === 0 && <p style={{ color: colors.muted, fontSize: "0.875rem" }}>No start clicks recorded in this period yet.</p>}

      {data && data.starts > 0 && (
        <div style={{ overflowX: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse" }}>
            <thead>
              <tr>
                <th scope="col" style={th}>Screen</th>
                <th scope="col" style={{ ...th, textAlign: "right" }}>Starts</th>
                <th scope="col" style={{ ...th, textAlign: "right" }}>Of clicks</th>
                <th scope="col" style={{ ...th, textAlign: "right" }}>Lost here</th>
              </tr>
            </thead>
            <tbody>
              {data.steps.map((s, i) => (
                <tr key={s.key} data-step={s.key}>
                  <td style={{ ...td, fontWeight: 600 }}>{s.label}</td>
                  <td style={{ ...td, textAlign: "right", fontWeight: 600 }}>{fmt(s.count)}</td>
                  <td style={{ ...td, textAlign: "right", color: colors.muted }}>{s.pctOfClicks}%</td>
                  <td style={{ ...td, textAlign: "right", color: i && s.lostFromPrevious ? colors.bad : colors.muted }}>
                    {i ? fmt(s.lostFromPrevious) : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>

          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: "1rem", marginTop: "1rem", fontSize: "0.875rem" }}>
            <div>
              <h3 style={{ margin: "0 0 0.4rem", fontSize: "0.875rem" }}>Profile questions before the survey</h3>
              <div>Asked: <strong>{fmt(pq.sectionAsked)}</strong> starts</div>
              <div>Answered {fmt(pq.answered)} · skipped {fmt(pq.skipped)} · <span style={{ color: pq.left ? colors.bad : undefined }}>left {fmt(pq.left)} ({pct(pq.left, pq.sectionAsked)})</span></div>
              <div style={{ color: colors.muted }}>Quick start asked first: {fmt(pq.quickStartAsked)}</div>
            </div>
            <div>
              <h3 style={{ margin: "0 0 0.4rem", fontSize: "0.875rem" }}>Survey results</h3>
              <div>Completed {fmt(res.complete)} ({pct(res.complete, entered)})</div>
              <div>Screened out {fmt(res.screened_out)} ({pct(res.screened_out, entered)})</div>
              <div>Quota full {fmt(res.quota_full)} ({pct(res.quota_full, entered)})</div>
              <div style={{ color: colors.muted }}>No result yet / left the survey {fmt(res.no_result)}</div>
            </div>
            <div>
              <h3 style={{ margin: "0 0 0.4rem", fontSize: "0.875rem" }}>Where the rest went</h3>
              <div>Left before the question page: <strong>{fmt(data.lostBeforeQuestionPage)}</strong></div>
              <div>Reached it, never sent into a survey: <strong>{fmt(data.lostAtQuestionPage)}</strong></div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
