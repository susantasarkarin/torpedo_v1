import { buildApiUrl } from "../../config"
import { authFetch } from "../../utils/api"

const url = (path, params) => {
  const q = new URLSearchParams(Object.entries(params || {}).filter(([, v]) => v !== "" && v != null && v !== false)).toString()
  return buildApiUrl(`/api/hr${path}${q ? `?${q}` : ""}`)
}

async function fail(res) {
  const body = await res.json().catch(() => null)
  throw new Error(typeof body?.detail === "string" ? body.detail : "Torpedo did not answer. Try again in a minute.")
}
const read = async res => (res.ok ? res.json() : fail(res))

const send = (method, path, data) => authFetch(url(path), {
  method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(data || {}) }).then(read)

export const get = (path, params) => authFetch(url(path, params)).then(read)
export const post = (path, data) => send("POST", path, data)
export const patch = (path, data) => send("PATCH", path, data)
export const put = (path, data) => send("PUT", path, data)
export const del = path => send("DELETE", path)
export const upload = (path, form) => authFetch(url(path), { method: "POST", body: form }).then(read)

export async function blobUrl(path, params) {
  const res = await authFetch(url(path, params))
  if (!res.ok) await fail(res)
  return URL.createObjectURL(await res.blob())
}

export async function save(path, filename, params) {
  const href = await blobUrl(path, params)
  const a = document.createElement("a")
  a.href = href
  a.download = filename
  a.click()
  setTimeout(() => URL.revokeObjectURL(href), 10000)
}

export const STAGES = [["new", "New"], ["shortlisted", "Shortlisted"], ["interview", "Interview"], ["offer", "Offer"],
  ["hired", "Hired"], ["rejected", "Rejected"], ["past", "Past applicants"]]
export const STAGE_TONE = { new: "is-info", shortlisted: "is-primary", interview: "is-warning", offer: "is-warning", hired: "is-success", rejected: "is-danger", past: "" }
export const stageName = s => STAGES.find(([k]) => k === s)?.[1] || s

const IST = { timeZone: "Asia/Kolkata" }
const asUtc = v => new Date(/Z$/.test(v) ? v : `${v}Z`)
export const date = v => (v ? asUtc(v).toLocaleDateString("en-IN", { ...IST, day: "numeric", month: "short", year: "numeric" }) : "–")
export const dateTime = v => (v ? asUtc(v).toLocaleString("en-IN", { ...IST, day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit" }) : "–")
// a calendar day typed by a person (2027-01-15) has no time zone
export const plainDay = v => (v ? new Date(`${v}T00:00:00Z`).toLocaleDateString("en-IN", { timeZone: "UTC", day: "numeric", month: "short", year: "numeric" }) : "–")
/** UTC time -> value of a datetime-local field, in Indian time */
export const istInput = v => (v ? new Date(asUtc(v).getTime() + 330 * 60000).toISOString().slice(0, 16) : "")
export const years = v => (v == null ? "–" : v === 0 ? "Fresher" : `${v} yr${v === 1 ? "" : "s"}`)
export const months = m => (m == null ? "" : m < 12 ? `${m} month${m === 1 ? "" : "s"}` : `${Math.floor(m / 12)} yr${m < 24 ? "" : "s"}${m % 12 ? ` ${m % 12} mo` : ""}`)
/** "2022-07" -> "Jul 2022"; "2022" stays */
export const ym = v => (!v ? "" : v.length < 7 ? v : new Date(`${v}-01T00:00:00Z`).toLocaleDateString("en-IN", { timeZone: "UTC", month: "short", year: "numeric" }))
export const ctc = (p, k) => (!p[k] ? "Not stated" : p[`${k}_lpa`] && !/lpa/i.test(p[k]) ? `${p[k]} (${p[`${k}_lpa`]} LPA)` : p[k])
export const fitTone = f => (f >= 60 ? "is-success" : f >= 40 ? "is-warning" : "")
export const FACTS = [["headline", "Headline"], ["city", "City"], ["state", "State"], ["country", "Country"], ["current_ctc", "Current CTC"], ["expected_ctc", "Expected CTC"],
  ["notice_period", "Notice period"], ["available_from", "Available from"], ["relocation", "Relocation"], ["work_mode", "Work mode"]]
