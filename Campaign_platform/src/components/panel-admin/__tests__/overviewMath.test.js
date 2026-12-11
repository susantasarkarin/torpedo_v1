import { describe, it, expect } from "vitest"
import { activeMembers, adRows, adTotals, countryRows, graphSteps, keptRows, sources, stageCount, ADS, EVERYONE } from "../overview/overviewMath"

const journey = {
  stages: [{ key: "landed" }, { key: "signup" }, { key: "verified" }],
  total: { counts: [200, 5, 4] },
  channels: [{ name: "Quora", counts: [120, 3, 2] }, { name: "Direct", counts: [80, 2, 2] }],
  ads: { channels: [
    { name: "Quora", impressions: 10000, clicks: 300, spendInr: 600 },
    { name: "Facebook", impressions: 500, clicks: 10, spendInr: 50 },
  ] },
}

describe("overviewMath", () => {
  it("reads a stage in total and per channel, 0 when missing", () => {
    expect(stageCount(journey, "signup")).toBe(5)
    expect(stageCount(journey, "signup", "Quora")).toBe(3)
    expect(stageCount(journey, "signup", "Facebook")).toBe(0)
    expect(stageCount(null, "signup")).toBe(0)
  })

  it("works out cost per sign-up and per verified member, never from a zero base", () => {
    const [quora, facebook] = adRows(journey)
    expect(quora).toMatchObject({ signups: 3, verified: 2, ctr: 3, perSignup: 200, perVerified: 300 })
    expect(facebook).toMatchObject({ signups: 0, perSignup: null, perVerified: null })
    expect(adTotals([quora, facebook])).toMatchObject({ clicks: 310, spendInr: 650, signups: 3, perVerified: 325 })
    expect(adTotals([quora, { ...facebook, spendInr: null }])).toMatchObject({ spendInr: null, perSignup: null })
    expect(adTotals([]).spendInr).toBeNull()
  })

  it("marks only the weakest step, and ignores tiny or incomparable steps", () => {
    const rows = keptRows([{ key: "a", count: 100 }, { key: "b", count: 300, fresh: true }, { key: "c", count: 30 }, { key: "d", count: 6 }, { key: "e", count: 0 }])
    expect(rows.map((r) => r.note)).toEqual(["—", "—", "10%", "20%", "0%"])
    expect(rows.filter((r) => r.strong).map((r) => r.key)).toEqual(["c"])
    expect(keptRows([{ key: "a", count: 20 }, { key: "b", count: 20 }]).some((r) => r.strong)).toBe(false)
  })

  it("builds the graph: people, share and cost of each step for the chosen source", () => {
    expect(sources(journey).map((s) => s.label)).toEqual(["All ad platforms", "Quora", "Facebook", "All sources (no cost)"])
    const pick = (source, view) => Object.fromEntries(graphSteps(journey, source, view).map((s) => [s.key, s]))
    const ads = pick(ADS, "step")
    expect(ads.adClicks).toMatchObject({ count: 310, share: 100 })
    expect(ads.adClicks.cost).toBeCloseTo(650 / 310)
    expect(ads.signup).toMatchObject({ count: 3, cost: 650 / 3 })
    expect(ads.verified.share).toBeCloseTo(66.7, 1)
    expect(ads.completed).toMatchObject({ count: 0, cost: null })
    expect(pick(ADS, "start").verified.share).toBeCloseTo((2 / 310) * 100)
    expect(pick("Quora", "step").signup.cost).toBe(200)
    const all = pick(EVERYONE, "step")
    expect(all.adClicks).toBeUndefined()
    expect(all.signup).toMatchObject({ count: 5, cost: null })
  })

  it("picks the active count of the time frame and stays empty when the Panel has none", () => {
    expect(activeMembers({ members: 600, activeLast30d: 300 }, 30)).toEqual({ count: 300, pct: 50 })
    expect(activeMembers({ members: 600, activeLast30d: 300 }, 90)).toEqual({ count: undefined, pct: null })
  })

  it("puts new members next to all members, Unknown last", () => {
    expect(countryRows([{ code: "", members: 9 }, { code: "US", members: 3 }, { code: "IN", members: 7 }], [{ code: "IN", members: 2 }]))
      .toEqual([{ code: "IN", all: 7, recent: 2 }, { code: "US", all: 3, recent: 0 }, { code: "", all: 9, recent: 0 }].map((r) => expect.objectContaining(r)))
  })
})
