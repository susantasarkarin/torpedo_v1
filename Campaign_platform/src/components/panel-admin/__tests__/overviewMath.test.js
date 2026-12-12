import { describe, it, expect } from "vitest"
import { activeMembers, adRows, adTotals, countryRows, comparedWith, completedBridge, costDiffers, graphScale, graphSteps, paidCount, shareDiffers, sources, stageCount, ADS, EVERYONE } from "../overview/overviewMath"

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

  it("builds the ladder from impressions down, with share and cost per step", () => {
    expect(sources(journey).map((s) => s.label)).toEqual(["All ad platforms", "Quora", "Facebook", "All sources (no cost)"])
    const pick = (source, view) => Object.fromEntries(graphSteps(journey, source, view).map((s) => [s.key, s]))
    const ads = pick(ADS, "start")
    expect(ads.impressions).toMatchObject({ count: 10500, share: 100, shareSig: null })
    expect(ads.impressions.cost).toBeCloseTo(650 / 10.5)
    expect(ads.adClicks).toMatchObject({ count: 310, lowSample: false, shareSig: null })
    expect(ads.adClicks.share).toBeCloseTo((310 / 10500) * 100)
    expect(ads.membership.share).toBeCloseTo((2 / 10500) * 100)
    expect(ads.signup).toMatchObject({ count: 3, cost: 650 / 3, lowSample: true })
    expect(ads.completed).toMatchObject({ count: 0, share: 0, cost: null, lowSample: false })
    expect(pick(ADS, "step").landed.share).toBeCloseTo((118 / 310) * 100)
    expect(pick("Quora", "step").signup.cost).toBe(200)
    const all = pick(EVERYONE, "start")
    expect(all.impressions).toBeUndefined()
    expect(all.landed.share).toBe(100)
    expect(all.signup).toMatchObject({ count: 5, share: 2.5, cost: null })
  })

  it("shows no cost and no share for a platform without ads in the period", () => {
    const j = { ...journey, ads: { channels: [...journey.ads.channels, { name: "Google", impressions: 0, clicks: 0, spendInr: 0 }] } }
    expect(graphSteps(j, "Google", "start").every((s) => s.share === null && s.cost === null && !s.shareSig && !s.costSig)).toBe(true)
    expect(adRows(j)[2]).toMatchObject({ ctr: null, perSignup: null })
  })

  it("puts 100% on top: tens for the ladder, even steps otherwise", () => {
    const ladder = graphScale([{ share: 100 }, { share: 1.2 }, { share: 0.0018 }, { share: 0 }, { share: null }], "start")
    expect(ladder.ticks).toEqual([100, 10, 1, 0.1, 0.01, 0.001])
    expect([ladder.at(100), ladder.at(1), ladder.at(0)]).toEqual([1, expect.closeTo(0.6), 0])
    expect(graphScale([{ share: 100 }, { share: 40 }], "step").ticks).toEqual([100, 75, 50, 25, 0])
    const over = graphScale([{ share: 159 }], "step")
    expect(over.ticks).toEqual([200, 150, 100, 50, 0])
    expect(over.at(200)).toBe(1)
  })

  it("marks the biggest drop among our own people, only against the step before, never from a low sample", () => {
    const counts = [1000, 300, 200, 100, 80, 70, 4, 0]
    const keys = ["landed", "formStarted", "signup", "membership", "quickDone", "clicked", "completed", "repeat"]
    const j = { stages: keys.map((key) => ({ key })), total: { counts }, channels: [{ name: "Quora", counts }], ads: { channels: [{ name: "Quora", impressions: 900000, clicks: 2000, spendInr: 1 }] } }
    const worst = (source, view) => graphSteps(j, source, view).filter((s) => s.worst).map((s) => s.key)
    expect(worst(EVERYONE, "step")).toEqual(["completed"])
    expect(worst("Quora", "step")).toEqual(["completed"])
    expect(worst(EVERYONE, "start")).toEqual([])
    expect(graphSteps(j, EVERYONE, "step").at(-1)).toMatchObject({ key: "repeat", share: 0, lowBase: true })
  })

  it("counts everyone of a platform when the Panel does not tell paid visits apart", () => {
    expect(paidCount(journey, "landed", "Quora")).toBe(118)
    expect(paidCount({ ...journey, channels: [{ name: "Quora", counts: [120, 3, 2] }] }, "landed", "Quora")).toBe(120)
    expect(paidCount(journey, "landed", "Facebook")).toBe(0)
  })

  it("calls a share or a cost different only above 90% confidence, and never from too few people", () => {
    expect(shareDiffers(60, 100, 40, 100)).toBe("higher")
    expect(shareDiffers(40, 100, 60, 100)).toBe("lower")
    expect(shareDiffers(61, 100, 50, 100)).toBeNull()   // z = 1.57, 88%
    expect(shareDiffers(62, 100, 50, 100)).toBe("higher") // z = 1.71, 91%
    expect(shareDiffers(3, 4, 1, 100)).toBeNull()
    expect(shareDiffers(5, 0, 1, 10)).toBeNull()
    expect(shareDiffers(12, 10, 5, 10)).toBeNull()
    expect(costDiffers(100, 1000, 50, 1000)).toBe("lower")
    expect(costDiffers(50, 1000, 100, 1000)).toBe("higher")
    expect(costDiffers(52, 1000, 50, 1000)).toBeNull()
    expect(costDiffers(100, null, 50, 1000)).toBeNull()
  })

  it("compares a platform with the other platforms, and all ads with everyone else", () => {
    const j = {
      stages: [{ key: "landed" }, { key: "formStarted" }], total: { counts: [3000, 900] },
      channels: [{ name: "Quora", counts: [1000, 200] }, { name: "Reddit", counts: [1000, 100] }],
      ads: { channels: [{ name: "Quora", impressions: 100000, clicks: 1000, spendInr: 1000 }, { name: "Reddit", impressions: 100000, clicks: 2000, spendInr: 1000 }] },
    }
    const pick = (source) => Object.fromEntries(graphSteps(j, source, "step").map((s) => [s.key, s]))
    expect(pick("Quora").adClicks).toMatchObject({ shareSig: "lower", costSig: "higher" })
    expect(pick("Quora").landed.costSig).toBeNull()
    expect(pick("Quora").formStarted).toMatchObject({ shareSig: "higher", costSig: "lower" })
    expect(pick(ADS).formStarted).toMatchObject({ shareSig: "lower", costSig: null })
    expect(pick(EVERYONE).formStarted).toMatchObject({ shareSig: null, costSig: null })
    expect([comparedWith(j, "Quora", "start"), comparedWith(j, ADS, "start"), comparedWith(j, EVERYONE, "step")]).toEqual(["the other ad platforms together", null, null])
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
