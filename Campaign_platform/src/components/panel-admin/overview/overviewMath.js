// Pure helpers for Panel > Overview (pages/panel-admin/PanelOverview.jsx).

// A step is only called the weakest when at least this many people reached the one before it.
export const MIN_BASE = 10

// Count of one journey stage (response of /api/panel-admin/journey), in total or for one channel.
export function stageCount(journey, key, channel) {
  const at = (journey?.stages || []).findIndex((s) => s.key === key)
  const counts = channel === undefined ? journey?.total?.counts : (journey?.channels || []).find((c) => c.name === channel)?.counts
  return at < 0 ? 0 : counts?.[at] || 0
}

// Funnel rows with the share kept from the step before; the weakest step is marked strong.
// steps: { key, label, count, fresh } - fresh: not comparable with the step before it, so no share.
export function keptRows(steps) {
  const kept = steps.map((s, i) => {
    const prev = i ? steps[i - 1].count : 0
    return !i || s.fresh || !prev || s.count > prev ? null : s.count / prev
  })
  let weakest = -1
  kept.forEach((k, i) => {
    if (k != null && k < 1 && steps[i - 1].count >= MIN_BASE && (weakest < 0 || k < kept[weakest])) weakest = i
  })
  return steps.map((s, i) => ({ ...s, note: kept[i] == null ? "—" : `${Math.round(kept[i] * 100)}%`, strong: i === weakest }))
}

const per = (spend, n) => (spend != null && n > 0 ? spend / n : null)

// One row per ad platform: what it reports, plus the sign-ups and verified members of that channel.
export function adRows(journey) {
  return (journey?.ads?.channels || []).map((a) => {
    const signups = stageCount(journey, "signup", a.name)
    const verified = stageCount(journey, "verified", a.name)
    return {
      ...a, signups, verified,
      ctr: a.impressions > 0 ? (a.clicks / a.impressions) * 100 : null,
      perSignup: per(a.spendInr, signups),
      perVerified: per(a.spendInr, verified),
    }
  })
}

// All ad platforms together. Spend is null when any platform's spend could not be converted.
export function adTotals(rows) {
  const sum = (k) => rows.reduce((n, r) => n + (r[k] || 0), 0)
  const spendInr = !rows.length || rows.some((r) => r.spendInr == null) ? null : sum("spendInr")
  const [impressions, clicks, signups, verified] = ["impressions", "clicks", "signups", "verified"].map(sum)
  return {
    name: "All ad platforms", impressions, clicks, signups, verified, spendInr,
    ctr: impressions > 0 ? (clicks / impressions) * 100 : null,
    perSignup: per(spendInr, signups),
    perVerified: per(spendInr, verified),
  }
}

export const ADS = "__ads__"
export const EVERYONE = "__all__"
const GRAPH_STEPS = [
  ["landed", "Landed on the Panel"], ["formStarted", "Started signup"], ["signup", "Signed up"],
  ["verified", "Email verified"], ["membership", "Membership confirmed"], ["quickDone", "Quick start done"],
  ["clicked", "Clicked a survey"], ["completed", "Completed a survey"], ["repeat", "2+ completes"],
]

// Whose journey the graph can show: all ad platforms, each of them, or everyone.
export function sources(journey) {
  const ads = (journey?.ads?.channels || []).map((a) => ({ key: a.name, label: a.name }))
  return [...(ads.length > 1 ? [{ key: ADS, label: "All ad platforms" }] : []), ...ads, { key: EVERYONE, label: "All sources (no cost)" }]
}

// Steps of the graph: count, cost per person and the share to draw.
// view "step": share of the step before; "start": share of the first step.
export function graphSteps(journey, source, view) {
  const ads = (journey?.ads?.channels || []).filter((a) => source === ADS || a.name === source)
  const paid = source !== EVERYONE
  const spend = paid && ads.length && ads.every((a) => a.spendInr != null) ? ads.reduce((n, a) => n + a.spendInr, 0) : null
  const count = (key) => (paid ? ads.reduce((n, a) => n + stageCount(journey, key, a.name), 0) : stageCount(journey, key))
  const steps = [
    ...(paid ? [{ key: "adClicks", label: "Ad clicks", count: ads.reduce((n, a) => n + (a.clicks || 0), 0) }] : []),
    ...GRAPH_STEPS.map(([key, label]) => ({ key, label, count: count(key) })),
  ]
  return keptRows(steps).map((s, i) => {
    const base = !i ? s.count : view === "start" ? steps[0].count : steps[i - 1].count
    return { key: s.key, label: s.label, count: s.count, strong: s.strong, cost: per(spend, s.count), share: base > 0 ? (s.count / base) * 100 : null }
  })
}

// Members active in the time frame: { count, pct } (count undefined when the Panel does not report it).
export function activeMembers(kpis, days) {
  const count = kpis?.[{ 7: "activeLast7d", 30: "activeLast30d", 90: "activeLast90d", 0: "activeEver" }[days]]
  return { count, pct: count != null && kpis?.members ? Math.round((count / kpis.members) * 100) : null }
}

// Country rows: members who joined in the time frame next to all members. No country goes last.
export function countryRows(all, recent) {
  const fresh = new Map((recent || []).map((c) => [c.code || "", c.members || 0]))
  return (all || [])
    .map((c) => ({ code: c.code || "", name: c.name, all: c.members || 0, recent: fresh.get(c.code || "") || 0 }))
    .sort((a, b) => (!a.code) - (!b.code) || b.all - a.all)
}
