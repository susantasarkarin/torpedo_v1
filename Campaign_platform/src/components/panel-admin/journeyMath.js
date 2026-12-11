// Pure helpers for the Panel journey chart (components/panel-admin/JourneyChart.jsx).

export const ALL = "__all__"
export const COMPARE = "__compare__"
export const TOP_N = 6
// A stage transition only counts as "the biggest drop" when its starting stage has at least this many people.
export const MIN_BASE = 10

// Counts for the single-series view: the total, or one channel's counts (ALL / COMPARE / unknown -> total).
export function seriesFor(data, platform) {
  if (!platform || platform === ALL || platform === COMPARE) return data?.total?.counts || []
  return (data?.channels || []).find((c) => c.name === platform)?.counts || []
}

// Share of the previous stage that kept going to this one, in percent (null for the first stage or when the previous count is 0).
export function pctOfPrevious(counts, i) {
  const prev = counts[i - 1] || 0
  return i > 0 && prev > 0 ? ((counts[i] || 0) / prev) * 100 : null
}

// The transition (i-1 -> i) that keeps the lowest share, among starting stages with at least MIN_BASE people.
// Null when nothing qualifies or nothing is actually lost (every qualifying step kept 100%).
export function biggestDrop(stages, counts) {
  let best = null
  for (let i = 1; i < stages.length; i++) {
    const base = counts[i - 1] || 0
    if (base < MIN_BASE) continue
    const kept = (counts[i] || 0) / base
    if (!best || kept < best.kept) best = { from: stages[i - 1].label, to: stages[i].label, kept, pct: Math.round(kept * 100) }
  }
  return best && best.kept < 1 ? best : null
}

// Channels with the most people landed first, capped at TOP_N.
export function topChannels(channels, n = TOP_N) {
  return [...(channels || [])].sort((a, b) => (b.counts?.[0] || 0) - (a.counts?.[0] || 0)).slice(0, n)
}

// One row per stage for the single-series bar chart.
export function stageRows(stages, counts) {
  return stages.map((s, i) => ({ label: s.label, count: counts[i] || 0, prevPct: pctOfPrevious(counts, i) }))
}

// One row per stage for the compare chart; platform j is stored under key ch<j>.
export function compareRows(stages, channels) {
  return stages.map((s, i) => {
    const row = { label: s.label }
    channels.forEach((c, j) => { row[`ch${j}`] = c.counts?.[i] || 0 })
    return row
  })
}

// True when any of the given keys holds a positive number in any row.
export function hasAnyCount(rows, keys) {
  return rows.some((r) => keys.some((k) => r[k] > 0))
}

// --- Ad platform results (response `ads`) ---

export const AD_STAGE = { key: "adClicks", label: "Ad clicks" }

// Journey data with "Ad clicks" as its first stage and ad channels that have no visits added.
// Unchanged when there are no ad results, so the chart never shows an empty first bar.
export function withAdClicks(data) {
  const ads = data?.ads?.channels || []
  if (!data?.stages?.length || !ads.some((a) => a.clicks > 0)) return data
  const clicks = new Map(ads.map((a) => [a.name, a.clicks || 0]))
  const none = data.stages.map(() => 0)
  const known = data.channels || []
  const extra = ads.filter((a) => !known.some((c) => c.name === a.name)).map((a) => ({ name: a.name, counts: none }))
  return {
    ...data,
    stages: [AD_STAGE, ...data.stages],
    total: { ...data.total, counts: [ads.reduce((n, a) => n + (a.clicks || 0), 0), ...(data.total?.counts || none)] },
    channels: [...known, ...extra].map((c) => ({ ...c, counts: [clicks.get(c.name) || 0, ...c.counts] })),
  }
}

// One row per ad platform: what it reports, the Panel sign-ups of that channel, and cost per sign-up.
export function adRows(data) {
  const at = (data?.stages || []).findIndex((s) => s.key === "signup")
  return (data?.ads?.channels || []).map((a) => {
    const signups = (data.channels || []).find((c) => c.name === a.name)?.counts?.[at] || 0
    return {
      ...a,
      signups,
      ctr: a.impressions > 0 ? (a.clicks / a.impressions) * 100 : null,
      costPerSignup: a.spendInr != null && signups > 0 ? a.spendInr / signups : null,
    }
  })
}

// Totals row. Spend (and cost per sign-up) is null when any platform's spend could not be converted.
export function adTotals(rows) {
  const sum = (k) => rows.reduce((n, r) => n + (r[k] || 0), 0)
  const spendInr = rows.some((r) => r.spendInr == null) ? null : sum("spendInr")
  const [impressions, clicks, signups] = [sum("impressions"), sum("clicks"), sum("signups")]
  return {
    name: "All ad platforms", impressions, clicks, signups, spendInr,
    ctr: impressions > 0 ? (clicks / impressions) * 100 : null,
    costPerSignup: spendInr != null && signups > 0 ? spendInr / signups : null,
  }
}
