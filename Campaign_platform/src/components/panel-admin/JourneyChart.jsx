import { useEffect, useMemo, useState } from "react"
import { buildApiUrl } from "../../config"
import { authFetch } from "../../utils/api"
import { card, colors, control } from "./tokens"
import { Segmented } from "./ui"
import { ALL, COMPARE, seriesFor, pctOfPrevious, topChannels, biggestDrop, withAdClicks, adRows } from "./journeyMath"
import AdResults from "./AdResults"
import FunnelBars from "./FunnelBars"
import JourneyCompare from "./JourneyCompare"
import StaleNote from "./StaleNote"

const TIME_FRAMES = [
  { key: 7, label: "7 days" },
  { key: 30, label: "30 days" },
  { key: 90, label: "90 days" },
  { key: 0, label: "All time" },
]
// Steps that open a new part of the journey: visiting, joining, taking surveys.
const GROUP_STARTS = new Set(["signup", "clicked"])
// Above 100% the two steps count different things (e.g. unpaid visits), so there is no share to show.
const fmtPct = (v) => (v == null || v > 100 ? "—" : `${Math.round(v)}%`)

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
  const hasData = stages.length > 0 && (compare ? top.some((c) => c.counts.some((n) => n > 0)) : counts.some((n) => n > 0))
  // All platforms together: ad clicks cover paid visits only, landings cover everyone, so that step is not a drop.
  const skip = platformKey === ALL && stages[0]?.key === "adClicks" ? 1 : 0
  const drop = compare ? null : biggestDrop(stages.slice(skip), counts.slice(skip))
  const rows = stages.map((s, i) => ({
    key: s.key,
    label: s.label,
    count: counts[i] || 0,
    note: i <= skip ? "—" : fmtPct(pctOfPrevious(counts, i)),
    strong: drop?.to === s.label,
    gap: GROUP_STARTS.has(s.key),
  }))
  const showAds = Boolean(raw?.ads) && !error

  return (
    <div style={card} data-testid="journey-chart">
      <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "flex-start", gap: "0.75rem 1rem", marginBottom: "1.5rem" }}>
        <div style={{ minWidth: 0, flex: "1 1 260px" }}>
          <h2 style={{ margin: "0 0 0.25rem", fontSize: "1rem", color: colors.text }}>Panel journey</h2>
          <p style={{ margin: 0, fontSize: "0.8rem", color: colors.muted }}>
            From the first click to a completed survey. Landed and Started signup count visitors; steps from Signed up on count members who joined in this time frame.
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

      {data && !error && (hasData || showAds) && (
        <div style={{ display: "grid", gridTemplateColumns: compare ? "minmax(0, 1fr)" : "repeat(auto-fit, minmax(min(100%, 440px), 1fr))", gap: "2rem 3.5rem", alignItems: "start", opacity: loading ? 0.6 : 1, transition: "opacity 0.15s" }}>
          {hasData && compare && <JourneyCompare stages={stages} channels={top} />}
          {hasData && !compare && (
            <div>
              <FunnelBars rows={rows} label="Panel journey" valueHead="Count" noteHead="Kept from step before" rowAttr="data-stage" />
              {drop && (
                <p data-testid="journey-drop" style={{ margin: "1rem 0 0", fontSize: "0.85rem", color: colors.muted }}>
                  Biggest drop: <strong style={{ color: colors.text, fontWeight: 600 }}>{`${drop.from} → ${drop.to}`}</strong>{` (${drop.pct}% kept)`}
                </p>
              )}
            </div>
          )}
          {showAds && <AdResults rows={ads} importedAt={raw.ads.importedAt} />}
        </div>
      )}
    </div>
  )
}
