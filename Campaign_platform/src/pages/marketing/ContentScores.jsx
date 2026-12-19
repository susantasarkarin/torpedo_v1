import { useEffect, useState } from "react"
import { notify } from "../../utils/notify"
import { marketingApi } from "./api"

// Marketing > Websites: one 0-100 score per page, every day (Search Console, GA4, website tracker, crawl,
// Google index status), with the change over 7 and 28 days and whether recently changed pages got indexed.
const api = marketingApi("/api/marketing")

const MARKETS = [["india", "India"], ["us", "US"], ["uk", "UK"], ["middle_east", "Middle East"], ["europe", "Europe"], ["other", "Other"]]
const PART_LABEL = { visibility: "Visibility", ranking: "Ranking", ctr: "Click rate", engagement: "Engagement", conversion: "Enquiries", health: "Health" }
const PART_MAX = { visibility: 25, ranking: 20, ctr: 10, engagement: 20, conversion: 10, health: 15 }
const WATCH = { watching: ["Waiting for Google", "info"], indexed: ["Indexed", "ok"], not_indexed: ["Not indexed after 14 days", "bad"] }

const tone = (s) => (s >= 70 ? "ok" : s >= 40 ? "warn" : "bad")
const path = (u) => { try { return new URL(u).pathname } catch { return u } }
const delta = (d) => (d === null || d === undefined ? "–" : d > 0 ? `+${d}` : `${d}`)
const num = (v) => (v === null || v === undefined ? "–" : Math.round(v).toLocaleString())

function weakest(parts) {
  const rows = Object.entries(parts || {}).filter(([k]) => PART_MAX[k]).map(([k, v]) => [k, v / PART_MAX[k]])
  if (!rows.length) return "–"
  rows.sort((a, b) => a[1] - b[1])
  return PART_LABEL[rows[0][0]]
}

function Spark({ points }) {
  if (!points || points.length < 2) return <span className="mk-muted">Needs 2+ days</span>
  const w = 160, h = 36
  const xs = points.map((_, i) => (i / (points.length - 1)) * w)
  const ys = points.map((p) => h - (p.score / 100) * h)
  return (
    <svg width={w} height={h} role="img" aria-label={`Score from ${points[0].score} to ${points[points.length - 1].score}`}>
      <polyline fill="none" stroke="#E8890B" strokeWidth="2" points={xs.map((x, i) => `${x},${ys[i]}`).join(" ")} />
    </svg>
  )
}

function PageRow({ p, site }) {
  const [open, setOpen] = useState(false)
  const [hist, setHist] = useState(null)
  const toggle = async () => {
    setOpen(!open)
    if (!open && hist === null) {
      try {
        const r = await api(`/growth/scores/history?site=${encodeURIComponent(site)}&key=${encodeURIComponent(p.key)}`)
        setHist(r.history)
      } catch (e) {
        notify(e.message, "error")
        setHist([])
      }
    }
  }
  const raw = p.raw || {}
  const watch = WATCH[p.index_watch]
  const topMarket = Object.entries(p.markets || {}).sort((a, b) => (b[1].impressions || 0) - (a[1].impressions || 0))[0]
  return (
    <>
      <tr onClick={toggle} style={{ cursor: "pointer" }} aria-expanded={open}>
        <td className="font-semibold" title={p.url}>{path(p.url)}</td>
        <td className="num"><span className={`mk-pill ${tone(p.score)}`}>{p.score}</span></td>
        <td className="num">{delta(p.change_7d)}</td>
        <td className="num">{delta(p.change_28d)}</td>
        <td className="num">{num(raw.impressions)}</td>
        <td className="num">{raw.position ?? "–"}</td>
        <td className="num">{num(raw.clicks)}</td>
        <td className="num">{num(raw.views)}</td>
        <td>{weakest(p.parts)}</td>
        <td>{topMarket ? (MARKETS.find(([k]) => k === topMarket[0]) || [0, topMarket[0]])[1] : "–"}</td>
        <td>{watch ? <span className={`mk-pill ${watch[1]}`}>{watch[0]}</span> : raw.index_verdict === "PASS" ? "Indexed" : raw.index_verdict || "–"}</td>
      </tr>
      {open && (
        <tr>
          <td colSpan={11} style={{ background: "#FFFBEB" }}>
            <div style={{ display: "flex", gap: 24, flexWrap: "wrap", alignItems: "center" }}>
              <div><div className="mk-muted" style={{ fontSize: 12 }}>Score, last 90 days</div>{hist === null ? "…" : <Spark points={hist} />}</div>
              <div style={{ fontSize: 13 }}>
                {Object.entries(p.parts || {}).map(([k, v]) => <span key={k} style={{ marginRight: 14 }}>{PART_LABEL[k]} {v}/{PART_MAX[k]}</span>)}
              </div>
              <div style={{ fontSize: 13 }}>
                {MARKETS.filter(([k]) => p.markets?.[k]).map(([k, label]) => (
                  <span key={k} style={{ marginRight: 14 }}>{label}: {num(p.markets[k].impressions)} impr. / {num(p.markets[k].clicks)} clicks</span>
                ))}
              </div>
              <a href={p.url} target="_blank" rel="noreferrer">Open page</a>
            </div>
          </td>
        </tr>
      )}
    </>
  )
}

