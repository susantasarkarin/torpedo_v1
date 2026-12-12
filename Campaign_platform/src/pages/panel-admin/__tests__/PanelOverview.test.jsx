import { render, screen, fireEvent, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { vi, describe, it, expect, beforeEach } from "vitest"
import { authFetch } from "../../../utils/api"
import PanelOverview from "../PanelOverview"

vi.mock("../../../utils/api", () => ({ authFetch: vi.fn() }))

const KEYS = ["landed", "formStarted", "signup", "verified", "membership", "quickDone", "clicked", "completed", "repeat"]
const journey = {
  stages: KEYS.map((key) => ({ key, label: key })),
  total: { counts: [3973, 585, 238, 143, 143, 115, 108, 10, 3] },
  channels: [{ name: "Quora", counts: [964, 170, 124, 72, 72, 58, 53, 4, 2], paid: [962, 170, 124, 72, 72, 58, 53, 4, 2] }, { name: "Direct", counts: [900, 90, 114, 71, 71, 57, 55, 6, 1], paid: [0, 0, 0, 0, 0, 0, 0, 0, 0] }],
  ads: { importedAt: "2026-12-11T06:00:00Z", channels: [
    { name: "Quora", impressions: 207099, clicks: 2025, spendInr: 20464, dataTo: "2026-12-11", importedAt: "2026-12-12T06:00:00" },
    { name: "Facebook", impressions: 11073, clicks: 143, spendInr: 365, dataTo: "2026-11-22" },
  ] },
}
const profileQuestions = { sectionAsked: 27, answered: 19, skipped: 8, left: 0, quickStartAsked: 4 }
const starts30 = {
  tracked: false, trackedFrom: "2026-11-29", profileQuestions,
  steps: [{ key: "sent", label: "Sent into a survey", members: 167, starts: 1106 }, { key: "completed", label: "Completed a survey", members: 23, starts: 41 }, { key: "repeat", label: "2+ completes", members: 8, starts: null }],
  completed: { members: 23, surveys: 41 },
  outcomes: { complete: 41, screened_out: 796, quota_full: 64, no_result: 205 },
  beforeSurvey: { clicks: 831, leftBeforeQuestionPage: 100, leftAtQuestionPage: 20 },
}
const starts7 = {
  ...starts30, tracked: true,
  steps: [{ key: "clicked", label: "Clicked a survey", members: 95, starts: 424 }, { key: "reached", label: "Reached the question page", members: 90, starts: 370 }, { key: "sent", label: "Sent into a survey", members: 85, starts: 360 }, { key: "completed", label: "Completed a survey", members: 13, starts: 24 }, { key: "repeat", label: "2+ completes", members: 4, starts: null }],
  completed: { members: 13, surveys: 24 },
  outcomes: { complete: 24, screened_out: 238, quota_full: 6, no_result: 92 },
  beforeSurvey: { clicks: 424, leftBeforeQuestionPage: 54, leftAtQuestionPage: 10 },
}
const everyone = { total: 619, redeemed: 9, kpis: { members: 619, activeLast7d: 147, activeLast30d: 309 }, countries: [{ code: "IN", members: 429 }, { code: "US", members: 190 }] }
const joined = { total: 238, redeemed: 1, kpis: {}, countries: [{ code: "IN", members: 200 }, { code: "US", members: 38 }] }

const answer = (url) => {
  if (url.includes("/journey")) return journey
  if (url.includes("/start-funnel")) return url.includes("days=7") ? starts7 : starts30
  return url.includes("days=") ? joined : everyone
}
const ok = (json) => ({ ok: true, status: 200, json: async () => json })
const open = async () => {
  render(<MemoryRouter><PanelOverview /></MemoryRouter>)
  await waitFor(() => expect(screen.queryByText("Loading…")).not.toBeInTheDocument())
}
const section = (id) => document.querySelector(`[data-section="${id}"]`)
const row = (id, key) => section(id).querySelector(`[data-step="${key}"]`)

describe("PanelOverview", { timeout: 20000 }, () => {
  beforeEach(() => { authFetch.mockReset(); authFetch.mockImplementation(async (url) => ok(answer(url))) })

  it("has one journey graph, then ads, countries, outcomes and rewards", async () => {
    await open()
    expect([...document.querySelectorAll("[data-section]")].map((s) => s.getAttribute("data-section"))).toEqual(["journey", "ads", "countries", "outcomes", "rewards"])
    for (const label of ["Total members", "New members", "Active members", "Completed a survey", "Cost per sign-up"]) expect(screen.getAllByText(label).length).toBeGreaterThan(0)
    expect(screen.getByText("all members, 41 surveys")).toBeInTheDocument()
  })

  it("shows percentage, people and cost under every step, matching the ad table", async () => {
    await open()
    const at = (kind, key) => section("journey").querySelector(`[data-${kind}="${key}"]`).textContent
    expect(section("journey").querySelectorAll("[data-count]")).toHaveLength(10)
    expect([at("share", "impressions"), at("count", "impressions"), at("cost", "impressions")]).toEqual(["100%", "2,18,172", "₹95per 1,000"])
    expect([at("share", "adClicks"), at("count", "adClicks"), at("cost", "adClicks")]).toEqual(["0.99%", "2,168", "₹9.6"])
    expect([at("share", "landed"), at("count", "landed")]).toEqual(["0.44%", "962"])
    expect([at("share", "membership"), at("count", "membership"), at("cost", "membership")]).toEqual(["0.033%", "72", "₹289"])
    expect(section("journey").querySelector("[data-line]").getAttribute("points").split(" ")).toHaveLength(10)
    expect(screen.getByTestId("ad-results").querySelector('[data-ad="All ad platforms"]')).toHaveTextContent("₹289")
    fireEvent.click(screen.getByRole("button", { name: "% of step before" }))
    expect(at("share", "membership")).toMatch(/^58%/)
    fireEvent.change(screen.getByLabelText("Source"), { target: { value: "Quora" } })
    expect(section("journey").querySelector('[data-share="adClicks"] mark')).toHaveAttribute("data-differs", "lower")
    expect(section("journey")).toHaveTextContent("lower (▼) than the other ad platforms together, with more than 90% confidence")
    fireEvent.change(screen.getByLabelText("Source"), { target: { value: "__all__" } })
    expect(section("journey").querySelector("mark")).toBeNull()
    expect(at("count", "signup")).toBe("238")
    expect(section("journey").querySelector("[data-cost]")).toBeNull()
  })

  it("marks low samples and explains the completed card", async () => {
    await open()
    expect(section("journey").querySelector('[data-cost="completed"]')).toHaveTextContent("₹5,207low sample")
    expect(section("journey").querySelector('[data-cost="membership"]')).not.toHaveTextContent("low sample")
    expect(section("journey")).toHaveTextContent("Of the 23 members who completed a survey, 13 joined earlier and 10 joined in this period, 4 of them from ads.")
  })

  it("counts panelists per country, new and in all, adding up to the totals", async () => {
    await open()
    expect(section("countries").querySelector('[data-country="IN"]')).toHaveTextContent("India20042969%")
    expect(section("countries").querySelector('[data-country="total"]')).toHaveTextContent("Total238619")
  })

  it("shows cost per sign-up and per verified member, with the rest of the sign-ups below", async () => {
    await open()
    const ads = screen.getByTestId("ad-results")
    expect(ads.querySelector('[data-ad="Quora"]')).toHaveTextContent("2,025₹20,464124₹16572₹284")
    expect(ads.querySelector('[data-ad="Facebook"]')).toHaveTextContent("143₹3650—0—")
    expect(ads).toHaveTextContent("last loaded: Quora 12 Dec")
    expect(ads.querySelector('[data-ad="other"]')).toHaveTextContent("Other sources11471")
  })

  it("applies one time frame to every report", async () => {
    await open()
    fireEvent.click(screen.getByRole("button", { name: "7 days" }))
    await screen.findByText("all members, 24 surveys")
    const asked = authFetch.mock.calls.map((c) => c[0]).filter((u) => u.includes("days=7"))
    expect(["journey", "start-funnel", "member-funnel"].every((r) => asked.some((u) => u.includes(r)))).toBe(true)
    expect(row("outcomes", "leftBeforeQuestionPage")).toHaveTextContent("54")
    expect(row("outcomes", "screened_out")).toHaveTextContent("23856%")
    expect(screen.queryByText(/Clicks before the survey are recorded/)).not.toBeInTheDocument()
  })

  it("says why the clicks are missing when the time frame starts before they were recorded", async () => {
    await open()
    expect(row("outcomes", "leftBeforeQuestionPage")).toBeNull()
    expect(screen.getByText(/Of 831 clicks since then, 100 ended before the question page and 20 on it/)).toBeInTheDocument()
  })

  it("keeps the other sections and offers a retry when one report fails", async () => {
    authFetch.mockImplementation(async (url) => (url.includes("/journey") ? { ok: false, status: 502, json: async () => ({}) } : ok(answer(url))))
    render(<MemoryRouter><PanelOverview /></MemoryRouter>)
    await waitFor(() => expect(row("outcomes", "complete")).toBeInTheDocument())
    expect(within(section("journey")).getByRole("alert")).toHaveTextContent("HTTP 502")
    authFetch.mockImplementation(async (url) => ok(answer(url)))
    fireEvent.click(within(section("journey")).getByRole("button", { name: "Try again" }))
    await waitFor(() => expect(section("journey").querySelector('[data-count="signup"]')).toHaveTextContent("124"))
  })

  it("says when the numbers are the last good ones", async () => {
    authFetch.mockImplementation(async (url) => ok({ ...answer(url), stale: url.includes("/journey"), asOf: "2026-12-11T05:00:00Z" }))
    await open()
    expect(screen.getByRole("status")).toHaveTextContent("The Panel is slow to answer right now")
  })
})
