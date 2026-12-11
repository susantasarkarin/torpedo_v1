// Pure helpers for Panel > Overview (pages/panel-admin/PanelOverview.jsx).

// Below this many people a percentage or a cost says little: it is shown as low sample,
// and a drop from fewer people is never called the biggest one.
export const MIN_SAMPLE = 10

// People who reached one journey stage (response of /api/panel-admin/journey), from every source.
export function stageCount(journey, key) {
  const at = (journey?.stages || []).findIndex((s) => s.key === key)
  return at < 0 ? 0 : journey?.total?.counts?.[at] || 0
}

// The same for one ad platform, counting only people who came from an ad.
// A Panel that does not tell paid visits apart yet sends no `paid`: use all of the channel.
export function paidCount(journey, key, channel) {
  const at = (journey?.stages || []).findIndex((s) => s.key === key)
  const row = (journey?.channels || []).find((c) => c.name === channel)
  return at < 0 ? 0 : (row?.paid || row?.counts)?.[at] || 0
}

const per = (spend, n) => (spend != null && n > 0 ? spend / n : null)

// "Verified member": email and membership confirmed. One link does both for new members.
export const VERIFIED = "membership"

// One row per ad platform: what it reports, plus the sign-ups and verified members of that channel.
export function adRows(journey) {
  return (journey?.ads?.channels || []).map((a) => {
    const signups = paidCount(journey, "signup", a.name)
    const verified = paidCount(journey, VERIFIED, a.name)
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
  [VERIFIED, "Verified member"], ["quickDone", "Quick start done"],
  ["clicked", "Clicked a survey"], ["completed", "Completed a survey"], ["repeat", "2+ completes"],
]

// Whose journey the graph can show: all ad platforms, each of them, or everyone.
export function sources(journey) {
  const ads = (journey?.ads?.channels || []).map((a) => ({ key: a.name, label: a.name }))
  return [...(ads.length > 1 ? [{ key: ADS, label: "All ad platforms" }] : []), ...ads, { key: EVERYONE, label: "All sources (no cost)" }]
}

// Steps of the graph: count, cost per person and the share to draw.
// view "step": share of the step before; "start": share of the people who landed.
// Ad clicks are the platform's own count, of clicks and not people, so no share is worked out from them.
// worst: the biggest drop; only in the "step" view, where the bars show that drop.
export function graphSteps(journey, source, view) {
  const ads = (journey?.ads?.channels || []).filter((a) => source === ADS || a.name === source)
  const paid = source !== EVERYONE
  const spend = paid && ads.length && ads.every((a) => a.spendInr != null) ? ads.reduce((n, a) => n + a.spendInr, 0) : null
  const count = (key) => (paid ? ads.reduce((n, a) => n + paidCount(journey, key, a.name), 0) : stageCount(journey, key))
  const people = GRAPH_STEPS.map(([key, label]) => ({ key, label, count: count(key) }))
  const steps = people.map((s, i) => {
    const base = !i ? s.count : view === "start" ? people[0].count : people[i - 1].count
    return { ...s, share: base > 0 ? (s.count / base) * 100 : null, lowBase: base < MIN_SAMPLE, worst: false }
  })
  if (view === "step") {
    const drops = steps.filter((s) => !s.lowBase && s.share != null && s.share < 100)
    if (drops.length) drops.reduce((w, s) => (s.share < w.share ? s : w)).worst = true
  }
  const clicks = { key: "adClicks", label: "Ad clicks", count: ads.reduce((n, a) => n + (a.clicks || 0), 0), share: null, lowBase: false, worst: false }
  return (paid ? [clicks, ...steps] : steps).map((s) => ({ ...s, cost: per(spend, s.count), lowSample: s.count > 0 && s.count < MIN_SAMPLE }))
}

// Ties the graph to the "Completed a survey" card: who the card's members are.
export function completedBridge(journey, completed) {
  const all = completed?.members
  const joined = stageCount(journey, "completed")
  if (!all || joined > all) return null
  const ads = (journey?.ads?.channels || []).reduce((n, a) => n + paidCount(journey, "completed", a.name), 0)
  return `Of the ${all} members who completed a survey, ${all - joined} joined earlier and ${joined} joined in this period, ${ads} of them from ads.`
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
