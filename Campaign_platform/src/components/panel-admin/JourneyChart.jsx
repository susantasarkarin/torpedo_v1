import { useEffect, useMemo, useState } from "react"
import { ResponsiveContainer, BarChart, Bar, XAxis, YAxis, Tooltip, Legend, LabelList, CartesianGrid } from "recharts"
import { buildApiUrl } from "../../config"
import { authFetch } from "../../utils/api"
import { card, colors, control } from "./tokens"
import { Segmented } from "./ui"
import { ALL, COMPARE, seriesFor, stageRows, compareRows, topChannels, biggestDrop, hasAnyCount, withAdClicks, adRows } from "./journeyMath"
import AdResults from "./AdResults"
import StaleNote from "./StaleNote"

const TIME_FRAMES = [
  { key: 7, label: "7 days" },
  { key: 30, label: "30 days" },
  { key: 90, label: "90 days" },
  { key: 0, label: "All time" },
]
// Brand orange first; the rest are distinct for the compare view.
const PALETTE = ["#e8910a", "#1a1a1a", "#2563eb", "#15803d", "#9333ea", "#dc2626"]
const fmt = (n) => (typeof n === "number" ? n.toLocaleString("en-IN") : n ?? "—")
const fmtPct = (v) => (v == null ? "—" : `${Math.round(v * 10) / 10}%`)

/**
 * Panel journey: people at each stage of the member journey, in total or per
 * signup channel, for a chosen time frame. Fetches on its own (the overview
 * request stays unfiltered).
 */
