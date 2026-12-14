import { fireEvent, render, screen } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { vi, it, expect, beforeEach } from "vitest"
import { authFetch } from "../../../utils/api"
import Leads from "../Leads"

vi.mock("../../../utils/api", () => ({ authFetch: vi.fn() }))

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem("session_id", "s")
  authFetch.mockReset()
  authFetch.mockResolvedValue({ ok: true, status: 200, json: async () => ({
    leads: [{ _id: "a1", name: "Asha Rao", email: "asha@example.com", company_name: "Acme", classification_basket: "A" }],
    total: 1, pages: 1 }) })
})

it("has no ICP column, also for someone who saved it as shown, and does not offer it under Columns", async () => {
  localStorage.setItem("sales_leads_col_widths:visible", JSON.stringify(["lead", "icp", "status"]))
  render(<MemoryRouter><Leads /></MemoryRouter>)
  await screen.findByText("Asha Rao")
  expect(screen.getByRole("columnheader", { name: /Status/ })).toBeTruthy()
  expect(screen.queryByRole("columnheader", { name: /ICP/ })).toBeNull()
  fireEvent.click(screen.getByRole("button", { name: /Columns/ }))
  expect(screen.getByLabelText("Fit Tier")).toBeTruthy()
  expect(screen.queryByLabelText(/ICP/)).toBeNull()
})
