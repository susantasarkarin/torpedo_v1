import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import { afterEach, beforeEach, expect, it, vi } from "vitest"

const calls = []
const person = { id: "c1", name: "Asha Rao", emails: ["a@x.com"], phones: ["+919876543210"], stage: "new", job_id: "data-analyst", applied_for: "Application: Data Analyst",
  files: [{ id: "f1", filename: "Asha.docx" }], resume_text: "RESUME BODY", profile: { skills: ["SQL"], experience_years: 2, education: [{ level: "Bachelor's", degree: "BSc", subject: null, institution: null, start: null, end: "2022", marks: "8.4 CGPA", marks_percent: 84 }],
    work: [{ company: "Acme", title: "Analyst", type: "full-time", start: "2020-01", end: "2021-12", current: false, months: 24, duties: ["Ran trackers"], achievements: [], tools: ["Excel"] }],
    gaps: [{ from: "2022-01", to: "2023-01", months: 12 }], past_companies: ["Acme"], current_ctc: "50k per month", current_ctc_lpa: 6, languages: [{ language: "Hindi", level: null }] }, profile_status: "done",
  fit: 80, fit_job: "data-analyst", fit_reason: "Strong SQL.", first_applied_at: "2026-12-30T10:00:00Z", last_applied_at: "2026-12-30T10:00:00Z", applications: 1,
  history: [{ at: "2026-12-30T10:00:00Z", by: "Torpedo", text: "Applied" }], notes: [], links: ["https://linkedin.com/in/asha"], employee_id: null,
  applied: [{ id: "m1", subject: "Application: Data Analyst", body: "Hello", received_at: "2026-12-30T10:00:00Z", folder: "trash" }] }
const answers = {
  "/overview": { stages: { new: 1, shortlisted: 0, interview: 0, offer: 0, hired: 0, rejected: 0, past: 2 }, total: 3, this_week: 1, jobs: [{ id: "data-analyst", title: "Data Analyst", n: 1 }], no_job: 0, interviews: [],
    latest: [person], review: 2, check: 0, reading: 1, employees: 0, mailbox: { last_ok: "2027-01-01T05:00:00Z", error: null } },
  "/review": { rows: [{ id: "m9", subject: "Part-time", from: "t@x.com", received_at: "2026-12-30T10:00:00Z", snippet: "hi", filenames: [] }] },
  "/jobs": { rows: [{ id: "data-analyst", title: "Data Analyst", status: "open", stages: { new: 1 }, keywords: ["data analyst"] }] },
  "/candidates": { rows: [person], total: 1 }, "/candidates/c1": person, "/employees": { rows: [{ id: "e1", name: "Ravi", files: [], joined_on: "2026-01-05", left_on: null }] },
}
vi.mock("../../../utils/api", () => ({
  authFetch: vi.fn(async (u, o = {}) => {
    const path = new URL(u, "http://x").pathname.replace("/api/hr", "")
    calls.push([o.method || "GET", path, o.body && typeof o.body === "string" ? JSON.parse(o.body) : null, u])
    return { ok: true, json: async () => answers[path] || person }
  }) }))

import CandidateDetail from "../CandidateDetail"
import Candidates from "../Candidates"
import Employees from "../Employees"
import HrOverview from "../HrOverview"
import Jobs from "../Jobs"
import Pipeline from "../Pipeline"
import { dateTime, istInput } from "../hrApi"

const show = (el, at = "/", path = "*") => render(<MemoryRouter initialEntries={[at]}><Routes><Route path={path} element={el} /></Routes></MemoryRouter>)
beforeEach(() => { calls.length = 0 })
afterEach(cleanup)

it("overview shows counts and lets a person decide unclear mail", async () => {
  show(<HrOverview />)
  await screen.findByText("Asha Rao")
  fireEvent.click(screen.getByText("2 emails need your decision"))
  fireEvent.click(await screen.findByText("Yes"))
  await waitFor(() => expect(calls).toContainEqual(["POST", "/review/m9", { applicant: true }, expect.anything()]))
})

it("candidate list sends its filters", async () => {
  show(<Candidates />, "/?stage=new")
  await screen.findByText("Asha Rao")
  fireEvent.change(screen.getByLabelText("Role"), { target: { value: "data-analyst" } })
  await waitFor(() => expect(calls.some(c => c[3].includes("stage=new") && c[3].includes("job=data-analyst"))).toBe(true))
})

it("candidate page shows the resume, and sends nothing with blanks left in", async () => {
  show(<CandidateDetail />, "/c/c1", "/c/:id")
  await screen.findByText("RESUME BODY")
  screen.getByText("BSc")
  screen.getByText("Jan 2020 to Dec 2021 (2 yrs)")
  screen.getByText("50k per month (6 LPA)")
  screen.getByText(/No job listed from Jan 2022/)
  fireEvent.click(screen.getByText("Email", { selector: "button" }))
  fireEvent.change(await screen.findByLabelText("Start from"), { target: { value: "offer" } })
  expect(screen.getByText("Send")).toBeDisabled()
  fireEvent.change(screen.getByLabelText("Start from"), { target: { value: "reject" } })
  expect(screen.getByText("Send")).not.toBeDisabled()
  expect(calls.some(c => c[1].endsWith("/email"))).toBe(false)
})

it("editing sends only what changed", async () => {
  show(<CandidateDetail />, "/c/c1", "/c/:id")
  await screen.findByText("RESUME BODY")
  fireEvent.click(screen.getByText("Edit"))
  fireEvent.change(await screen.findByLabelText("Expected CTC"), { target: { value: "9 LPA" } })
  fireEvent.change(screen.getByLabelText("Company"), { target: { value: "Acme Ltd" } })
  fireEvent.click(screen.getByText("Save"))
  await waitFor(() => expect(calls.some(c => c[0] === "PATCH")).toBe(true))
  const body = calls.find(c => c[0] === "PATCH")[2]
  expect(Object.keys(body).sort()).toEqual(["expected_ctc", "work"])
  expect(body.work[0]).toMatchObject({ company: "Acme Ltd", start: "2020-01" })
})

it("pipeline moves a card from its menu", async () => {
  show(<Pipeline />)
  const menu = (await screen.findAllByLabelText("Stage of Asha Rao"))[0]
  fireEvent.change(menu, { target: { value: "offer" } })
  await waitFor(() => expect(calls).toContainEqual(["PATCH", "/candidates/c1", { stage: "offer" }, expect.anything()]))
})

it("jobs and employees open", async () => {
  show(<Jobs />)
  await screen.findByText("Data Analyst")
  cleanup()
  show(<Employees />)
  fireEvent.click(await screen.findByText("Ravi"))
  await screen.findByText("Documents")
})

it("times are Indian time both ways", () => {
  expect(istInput("2027-01-05T05:30")).toBe("2027-01-05T11:00")
  expect(dateTime("2027-01-05T05:30")).toMatch(/5 Jan 2027, 11:00/)
})