export default function JourneyChart() {
  const [days, setDays] = useState(30)
  const [platform, setPlatform] = useState(ALL)
  const [raw, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError(null)
    authFetch(buildApiUrl(`/api/panel-admin/journey?days=${days}&country=`), { headers: { Authorization: localStorage.getItem("session_id") } })
      .then(async (res) => {
        if (!res.ok) throw new Error(`Could not load the journey (HTTP ${res.status})`)
        return res.json()
      })
      .then((json) => { if (!cancelled) setData(json) })
      .catch((e) => { if (!cancelled) setError(e.message || "Could not load the journey") })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [days])

  const data = useMemo(() => withAdClicks(raw), [raw])
  const stages = useMemo(() => data?.stages || [], [data])
  const channels = useMemo(() => data?.channels || [], [data])
  // Fall back to all platforms if the chosen channel disappears after a refetch.
  const platformKey = platform === ALL || platform === COMPARE || channels.some((c) => c.name === platform) ? platform : ALL
  const compare = platformKey === COMPARE
  // Compare view: the platforms with the most people landed (not the most ad clicks).
  const top = useMemo(() => {
    const names = topChannels(raw?.channels).map((c) => c.name)
    return names.map((name) => channels.find((c) => c.name === name)).filter(Boolean)
  }, [raw, channels])
  const ads = useMemo(() => adRows(raw).filter((r) => platformKey === ALL || platformKey === COMPARE || r.name === platformKey), [raw, platformKey])
  const counts = useMemo(() => seriesFor(data, platformKey), [data, platformKey])
  const rows = useMemo(
    () => (compare ? compareRows(stages, top) : stageRows(stages, counts)),
    [compare, stages, top, counts],
  )
  const hasData = stages.length > 0 && hasAnyCount(rows, compare ? top.map((_, j) => `ch${j}`) : ["count"])
  // All platforms together: ad clicks cover paid visits only, landings cover everyone, so that step is not a drop.
  const skip = platformKey === ALL && stages[0]?.key === "adClicks" ? 1 : 0
  const drop = compare ? null : biggestDrop(stages.slice(skip), counts.slice(skip))

  return (
    <div style={card} data-testid="journey-chart">
      <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "flex-start", gap: "0.75rem 1rem", marginBottom: "0.9rem" }}>
        <div style={{ minWidth: 0, flex: "1 1 260px" }}>
          <h2 style={{ margin: "0 0 0.25rem", fontSize: "1rem", color: colors.text }}>Panel journey</h2>
          <p style={{ margin: 0, fontSize: "0.8rem", color: colors.muted }}>
            Ad clicks are what the ad platforms report. Landed and Started signup count unique visitors; later steps count members who joined in this time frame.
          </p>
        </div>
        <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap" }}>
          <Segmented label="Time frame" options={TIME_FRAMES} value={days} onChange={setDays} />
          <select aria-label="Platform" value={platformKey} onChange={(e) => setPlatform(e.target.value)} style={{ ...control, minWidth: "170px" }}>
            <option value={ALL}>All platforms</option>
            {channels.map((c) => <option key={c.name} value={c.name}>{c.name}</option>)}
            <option value={COMPARE}>Compare platforms</option>
          </select>
        </div>
      </div>

      <StaleNote data={raw} />
      {error && (
        <div role="alert" style={{ color: colors.bad, fontSize: "0.875rem", border: "1px solid #f3c4c4", background: "#fff7f7", borderRadius: "8px", padding: "0.75rem 1rem" }}>
          {error}
        </div>
      )}
      {!data && loading && !error && <p style={{ margin: 0, color: colors.muted, fontSize: "0.875rem" }}>Loading the journey…</p>}
      {data && !error && !hasData && <p style={{ margin: 0, color: colors.muted, fontSize: "0.875rem" }}>No data for this time frame</p>}

      {data && !error && hasData && (
        <div style={{ opacity: loading ? 0.6 : 1, transition: "opacity 0.15s" }}>
          <div style={{ width: "100%", height: 340 }}>
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={rows} margin={{ top: 24, right: 12, left: 0, bottom: 0 }}>
                <CartesianGrid vertical={false} stroke={colors.border} />
                <XAxis dataKey="label" interval={0} angle={-25} textAnchor="end" height={70} tick={{ fontSize: 11, fill: colors.muted }} />
                <YAxis allowDecimals={false} width={48} tick={{ fontSize: 11, fill: colors.muted }} />
                <Tooltip content={<JourneyTooltip compare={compare} />} cursor={{ fill: "#faf9f7" }} />
                {compare && <Legend verticalAlign="top" />}
                {compare
                  ? top.map((c, j) => <Bar key={c.name} dataKey={`ch${j}`} name={c.name} fill={PALETTE[j % PALETTE.length]} />)
                  : (
                    <Bar dataKey="count" name="People" fill={PALETTE[0]}>
                      <LabelList position="top" formatter={fmt} style={{ fontSize: 12, fill: colors.text }} />
                    </Bar>
                  )}
              </BarChart>
            </ResponsiveContainer>
          </div>
          {drop && (
            <p data-testid="journey-drop" style={{ margin: "0.75rem 0 0", fontSize: "0.875rem", color: colors.text }}>
              {`Biggest drop: ${drop.from} → ${drop.to} (${drop.pct}% kept)`}
            </p>
          )}
        </div>
      )}
      {raw?.ads && !error && <AdResults rows={ads} importedAt={raw.ads.importedAt} />}
    </div>
  )
}

function JourneyTooltip({ active, payload, label, compare }) {
  if (!active || !payload || !payload.length) return null
  const box = { background: "#fff", border: `1px solid ${colors.border}`, borderRadius: "8px", padding: "0.5rem 0.7rem", fontSize: "0.8rem", color: colors.text, boxShadow: "0 4px 12px rgba(0,0,0,0.08)" }
  if (compare) {
    return (
      <div style={box}>
        <div style={{ fontWeight: 600, marginBottom: "0.25rem" }}>{label}</div>
        {payload.map((p) => <div key={p.dataKey} style={{ color: p.color }}>{`${p.name}: ${fmt(p.value)}`}</div>)}
      </div>
    )
  }
  const row = payload[0].payload
  return (
    <div style={box}>
      <div style={{ fontWeight: 600, marginBottom: "0.25rem" }}>{label}</div>
      <div>{`${fmt(row.count)} ${label === "Ad clicks" ? "clicks" : "people"}`}</div>
      {row.prevPct != null && <div style={{ color: colors.muted }}>{`${fmtPct(row.prevPct)} of previous stage`}</div>}
    </div>
  )
}
