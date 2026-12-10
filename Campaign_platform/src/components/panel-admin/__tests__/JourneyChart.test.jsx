import { render, screen, fireEvent, waitFor } from "@testing-library/react"
import { vi, describe, it, expect, beforeEach } from "vitest"
import { authFetch } from "../../../utils/api"
import JourneyChart from "../JourneyChart"

vi.mock("../../../utils/api", () => ({ authFetch: vi.fn() }))
// recharts' ResponsiveContainer observes its box; jsdom has no ResizeObserver.
globalThis.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} }

const body = {
  days: 30,
  country: "",
  stages: [
    { key: "landed", label: "Landed on the Panel" },
    { key: "formStarted", label: "Started signup" },
    { key: "signup", label: "Signed up" },
  ],
  total: { counts: [200, 100, 5] },
  channels: [
    { name: "Quora", counts: [120, 70, 3] },
    { name: "Reddit", counts: [80, 30, 2] },
  ],
}

const respond = (json) => authFetch.mockResolvedValue({ ok: true, status: 200, json: async () => json })

describe("JourneyChart", () => {
  beforeEach(() => { authFetch.mockReset() })

  it("fetches the 30-day journey and names the biggest drop", async () => {
    respond(body)
    render(<JourneyChart />)
    expect(await screen.findByTestId("journey-drop")).toHaveTextContent("Biggest drop: Started signup → Signed up (5% kept)")
    expect(authFetch.mock.calls[0][0]).toContain("/api/panel-admin/journey?days=30&country=")
  })

  it("refetches for another time frame", async () => {
    respond(body)
    render(<JourneyChart />)
    await screen.findByTestId("journey-drop")
    fireEvent.click(screen.getByRole("button", { name: "All time" }))
    await waitFor(() => expect(authFetch).toHaveBeenCalledTimes(2))
    expect(authFetch.mock.calls[1][0]).toContain("/api/panel-admin/journey?days=0&country=")
  })

  it("hides the drop sentence in compare mode", async () => {
    respond(body)
    render(<JourneyChart />)
    await screen.findByTestId("journey-drop")
    fireEvent.change(screen.getByLabelText("Platform"), { target: { value: "__compare__" } })
    expect(screen.queryByTestId("journey-drop")).not.toBeInTheDocument()
  })

  it("shows the empty state when nothing landed in the time frame", async () => {
    respond({ ...body, total: { counts: [0, 0, 0] }, channels: [] })
    render(<JourneyChart />)
    expect(await screen.findByText("No data for this time frame")).toBeInTheDocument()
  })

  it("shows the error in an alert when the request fails", async () => {
    authFetch.mockResolvedValue({ ok: false, status: 502, json: async () => ({}) })
    render(<JourneyChart />)
    expect(await screen.findByRole("alert")).toHaveTextContent("HTTP 502")
  })
})
