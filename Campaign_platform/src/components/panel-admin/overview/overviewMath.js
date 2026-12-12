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

// No spend means no cost to show: people can still arrive from an ad that has stopped.
const per = (spend, n) => (spend > 0 && n > 0 ? spend / n : null)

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

// A difference is highlighted above 90% confidence (two-sided).
const Z90 = 1.645
// Below this many expected people the normal approximation does not hold: no verdict.
const MIN_EXPECTED = 5

function verdict(observed, expected, variance) {
  const z = (observed - expected) / Math.sqrt(variance)
  return Math.abs(z) > Z90 ? (z > 0 ? "higher" : "lower") : null
}

// Is x of n a different share from y of m? Two-proportion z-test: "higher", "lower" or null.
export function shareDiffers(x, n, y, m) {
  if (!(n > 0 && m > 0) || x > n || y > m) return null
  const p = (x + y) / (n + m)
  if (Math.min(n * p, n * (1 - p), m * p, m * (1 - p)) < MIN_EXPECTED) return null
  return verdict(x, n * p, (n * p * (1 - p) * m) / (n + m))
}

// Is the cost per person different? With equal costs, people split between the two groups as the spend does.
export function costDiffers(x, spend, y, otherSpend) {
  if (!(spend > 0 && otherSpend > 0)) return null
  const p = spend / (spend + otherSpend)
  const all = x + y
  if (Math.min(all * p, all * (1 - p)) < MIN_EXPECTED) return null
  const people = verdict(x, all * p, all * p * (1 - p))
  return people && (people === "higher" ? "lower" : "higher")   // more people for the money = a lower cost
}

const spendOf = (ads) => (ads.length && ads.every((a) => a.spendInr != null) ? ads.reduce((n, a) => n + a.spendInr, 0) : null)

// Who the picked source is compared with: a platform with the other ad platforms, all ad
// platforms with everyone who did not come from an ad (nobody else has impressions, so not
// in the "start" view), all sources with nobody.
export function comparedWith(journey, source, view) {
  const ads = journey?.ads?.channels || []
  if (source === EVERYONE || !ads.length) return null
  if (source === ADS) return view === "step" ? "people who did not come from ads" : null
  return ads.length > 1 ? "the other ad platforms together" : null
}

// Steps of the graph: count, cost and the share to draw.
// view "start": share of the first step (impressions; landings for all sources); "step": share of the step before.
// worst: the biggest drop between two steps of our own people, only in the "step" view.
// Impressions and ad clicks are the platform's own counts, so the steps from them are never called the biggest drop.
// shareSig, costSig: "higher" or "lower" than the comparison with over 90% confidence, else null.
export function graphSteps(journey, source, view) {
  const channels = journey?.ads?.channels || []
  const paid = source !== EVERYONE
  const ads = source === ADS ? channels : channels.filter((a) => a.name === source)
  const others = paid && source !== ADS ? channels.filter((a) => a.name !== source) : []
  const compared = comparedWith(journey, source, view) != null
  const spend = paid ? spendOf(ads) : null
  const otherSpend = spendOf(others)
  const platform = (list, k) => list.reduce((n, a) => n + (a[k] || 0), 0)
  const people = (list, key) => list.reduce((n, a) => n + paidCount(journey, key, a.name), 0)

  const rows = GRAPH_STEPS.map(([key, label]) => {
    const all = stageCount(journey, key)
    const count = paid ? people(ads, key) : all
    return { key, label, count, other: source === ADS ? all - count : people(others, key) }
  })
  if (paid) {
    rows.unshift(
      { key: "impressions", label: "Impressions", count: platform(ads, "impressions"), other: platform(others, "impressions") },
      { key: "adClicks", label: "Ad clicks", count: platform(ads, "clicks"), other: platform(others, "clicks") },
    )
  }
  const steps = rows.map(({ other, ...s }, i) => {
    const base = !i ? rows[0] : view === "start" ? rows[0] : rows[i - 1]
    const lowSample = s.count > 0 && s.count < MIN_SAMPLE
    return {
      ...s, lowSample, worst: false, lowBase: base.count < MIN_SAMPLE,
      share: base.count > 0 ? (s.count / base.count) * 100 : null,
      shareSig: i && compared ? shareDiffers(s.count, base.count, other, base.other) : null,
      cost: per(spend, s.key === "impressions" ? s.count / 1000 : s.count),
      costSig: s.count && !lowSample ? costDiffers(s.count, spend, other, otherSpend) : null,
    }
  })
  if (view === "step") {
    const drops = steps.slice(paid ? 3 : 1).filter((s) => !s.lowBase && s.share != null && s.share < 100)
    if (drops.length) drops.reduce((w, s) => (s.share < w.share ? s : w)).worst = true
  }
  return steps
}

// The y axis. Every step down the ladder is many times smaller than the one before, so the "start"
// view counts in tens (100%, 10%, 1%, ...); "step" goes evenly from 0% to 100%, or more when needed.
// Returns { ticks, at(share) } with at() from 0 (bottom) to 1 (top).
export function graphScale(steps, view) {
  const shares = steps.map((s) => s.share).filter((v) => v > 0)
  if (view === "start") {
    const low = Math.min(-1, ...shares.map((v) => Math.floor(Math.log10(v))))
    const top = Math.max(2, ...shares.map((v) => Math.log10(v)))
    const ticks = Array.from({ length: 2 - low + 1 }, (_, i) => 10 ** (2 - i))
    return { ticks, at: (v) => (v > 0 ? (Math.log10(v) - low) / (top - low) : 0) }
  }
  const top = Math.max(100, ...shares.map((v) => Math.ceil(v / 50) * 50))
  const gap = top > 500 ? top / 5 : top > 200 ? 100 : top > 100 ? 50 : 25
  const ticks = Array.from({ length: Math.floor(top / gap) + 1 }, (_, i) => i * gap).reverse()
  return { ticks, at: (v) => Math.max(0, v) / top }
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
