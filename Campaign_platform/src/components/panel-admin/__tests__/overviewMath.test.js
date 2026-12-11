import { describe, it, expect } from "vitest"
import { activeMembers, adRows, adTotals, countryRows, completedBridge, graphSteps, paidCount, sources, stageCount, ADS, EVERYONE } from "../overview/overviewMath"

const journey = {
  stages: [{ key: "landed" }, { key: "signup" }, { key: "membership" }],
  total: { counts: [200, 5, 4] },
  channels: [{ name: "Quora", counts: [120, 3, 2], paid: [118, 3, 2] }, { name: "Direct", counts: [80, 2, 2] }],
  ads: { channels: [
    { name: "Quora", impressions: 10000, clicks: 300, spendInr: 600 },
    { name: "Facebook", impressions: 500, clicks: 10, spendInr: 50 },
  ] },
}

describe("overviewMath", () => {
  it("reads a stage in total, 0 when missing", () => {
    expect(stageCount(journey, "signup")).toBe(5)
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

  it("builds the graph: ad clicks without a share, then people, share and cost per step", () => {
    expect(sources(journey).map((s) => s.label)).toEqual(["All ad platforms", "Quora", "Facebook", "All sources (no cost)"])
    const pick = (source, view) => Object.fromEntries(graphSteps(journey, source, view).map((s) => [s.key, s]))
    const ads = pick(ADS, "step")
    expect(ads.adClicks).toMatchObject({ count: 310, share: null, lowSample: false })
    expect(ads.adClicks.cost).toBeCloseTo(650 / 310)
    expect(ads.landed).toMatchObject({ count: 118, share: 100, worst: false })
    expect(ads.signup).toMatchObject({ count: 3, cost: 650 / 3, lowSample: true })
    expect(ads.completed).toMatchObject({ count: 0, cost: null, lowSample: false })
    expect(pick(ADS, "start").membership.share).toBeCloseTo((2 / 118) * 100)
    expect(pick("Quora", "step").signup.cost).toBe(200)
    const all = pick(EVERYONE, "step")
    expect(all.adClicks).toBeUndefined()
    expect(all.signup).toMatchObject({ count: 5, cost: null })
  })

  it("marks the biggest drop only against the step before, never from a low sample", () => {
    const counts = [1000, 300, 200, 100, 80, 70, 4, 0]
    const keys = ["landed", "formStarted", "signup", "membership", "quickDone", "clicked", "completed", "repeat"]
    const j = { stages: keys.map((key) => ({ key })), total: { counts }, channels: [], ads: { channels: [] } }
    const worst = (view) => graphSteps(j, EVERYONE, view).filter((s) => s.worst).map((s) => s.key)
    expect(worst("step")).toEqual(["completed"])
    expect(worst("start")).toEqual([])
    expect(graphSteps(j, EVERYONE, "step").at(-1)).toMatchObject({ key: "repeat", share: 0, lowBase: true })
  })

  it("counts everyone of a platform when the Panel does not tell paid visits apart", () => {
    expect(paidCount(journey, "landed", "Quora")).toBe(118)
    expect(paidCount({ ...journey, channels: [{ name: "Quora", counts: [120, 3, 2] }] }, "landed", "Quora")).toBe(120)
    expect(paidCount(journey, "landed", "Facebook")).toBe(0)
  })

  it("ties the graph to the completed card, and says nothing when the numbers do not nest", () => {
    const j = { stages: [{ key: "completed" }], total: { counts: [10] }, channels: [{ name: "Quora", counts: [5], paid: [4] }], ads: { channels: [{ name: "Quora" }] } }
    expect(completedBridge(j, { members: 23 })).toBe("Of the 23 members who completed a survey, 13 joined earlier and 10 joined in this period, 4 of them from ads.")
    expect(completedBridge(j, { members: 9 })).toBeNull()
    expect(completedBridge(j, undefined)).toBeNull()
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
