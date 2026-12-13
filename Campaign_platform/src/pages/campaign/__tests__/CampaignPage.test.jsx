import { fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { vi, describe, it, expect, beforeEach } from "vitest"
import { authFetch } from "../../../utils/api"
import CampaignPage from "../CampaignPage"

vi.mock("../../../utils/api", () => ({ authFetch: vi.fn() }))

const labels = { sfw: "Survey Fieldwork", cogentix: "Cogentix Research", bimwave: "BIMwave", needs_icp: "Needs ICP", blocked: "Do not mail" }
const summary = { total: 3, buckets: { sfw: 1, cogentix: 0, bimwave: 0, needs_icp: 1, blocked: 1 }, statuses: {}, reasons: {}, labels, sending_paused: true }
const records = { total: 1, page: 1, pages: 1, records: [
  { _id: "a1", name: "Asha Rao", email: "asha@example.com", email_status: "Valid", company_name: "Acme", campaign_bucket: "needs_icp", suggested_icp: "cogentix" }] }
const preview = (over = {}) => ({
  columns: ["Work mail", "Group"], examples: { "Work mail": "asha@example.com" }, mapping: { email: "Work mail", icp: "Group" }, rows: 2, labels,
  fields: [{ key: "email", label: "Email" }, { key: "linkedin_url", label: "LinkedIn profile" }, { key: "icp", label: "ICP" }],
  summary: { new: 2, already_stored: 0, updated: 0, repeated_in_file: 0, skipped: 0, skipped_why: {}, buckets: { needs_icp: 2 } },
  icp_values: [{ value: "Tier 9", n: 2, icp: null }], icp_blank: 0, sample: [], ...over })

const answers = {}
const calls = path => authFetch.mock.calls.filter(([u]) => String(u).includes(path))
const open = (at = "/admin/campaign") => render(<MemoryRouter initialEntries={[at]}><CampaignPage /></MemoryRouter>)
const drop = () => fireEvent.change(screen.getByLabelText("CSV or Excel file"), { target: { files: [new File(["x"], "leads.csv")] } })

describe("CampaignPage", { timeout: 20000 }, () => {
  beforeEach(() => {
    authFetch.mockReset()
    Object.assign(answers, { "/summary": summary, "/records": records, "/icp": { updated: 1 }, "/upload/preview": preview() })
    authFetch.mockImplementation(async url => {
      const path = String(url).split("?")[0]
      const key = Object.keys(answers).find(k => path.endsWith(`/api/campaign-records${k}`) || path.endsWith(`/leads${k}`))
      return { ok: true, status: 200, json: async () => answers[key] }
    })
  })

  it("shows the buckets and filters the records by the one clicked", async () => {
    open()
    expect(await screen.findByText("Asha Rao")).toBeInTheDocument()
    expect(screen.getByText(/Cold mail is paused/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole("button", { name: /^Survey Fieldwork/ }))
    await waitFor(() => expect(calls("/records?").some(([u]) => u.includes("bucket=sfw"))).toBe(true))
  })

  it("sets the ICP of the chosen records and marks the suggested one", async () => {
    open()
    fireEvent.click(await screen.findByLabelText("Choose Asha Rao"))
    fireEvent.click(screen.getByRole("button", { name: "Cogentix Research (suggested)" }))
    await waitFor(() => expect(calls("/icp")).toHaveLength(1))
    expect(JSON.parse(calls("/icp")[0][1].body)).toEqual({ ids: ["a1"], icp: "cogentix" })
  })

  it("filters by reply status and country, and sends chosen people to Vendor Leads", async () => {
    authFetch.mockImplementation(async url => ({ ok: true, status: 200, json: async () =>
      String(url).includes("bulk-transfer") ? { transferred_count: 1 } : String(url).includes("/summary") ? summary : records }))
    vi.spyOn(window, "confirm").mockReturnValue(true)
    open()
    await screen.findByText("Asha Rao")
    fireEvent.change(screen.getByLabelText("Filter by reply status"), { target: { value: "Positive" } })
    fireEvent.change(screen.getByLabelText("Filter by country"), { target: { value: "India" } })
    await waitFor(() => expect(calls("/records?").some(([u]) => u.includes("lead_status=Positive") && u.includes("location=India"))).toBe(true))
    fireEvent.click(await screen.findByLabelText("Choose Asha Rao"))
    fireEvent.click(screen.getByRole("button", { name: "Vendor Leads" }))
    await waitFor(() => expect(calls("bulk-transfer")).toHaveLength(1))
    expect(JSON.parse(calls("bulk-transfer")[0][1].body)).toEqual({ lead_ids: ["a1"] })
  })

  it("starts a web search, and an old waiting search does not block it", async () => {
    answers["/import/web-search/jobs"] = { jobs: [{ job_id: "old", status: "quota_exceeded", total_imported: 2673, created_at: "2026-09-29T07:42:04", config: { designations: ["BIM Manager"] } }] }
    answers["/import/web-search"] = { success: true, job_id: "new" }
    open("/admin/campaign?tab=find")
    expect(await screen.findByText("BIM Manager")).toBeInTheDocument()
    const go = screen.getByRole("button", { name: "Start search" })
    expect(go).toBeDisabled()
    fireEvent.change(screen.getByLabelText("Job titles"), { target: { value: "Insights Manager" } })
    fireEvent.change(screen.getByLabelText("Countries"), { target: { value: "India" } })
    fireEvent.click(go)
    await waitFor(() => expect(authFetch.mock.calls.some(([u, o]) => String(u).endsWith("/import/web-search") && o?.method === "POST")).toBe(true))
    const sent = JSON.parse(authFetch.mock.calls.find(([u, o]) => String(u).endsWith("/import/web-search") && o)[1].body)
    expect(sent).toMatchObject({ designation: "Insights Manager", countries: ["India"], industries: [] })
  })

  it("previews an upload without saving, and asks what an unknown ICP means", async () => {
    open("/admin/campaign?tab=upload")
    drop()
    expect(await screen.findByText(/doesn’t know the ICP “Tier 9”/)).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Save 2 records" })).toBeEnabled()
    expect(calls("/upload/import")).toHaveLength(0)
    fireEvent.change(screen.getByLabelText(/doesn’t know the ICP/), { target: { value: "sfw" } })
    await waitFor(() => expect(calls("/upload/preview")).toHaveLength(2))
    expect(JSON.parse(calls("/upload/preview")[1][1].body.get("icp_map"))).toEqual({ "Tier 9": "sfw" })
  })

  it("will not save until each person can be recognised", async () => {
    const { summary: _s, icp_values: _i, icp_blank: _b, sample: _x, ...bare } = preview({ mapping: {} })
    answers["/upload/preview"] = bare
    open("/admin/campaign?tab=upload")
    drop()
    expect(await screen.findByText(/Choose the Email or LinkedIn profile column/)).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^Save/ })).toBeNull()
  })

  it("shows which duplicate is kept", async () => {
    const person = (id, email) => ({ _id: id, name: "Ben Ola", email, email_status: "Valid", title: "", company_name: "Acme", business: "BIMwave" })
    answers["/duplicates"] = { people: 1, extra: 1, to_review: 0, page: 1, pages: 1, groups: [
      { how: "linkedin", review: "", icp_conflict: false, keep: { ...person("b1", "ben@acme.com"), other_emails: ["b@acme.com"] },
        records: [person("b1", "ben@acme.com"), person("b2", "b@acme.com")] }] }
    open("/admin/campaign?tab=duplicates")
    const group = await screen.findByRole("article")
    expect(within(group).getByText("Keep").closest("li")).toHaveTextContent("ben@acme.com")
    expect(within(group).getByText(/Also stored: b@acme.com/)).toBeInTheDocument()
  })
})
