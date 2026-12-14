import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { vi, describe, it, expect, beforeEach } from "vitest"
import { authFetch } from "../../../utils/api"
import { MODULES, findActiveItem } from "../../../components/shell/navConfig"
import LeadImportPage from "../LeadImportPage"
import { follow, setBusiness } from "../leadImportApi"

vi.mock("../../../utils/api", () => ({ authFetch: vi.fn() }))

const person = (id, name, over = {}) => ({
  _id: id, name, email: `${name.split(" ")[0].toLowerCase()}@example.com`, company_name: "Acme",
  business: "", business_unit: "", origin: "skrapp", skrapp_lists: [], upload_lists: [], ...over })
const summary = (over = {}) => ({
  total: 3, by_business: { sfw: 1, cogentix: 1, bimwave: 0, none: 1 }, by_origin: { skrapp: 2, file: 1 },
  skrapp: { configured: true, credits_left: 1200, running: false, last_run_at: "2026-12-13T09:30:00Z", last_new: 4,
    last_error: "", every_minutes: 5, lists: [{ id: "7", name: "Fieldwork buyers", business: "", people: 120 }] }, ...over })
const preview = (over = {}) => ({
  columns: ["Work mail", "Contact email", "Team"], examples: { "Work mail": ["asha@example.com"] },
  fields: [{ key: "email", label: "Email" }, { key: "business", label: "Business unit" }],
  mapping: { email: "Work mail", business: "Team" }, rows: 2,
  summary: { rows: 2, new: 2, already_stored: 0, updated: 0, repeated_in_file: 0, bad_email: 0, shared_mailbox: 0, skipped: 0, skipped_why: {} },
  business_values: [{ value: "Fieldwork", n: 1, business: "sfw" }, { value: "Misc", n: 1, business: null }],
  business_blank: 0, sample: [{ kind: "Person", name: "Asha Rao", email: "asha@example.com", title: "", company: "Acme", business: "sfw" }],
  ...over })

// jsdom draws <dialog> but cannot open it
HTMLDialogElement.prototype.showModal ??= function () { this.open = true }
HTMLDialogElement.prototype.close ??= function () { this.open = false }

let db
const calls = (path, method) => authFetch.mock.calls.filter(([u, o]) =>
  new URL(String(u), "http://x").pathname.endsWith(`/api/lead-import${path}`) && (!method || (o?.method || "GET") === method))
const reply = (status, data) => ({ ok: status < 400, status, json: async () => data })

beforeEach(() => {
  localStorage.clear()
  authFetch.mockReset()
  db = {
    records: { leads: [person("a1", "Asha Rao"), person("b2", "Ben Ola")], total: 2, page: 1, limit: 50, pages: 1 },
    cold: { added: { sfw: 1 }, total: 1, left_out: [{ why: "No business unit", n: 1, names: ["Ben Ola"] }], sending: [] },
    summary: summary(), businessStatus: 200, preview: preview(), job: { status: "done", percent: 100, result: { added: 2, updated: 0, repeated_in_file: 0, skipped: 0, not_saved: 0 } },
  }
  authFetch.mockImplementation(async (url, opts = {}) => {
    const path = new URL(String(url), "http://x").pathname.replace(/^.*\/api\/lead-import/, "")
    const method = opts.method || "GET"
    if (path === "/records") return reply(200, db.records)
    if (path === "/summary") return reply(200, db.summary)
    if (path === "/business") return db.businessStatus === 200 ? reply(200, { updated: JSON.parse(opts.body).ids.length }) : reply(db.businessStatus, { detail: "Server is busy." })
    if (path === "/cold-mail") return db.coldStatus ? reply(db.coldStatus, { detail: "Server is busy." }) : reply(200, db.cold)
    if (path === "/file/preview") return reply(200, db.preview)
    if (path === "/file/import") return reply(200, { job_id: "j1" })
    if (path.startsWith("/jobs/")) return reply(200, db.job)
    return reply(404, { detail: `unexpected ${method} ${path}` })
  })
})

const open = (at = "/admin/campaign/import") => render(<MemoryRouter initialEntries={[at]}><LeadImportPage /></MemoryRouter>)
const upload = () => fireEvent.click(screen.getByRole("button", { name: "Upload file" }))
const drop = () => fireEvent.change(screen.getByLabelText("CSV or Excel file"), { target: { files: [new File(["x"], "people.csv")] } })

