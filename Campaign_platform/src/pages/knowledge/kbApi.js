import { buildApiUrl } from "../../config"
import { authFetch } from "../../utils/api"

// Client for the Knowledge Base API (/api/kb).

const errorFrom = async (res) => {
  const data = await res.json().catch(() => ({}))
  const detail = typeof data.detail === "string" ? data.detail : null
  return new Error(detail || `Request failed (${res.status})`)
}

async function kbGet(path, params) {
  const qs = params ? new URLSearchParams(
    Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== "")
  ).toString() : ""
  const res = await authFetch(buildApiUrl(`/api/kb${path}${qs ? `?${qs}` : ""}`))
  if (!res.ok) throw await errorFrom(res)
  return res.json()
}

async function kbPost(path, body) {
  const res = await authFetch(buildApiUrl(`/api/kb${path}`), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw await errorFrom(res)
  return res
}

export const EMPTY_FILTERS = { doc_type: [], source: "", project: "", counterparty: "", year_from: "", year_to: "" }

// Drop empty values so the backend only sees the filters the user set.
export function cleanFilters(f = {}) {
  const out = {}
  if (f.doc_type?.length) out.doc_type = f.doc_type.join(",")
  if (f.source) out.source = f.source
  if (f.project?.trim()) out.project = f.project.trim()
  if (f.counterparty?.trim()) out.counterparty = f.counterparty.trim()
  if (f.year_from) out.year_from = Number(f.year_from)
  if (f.year_to) out.year_to = Number(f.year_to)
  return out
}

export const kbHealth = () => kbGet("/health")
export const kbFacets = () => kbGet("/facets")
export const kbSearch = (q, filters, { k = 20, mode = "hybrid" } = {}) =>
  kbGet("/search", { q, k, mode, ...cleanFilters(filters) })
export const kbDocument = (docId) => kbGet(`/document/${encodeURIComponent(docId)}`)
// Ask and Draft are queued for Claude: both return {job_id, status, citations, queued_at}.
export const kbAsk = async (question, filters, k = 12) =>
  (await kbPost("/ask", { question, filters: cleanFilters(filters), k })).json()
export const kbDraft = async (kind, brief, filters, k = 12) =>
  (await kbPost("/draft", { kind, brief, filters: cleanFilters(filters), k })).json()
export const kbJob = (jobId) => kbGet(`/jobs/${encodeURIComponent(jobId)}`)
export const kbJobs = (limit = 20) => kbGet("/jobs", { limit })

export async function kbExportDocx({ title, markdown, kind }) {
  const res = await kbPost("/export/docx", { title, markdown, kind })
  const blob = await res.blob()
  const cd = res.headers.get("Content-Disposition") || ""
  const m = cd.match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/i)
  const name = m ? decodeURIComponent(m[1]) : `${(title || "draft").replace(/[^\w\- ]+/g, "").trim() || "draft"}.docx`
  const url = URL.createObjectURL(blob)
  const a = document.createElement("a")
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

// "email_thread" -> "Email thread"
const LABELS = { email_thread: "Email thread", outreach_template: "Outreach template" }
export function humanize(value) {
  if (!value) return ""
  if (LABELS[value]) return LABELS[value]
  const s = String(value).replace(/[_-]+/g, " ").trim()
  return s.charAt(0).toUpperCase() + s.slice(1)
}

export function citationText(d) {
  const bits = [d.title || "Untitled"]
  const meta = [humanize(d.doc_type), d.year].filter(Boolean).join(", ")
  if (meta) bits.push(`(${meta})`)
  let s = bits.join(" ")
  if (d.source_rel) s += ` — ${d.source_rel}`
  return s
}
