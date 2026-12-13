import { buildApiUrl } from "../../config"
import { authFetch } from "../../utils/api"

const url = (path, params) => {
  const q = new URLSearchParams(Object.entries(params || {}).filter(([, v]) => v !== "" && v != null && v !== false)).toString()
  return buildApiUrl(`/api/campaign-records${path}${q ? `?${q}` : ""}`)
}

async function read(res) {
  const body = await res.json().catch(() => null)
  if (res.ok) return body
  const detail = typeof body?.detail === "string" ? body.detail : null
  throw new Error(detail || (res.status === 413 ? "The file is too large." : "Torpedo did not answer. Try again in a minute."))
}

export const get = async (path, params) => read(await authFetch(url(path, params)))
export const post = async (path, data) => read(await authFetch(url(path), {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) }))

/** The lead routes outside /campaign-records; sends `data` when it is given. */
export const leads = async (path, data, method = "POST") => read(await authFetch(buildApiUrl(`/leads${path}`),
  data ? { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) } : undefined))
export const toVendorLeads = async ids => read(await authFetch(buildApiUrl("/vendor-leads/bulk-transfer-from-ai-database"), {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ lead_ids: ids }) }))

export async function sendFile(path, file, choices) {
  const form = new FormData()
  form.append("file", file)
  Object.entries(choices).forEach(([k, v]) => form.append(k, typeof v === "object" ? JSON.stringify(v) : String(v)))
  return read(await authFetch(url(path), { method: "POST", body: form }))
}

export async function download(params) {
  const res = await authFetch(url("/export.csv", params))
  if (!res.ok) await read(res)
  const a = document.createElement("a")
  a.href = URL.createObjectURL(await res.blob())
  a.download = `campaign ${params.bucket || "all records"} ${new Date().toISOString().slice(0, 10)}.csv`
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 10000)
}

/** Follows a background job until it ends; resolves with its result. */
export async function follow(jobId, onPercent) {
  let misses = 0
  for (;;) {
    await new Promise(r => setTimeout(r, 1500))
    let job
    try {
      job = await get(`/jobs/${jobId}`)
      misses = 0
    } catch (e) {
      if (++misses > 8) throw e
      continue
    }
    if (job.status === "done") return job.result
    if (job.status === "failed") throw new Error(job.error)
    onPercent?.(job.percent || 0)
  }
}

export const n = v => Number(v || 0).toLocaleString("en-IN")
export const BRANDS = [["sfw", "Survey Fieldwork"], ["cogentix", "Cogentix Research"], ["bimwave", "BIMwave"]]
export const SENIORITY = ["Owner", "Founder", "CXO", "Partner", "VP", "Director", "Manager", "Senior", "Entry"]
export const COUNTRIES = ["Argentina", "Australia", "Austria", "Belgium", "Brazil", "Canada", "Chile", "China", "Colombia", "Denmark",
  "Egypt", "Finland", "France", "Germany", "Hong Kong", "India", "Indonesia", "Ireland", "Israel", "Italy", "Japan", "Kenya",
  "Malaysia", "Mexico", "Netherlands", "New Zealand", "Nigeria", "Norway", "Peru", "Philippines", "Poland", "Portugal",
  "Saudi Arabia", "Singapore", "South Africa", "South Korea", "Spain", "Sweden", "Switzerland", "Thailand", "Turkey", "UAE",
  "United Kingdom", "United States", "Vietnam"]
export const WAITING = [
  ["needs_icp", "Needs ICP", "No ICP yet. Choose one to place them."],
  ["check_email", "Email check", "ICP is set, the address is not verified."],
  ["no_email", "No email", "ICP is set, there is no address."],
  ["mailed_other", "Mailed by another brand", "Kept out so one person hears from one brand."],
  ["blocked", "Do not mail", "Clients, vendors, bounced, unsubscribed."],
]