describe("Lead Import page", { timeout: 20000 }, () => {
  it("shows the Business unit column on People and saves a change for that person only", async () => {
    open()
    expect(await screen.findByText("Asha Rao")).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: /^Business unit/ })).toBeInTheDocument()
    expect(screen.queryByRole("columnheader", { name: /ICP/ })).toBeNull()
    const select = screen.getByLabelText("Business unit for Asha Rao")
    expect(select).toHaveValue("")
    fireEvent.change(select, { target: { value: "cogentix" } })
    await waitFor(() => expect(calls("/business", "POST")).toHaveLength(1))
    expect(JSON.parse(calls("/business")[0][1].body)).toEqual({ ids: ["a1"], business: "cogentix" })
    expect(screen.getByLabelText("Business unit for Asha Rao")).toHaveValue("cogentix")
    expect(screen.getByLabelText("Business unit for Ben Ola")).toHaveValue("")
  })

  it("puts the old value back and says so when saving fails", async () => {
    db.businessStatus = 500
    open()
    await screen.findByText("Asha Rao")
    fireEvent.change(screen.getByLabelText("Business unit for Asha Rao"), { target: { value: "sfw" } })
    expect(await screen.findByText(/Could not save the Business unit/)).toBeInTheDocument()
    expect(screen.getByText(/Server is busy/)).toBeInTheDocument()
    await waitFor(() => expect(screen.getByLabelText("Business unit for Asha Rao")).toHaveValue(""))
  })

  it("sets the Business unit of the selected people in one go", async () => {
    open()
    await screen.findByText("Asha Rao")
    fireEvent.click(screen.getByLabelText("Select Asha Rao"))
    fireEvent.click(screen.getByLabelText("Select Ben Ola"))
    expect(screen.getByText("2 selected")).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText("Business unit for the selected people"), { target: { value: "bimwave" } })
    fireEvent.click(screen.getByRole("button", { name: "Apply to selected" }))
    await waitFor(() => expect(calls("/business", "POST")).toHaveLength(1))
    expect(JSON.parse(calls("/business")[0][1].body)).toEqual({ ids: ["a1", "b2"], business: "bimwave" })
    await waitFor(() => expect(screen.queryByText("2 selected")).toBeNull())
  })

  it("filters by a count tile and waits for typing to pause before searching", async () => {
    open()
    await screen.findByText("Asha Rao")
    fireEvent.click(screen.getByRole("button", { name: /Not set/ }))
    await waitFor(() => expect(calls("/records").some(([u]) => String(u).includes("business=none"))).toBe(true))
    const before = calls("/records").length
    const box = screen.getByLabelText("Search people")
    fireEvent.change(box, { target: { value: "a" } })
    fireEvent.change(box, { target: { value: "ash" } })
    await waitFor(() => expect(calls("/records").some(([u]) => String(u).includes("search=ash"))).toBe(true))
    expect(calls("/records").length).toBe(before + 1)
    expect(calls("/records").some(([u]) => /search=a(&|$)/.test(String(u)))).toBe(false)
  })

  it("splits a big selection into 500 at a time", async () => {
    const ids = Array.from({ length: 1201 }, (_, i) => `id${i}`)
    expect(await setBusiness(ids, "sfw")).toBe(1201)
    expect(calls("/business", "POST").map(([, o]) => JSON.parse(o.body).ids.length)).toEqual([500, 500, 201])
  })

  it("has no Skrapp on the page, and an old link to that tab shows the people", async () => {
    open("/admin/campaign/import?tab=skrapp")
    expect(await screen.findByText("Asha Rao")).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/skrapp/i)
    expect(screen.queryByLabelText(/skrapp/i)).toBeNull()
  })

  it("opens the upload as a popup over the people, and closes it", async () => {
    open()
    await screen.findByText("Asha Rao")
    expect(screen.queryByRole("dialog")).toBeNull()
    upload()
    const popup = screen.getByRole("dialog", { name: "Upload file" })
    expect(screen.getByText("Asha Rao")).toBeInTheDocument()
    fireEvent(screen.getByLabelText("CSV or Excel file"), new Event("cancel", { bubbles: true })) // file chooser dismissed
    expect(screen.getByRole("dialog")).toBe(popup)
    fireEvent(popup, new Event("cancel", { cancelable: true })) // Escape
    expect(screen.queryByRole("dialog")).toBeNull()
    upload()
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  it("previews an upload, re-reads after a column change, imports and shows the result", async () => {
    open()
    upload()
    drop()
    expect(await screen.findByText(/Torpedo doesn’t know “Misc”/)).toBeInTheDocument()
    expect(calls("/file/import")).toHaveLength(0)
    fireEvent.change(screen.getByLabelText("Column for Email"), { target: { value: "Contact email" } })
    await waitFor(() => expect(calls("/file/preview")).toHaveLength(2))
    expect(JSON.parse(calls("/file/preview")[1][1].body.get("mapping"))).toEqual({ email: "Contact email", business: "Team" })
    fireEvent.change(await screen.findByLabelText("What Misc means"), { target: { value: "cogentix" } })
    await waitFor(() => expect(calls("/file/preview")).toHaveLength(3))
    expect(JSON.parse(calls("/file/preview")[2][1].body.get("icp_map"))).toEqual({ Misc: "cogentix" })
    expect(calls("/file/preview")[2][1].body.get("replace")).toBe("false")
    const importBtn = await screen.findByRole("button", { name: "Import 2 people" })
    await waitFor(() => expect(importBtn).toBeEnabled())
    fireEvent.click(importBtn)
    expect(await screen.findByText("Import finished", {}, { timeout: 5000 })).toBeInTheDocument()
    expect(calls("/file/import")).toHaveLength(1)
    expect(screen.getByText("added")).toBeInTheDocument()
    const before = calls("/records").length
    fireEvent.click(screen.getByRole("button", { name: "Show people" }))
    expect(screen.queryByRole("dialog")).toBeNull()
    await waitFor(() => expect(calls("/records").slice(before).some(([u]) => String(u).includes("origin=file"))).toBe(true))
  })

  it("asks for a Business unit before importing a file that has none", async () => {
    db.preview = preview({ business_values: [], business_blank: 2 })
    open()
    upload()
    drop()
    expect(await screen.findByRole("button", { name: "Choose a Business unit first" })).toBeDisabled()
    fireEvent.change(screen.getByLabelText("Business unit for rows without one"), { target: { value: "sfw" } })
    await waitFor(() => expect(calls("/file/preview")).toHaveLength(2))
    expect(calls("/file/preview").map(([, o]) => o.body.get("default_business"))).toEqual(["", "sfw"])
    await waitFor(() => expect(screen.getByRole("button", { name: "Import 2 people" })).toBeEnabled())
  })

  const pickBothForColdMail = async () => {
    open()
    await screen.findByText("Asha Rao")
    fireEvent.click(screen.getByLabelText("Select all"))
    fireEvent.click(screen.getByRole("button", { name: "Add to cold mail" }))
  }

  it("shows who would be added to cold mail and adds them only on the button", async () => {
    await pickBothForColdMail()
    expect(await screen.findByText("1 person will be added")).toBeInTheDocument()
    expect(screen.getByText("No business unit")).toBeInTheDocument()
    expect(screen.getByText(/Sending is switched off/)).toBeInTheDocument()
    expect(calls("/cold-mail").map(([, o]) => JSON.parse(o.body))).toEqual([{ ids: ["a1", "b2"], apply: false }])
    fireEvent.click(screen.getByRole("button", { name: "Add 1 person" }))
    expect(await screen.findByText("1 person added to cold mail.")).toBeInTheDocument()
    expect(JSON.parse(calls("/cold-mail")[1][1].body)).toEqual({ ids: ["a1", "b2"], apply: true })
    expect(screen.queryByRole("dialog")).toBeNull()
    expect(screen.queryByRole("region", { name: "Selected people" })).toBeNull()
  })

  it("offers no button when nobody can be added, and says so when adding fails", async () => {
    await pickBothForColdMail()
    db.coldStatus = 503
    fireEvent.click(await screen.findByRole("button", { name: "Add 1 person" }))
    expect((await screen.findByRole("alert")).textContent).toMatch(/Nobody was added/)
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }))
    db.coldStatus = 0
    db.cold = { added: {}, total: 0, left_out: [{ why: "Client", n: 2, names: ["Asha Rao", "Ben Ola"] }], sending: [] }
    fireEvent.click(screen.getByRole("button", { name: "Add to cold mail" }))
    expect(await screen.findByText("Nobody can be added")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^Add \d/ })).toBeNull()
  })

  it("takes the same file twice and the newest answer wins", async () => {
    open()
    upload()
    const input = screen.getByLabelText("CSV or Excel file")
    const f = new File(["x"], "people.csv")
    fireEvent.change(input, { target: { files: [f] } })
    fireEvent.change(input, { target: { files: [f] } })
    await waitFor(() => expect(calls("/file/preview")).toHaveLength(2))
    expect(await screen.findByText("people.csv")).toBeInTheDocument()
    expect(screen.getByLabelText("Column for Email")).toBeInTheDocument()
  })

  it("stops following a job once told to", async () => {
    const stopped = vi.fn(() => true)
    expect(await follow("j1", null, stopped)).toBeNull()
    expect(calls("/jobs/j1")).toHaveLength(0)
  })
})

describe("navigation", () => {
  it("lists Lead Import in the Campaign module above Cold Outreach", () => {
    const items = MODULES.find(m => m.key === "campaign").groups.flatMap(g => g.items)
    const labels = items.map(i => i.label)
    expect(labels.indexOf("Lead Import")).toBeGreaterThanOrEqual(0)
    expect(labels.indexOf("Lead Import")).toBeLessThan(labels.indexOf("Cold Outreach"))
    expect(items.find(i => i.label === "Lead Import")).toMatchObject({ icon: "📥", to: "/admin/campaign/import" })
    expect(findActiveItem("/admin/campaign/import").item.label).toBe("Lead Import")
  })
})
