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
