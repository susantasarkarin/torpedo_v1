import { describe, it, expect } from "vitest"
import { ALL, COMPARE, seriesFor, pctOfPrevious, biggestDrop, topChannels, stageRows, compareRows, hasAnyCount } from "../journeyMath"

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
