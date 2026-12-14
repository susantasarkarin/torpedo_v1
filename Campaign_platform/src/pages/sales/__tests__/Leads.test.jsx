import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { vi, it, expect, beforeEach } from "vitest"
import { authFetch } from "../../../utils/api"
import Leads from "../Leads"

vi.mock("../../../utils/api", () => ({ authFetch: vi.fn() }))

const reply = (status, data) => ({ ok: status < 400, status, json: async () => data })
const listCalls = () => authFetch.mock.calls.map(([u]) => new URL(String(u), "http://x")).filter(u => u.pathname.endsWith("/leads"))
let saveStatus

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem("session_id", "s")
  saveStatus = 200
  authFetch.mockReset()
  authFetch.mockImplementation(async url => String(url).includes("/api/lead-import/business")
    ? reply(saveStatus, saveStatus === 200 ? { updated: 1 } : { detail: "Server is busy." })
    : reply(200, { total: 2, pages: 1, leads: [
      { _id: "a1", name: "Asha Rao", email: "asha@example.com", company_name: "Acme", business_unit: "sfw" },
      { _id: "b2", name: "Ben Ola", email: "ben@example.com", company_name: "Acme", business_unit: "" }] }))
})

const open = async () => {
  render(<MemoryRouter><Leads /></MemoryRouter>)
  await screen.findByText("Asha Rao")
}

it("shows Business unit, not ICP, also for someone who had ICP on", async () => {
  localStorage.setItem("sales_leads_col_widths:visible", JSON.stringify(["lead", "icp", "status"]))
  await open()
  expect(screen.getByRole("columnheader", { name: /Business unit/ })).toBeTruthy()
  expect(screen.getByLabelText("Business unit for Asha Rao").value).toBe("sfw")
  expect(screen.getByLabelText("Business unit for Ben Ola").value).toBe("")
  expect(screen.queryByRole("columnheader", { name: /ICP/ })).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: /Columns/ }))
  expect(screen.getByLabelText("Fit Tier")).toBeTruthy()
  expect(screen.queryByLabelText(/ICP/)).toBeNull()
})

it("filters by Business unit and clears it", async () => {
  await open()
  fireEvent.click(screen.getByRole("button", { name: /Filters/ }))
  expect(screen.queryByLabelText(/ICP/)).toBeNull()
  fireEvent.change(screen.getByLabelText("Business unit"), { target: { value: "none" } })
  await waitFor(() => expect(listCalls().at(-1).searchParams.get("business")).toBe("none"))
  fireEvent.click(screen.getByRole("button", { name: "Clear" }))
  await waitFor(() => expect(listCalls().at(-1).searchParams.has("business")).toBe(false))
})

it("saves a change for that person only, and puts it back when saving fails", async () => {
  await open()
  const ben = screen.getByLabelText("Business unit for Ben Ola")
  fireEvent.change(ben, { target: { value: "cogentix" } })
  await waitFor(() => expect(ben.disabled).toBe(false))
  expect(ben.value).toBe("cogentix")
  const save = authFetch.mock.calls.find(([u]) => String(u).includes("/business"))
  expect(JSON.parse(save[1].body)).toEqual({ ids: ["b2"], business: "cogentix" })

  saveStatus = 500
  fireEvent.change(ben, { target: { value: "bimwave" } })
  expect((await screen.findByRole("alert")).textContent).toMatch(/put back/)
  expect(ben.value).toBe("cogentix")
})