export default function ContentScores() {
  const [data, setData] = useState(null)
  const [site, setSite] = useState("")
  useEffect(() => {
    api("/growth/scores").then((r) => {
      setData(r)
      if (r.sites?.length) setSite(r.sites[0].site)
    }).catch((e) => notify(e.message, "error"))
  }, [])

  const cur = data?.sites?.find((s) => s.site === site)
  const run = cur?.run
  const trend = cur?.trend || []
  const weekAgo = trend.length > 7 ? trend[trend.length - 8].avg_score : null
  const sources = run?.sources ? Object.entries(run.sources).filter(([, v]) => !v).map(([k]) => k) : []
  const totalImpr = Object.values(run?.markets || {}).reduce((a, m) => a + (m.impressions || 0), 0)

  return (
    <div className="mk-card" style={{ padding: 18, marginBottom: 24 }}>
      <div className="mk-section-head" style={{ marginBottom: 12 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 18 }}>Content scores</h2>
          <p className="mk-muted" style={{ margin: "4px 0 0" }}>
            Every page scored 0-100 each morning from Google rankings, impressions and clicks, GA4, the website tracker and the crawl. Weakest pages first; click a row for its history.
          </p>
        </div>
        <div className="mk-actions">
          <select className="form-input" style={{ width: "auto" }} value={site} onChange={(e) => setSite(e.target.value)} aria-label="Website">
            {(data?.sites || []).map((s) => <option key={s.site} value={s.site}>{s.site}</option>)}
          </select>
        </div>
      </div>

      {!data ? <div className="loading-spinner" /> : !run ? (
        <div className="empty-state py-6"><h3>No scores yet</h3><p>The first scores appear after the 08:30 IST run.</p></div>
      ) : (
        <>
          <div style={{ display: "flex", gap: 24, flexWrap: "wrap", marginBottom: 12, fontSize: 14 }}>
            <div><strong>Average score {run.avg_score ?? "–"}</strong>{weekAgo !== null && run.avg_score !== null ? ` (${delta(Math.round((run.avg_score - weekAgo) * 10) / 10)} vs 7 days ago)` : ""}</div>
            <div>{run.pages} pages · scored {run.date}</div>
            <div>Index check: {run.index?.indexed || 0} indexed, {run.index?.watching || 0} waiting, {run.index?.not_indexed || 0} not indexed</div>
          </div>
          {sources.length > 0 && (
            <div className="mk-pill warn" style={{ display: "inline-block", marginBottom: 12 }}>
              Not in the score yet: {sources.map((s) => ({ gsc: "Search Console", ga4: "GA4", tracker: "website tracker", inspect: "Google index status" }[s] || s)).join(", ")}. Connect the Google service account in Integrations.
            </div>
          )}
          {totalImpr > 0 && (
            <div style={{ fontSize: 13, marginBottom: 12 }}>
              Google impressions by market (28 days): {MARKETS.filter(([k]) => run.markets[k]).map(([k, label]) => `${label} ${Math.round((100 * run.markets[k].impressions) / totalImpr)}%`).join(" · ")}
            </div>
          )}
          <div className="mk-table-wrap">
            <table className="min-w-[960px]">
              <thead><tr>
                <th>Page</th><th className="num">Score</th><th className="num">7 d</th><th className="num">28 d</th>
                <th className="num">Impressions</th><th className="num">Position</th><th className="num">Clicks</th><th className="num">Views</th>
                <th>Weakest part</th><th>Top market</th><th>Google index</th>
              </tr></thead>
              <tbody>{cur.pages.map((p) => <PageRow key={p.key} p={p} site={site} />)}</tbody>
            </table>
          </div>
        </>
      )}
    </div>
  )
}
