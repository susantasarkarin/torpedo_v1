import { describe, it, expect } from "vitest"
import { ALL, COMPARE, seriesFor, pctOfPrevious, biggestDrop, topChannels, stageRows, compareRows, hasAnyCount, withAdClicks, adRows, adTotals } from "../journeyMath"

const stages = [
  { key: "landed", label: "Landed on the Panel" },
  { key: "formStarted", label: "Started signup" },
  { key: "signup", label: "Signed up" },
  { key: "verified", label: "Email verified" },
]
const data = {
  total: { counts: [200, 100, 5, 4] },
  channels: [
    { name: "Reddit", counts: [50, 20, 2, 1] },
    { name: "Quora", counts: [120, 70, 3, 3] },
    { name: "Direct", counts: [30, 10, 0, 0] },
  ],
}

describe("seriesFor", () => {
  it("returns the total for all platforms and for compare", () => {
    expect(seriesFor(data, ALL)).toEqual([200, 100, 5, 4])
    expect(seriesFor(data, COMPARE)).toEqual([200, 100, 5, 4])
    expect(seriesFor(data, undefined)).toEqual([200, 100, 5, 4])
  })

  it("returns one channel's counts by name", () => {
    expect(seriesFor(data, "Quora")).toEqual([120, 70, 3, 3])
  })

  it("returns nothing for an unknown channel or missing data", () => {
    expect(seriesFor(data, "Nope")).toEqual([])
    expect(seriesFor(undefined, ALL)).toEqual([])
  })
})

describe("pctOfPrevious", () => {
  it("is null for the first stage and when the previous count is 0", () => {
    expect(pctOfPrevious([10, 0, 5], 0)).toBeNull()
    expect(pctOfPrevious([10, 0, 5], 2)).toBeNull()
  })

  it("is the share kept from the previous stage", () => {
    expect(pctOfPrevious([200, 100, 5], 1)).toBe(50)
    expect(pctOfPrevious([200, 100, 5], 2)).toBeCloseTo(5)
  })
})

describe("biggestDrop", () => {
  it("names the transition that keeps the lowest share", () => {
    // 200->100 (50%), 100->5 (5%), 5->4 (80%, base under 10 so ignored)
    expect(biggestDrop(stages, [200, 100, 5, 4])).toEqual({ from: "Started signup", to: "Signed up", kept: 0.05, pct: 5 })
  })

  it("ignores transitions whose starting stage has fewer than 10 people", () => {
    expect(biggestDrop(stages, [200, 9, 0, 0])).toEqual({ from: "Landed on the Panel", to: "Started signup", kept: 0.045, pct: 5 })
    expect(biggestDrop(stages, [200, 9, 1, 0])).toEqual({ from: "Landed on the Panel", to: "Started signup", kept: 0.045, pct: 5 })
    expect(biggestDrop(stages, [5, 2, 1, 0])).toBeNull()
  })

  it("is null when nothing is lost", () => {
    expect(biggestDrop(stages, [20, 20, 20, 20])).toBeNull()
  })
})

describe("topChannels and rows", () => {
  it("sorts channels by landed and caps the count", () => {
    expect(topChannels(data.channels).map((c) => c.name)).toEqual(["Quora", "Reddit", "Direct"])
    expect(topChannels(data.channels, 2).map((c) => c.name)).toEqual(["Quora", "Reddit"])
  })

  it("builds single-series rows with the share of the previous stage", () => {
    const rows = stageRows(stages, [200, 100, 5, 4])
    expect(rows[0]).toEqual({ label: "Landed on the Panel", count: 200, prevPct: null })
    expect(rows[1].prevPct).toBe(50)
  })

  it("builds compare rows keyed by channel position", () => {
    const rows = compareRows(stages, topChannels(data.channels, 2))
    expect(rows[0]).toEqual({ label: "Landed on the Panel", ch0: 120, ch1: 50 })
    expect(hasAnyCount(rows, ["ch0", "ch1"])).toBe(true)
    expect(hasAnyCount([{ count: 0 }], ["count"])).toBe(false)
  })
})

describe("ad platform results", () => {
  const withAds = {
    ...data, stages,
    ads: { channels: [
      { name: "Quora", impressions: 10000, clicks: 300, spendInr: 600 },
      { name: "ChatGPT", impressions: 500, clicks: 10, spendInr: 50 },
    ] },
  }

  it("adds Ad clicks as the first stage, also for a platform nobody landed from", () => {
    const out = withAdClicks(withAds)
    expect(out.stages.map((s) => s.key)).toEqual(["adClicks", "landed", "formStarted", "signup", "verified"])
    expect(out.total.counts).toEqual([310, 200, 100, 5, 4])
    expect(out.channels.find((c) => c.name === "Quora").counts).toEqual([300, 120, 70, 3, 3])
    expect(out.channels.find((c) => c.name === "Direct").counts[0]).toBe(0)
    expect(out.channels.find((c) => c.name === "ChatGPT").counts).toEqual([10, 0, 0, 0, 0])
  })

  it("leaves the journey alone without ad results", () => {
    expect(withAdClicks(data)).toBe(data)
    expect(withAdClicks({ ...withAds, ads: null }).stages).toHaveLength(4)
  })

  it("works out cost per sign-up, and never from a missing or zero base", () => {
    const [quora, chatgpt] = adRows(withAds)
    expect(quora).toMatchObject({ signups: 3, ctr: 3, costPerSignup: 200 })
    expect(chatgpt.costPerSignup).toBeNull()
    expect(adTotals([quora, chatgpt])).toMatchObject({ clicks: 310, spendInr: 650, signups: 3 })
    expect(adTotals([quora, { ...chatgpt, spendInr: null }])).toMatchObject({ spendInr: null, costPerSignup: null })
  })
})
