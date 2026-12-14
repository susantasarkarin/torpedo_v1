import { buildApiUrl } from "../../config"
import { authFetch } from "../../utils/api"

const url = (path, params) => {
  const q = new URLSearchParams(Object.entries(params || {}).filter(([, v]) => v !== "" && v != null && v !== false)).toString()
  return buildApiUrl(`/api/lead-import${path}${q ? `?${q}` : ""}`)
}

async function read(res) {
  const body = await res.json().catch(() => null)
  if (res.ok) return body
  const detail = typeof body?.detail === "string" ? body.detail : null
  throw new Error(detail || (res.status === 413 ? "The file is too large." : "Torpedo did not answer. Try again in a minute."))
}

const json = (method, path, data) => authFetch(url(path), {
  method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) })

export const get = async (path, params) => read(await authFetch(url(path, params)))
export const post = async (path, data) => read(await json("POST", path, data))

export async function sendFile(path, file, choices) {
  const form = new FormData()
  form.append("file", file)
  Object.entries(choices).forEach(([k, v]) => form.append(k, typeof v === "object" ? JSON.stringify(v) : String(v)))
  return read(await authFetch(url(path), { method: "POST", body: form }))
}

/** Follows a background job until it ends; resolves with its result.
 *  Stops quietly (resolves null) once isStopped() is true, e.g. after unmount. */
export async function follow(jobId, onPercent, isStopped = () => false) {
  let misses = 0
  let wait = 400
  for (;;) {
    await new Promise(r => setTimeout(r, wait))
    wait = 1500
    if (isStopped()) return null
    let job
    try {
      job = await get(`/jobs/${jobId}`)
      misses = 0
    } catch (e) {
      if (++misses > 8) throw e
      continue
    }
    if (isStopped()) return null
    if (job.status === "done") return job.result
    if (job.status === "failed") throw new Error(job.error || "The import failed.")
    onPercent?.(job.percent || 0)
  }
}

export const n = v => Number(v || 0).toLocaleString("en-IN")
export const UNITS = [["sfw", "Survey Fieldwork"], ["cogentix", "Cogentix Research"], ["bimwave", "BIMwave"]]
export const MAX_IDS = 500

// accepts a key (sfw) or a stored label (Survey Fieldwork) and gives the key, or ""
export const unitKey = v => {
  const s = String(v || "").trim().toLowerCase()
  const hit = UNITS.find(([k, l]) => k === s || l.toLowerCase() === s)
  return hit ? hit[0] : ""
}

/** Sets the business unit of the given people, 500 at a time. Resolves with
 *  how many were updated; on a failure the error carries `.done` (saved so far). */
export async function setBusiness(ids, business) {
  let done = 0
  for (let i = 0; i < ids.length; i += MAX_IDS) {
    try {
      const r = await post("/business", { ids: ids.slice(i, i + MAX_IDS), business })
      done += r?.updated ?? 0
    } catch (e) {
      e.done = done
      throw e
    }
  }
  return done
}

/** Who would be added to their unit's cold mail campaign, or with apply = true adds
 *  them, 500 at a time. On a failure the error carries `.done` (added so far). */
export async function coldMail(ids, apply) {
  const out = { added: {}, total: 0, left_out: [], sending: [] }
  for (let i = 0; i < ids.length; i += MAX_IDS) {
    let r
    try {
      r = await post("/cold-mail", { ids: ids.slice(i, i + MAX_IDS), apply })
    } catch (e) {
      e.done = apply ? out.total : 0
      throw e
    }
    out.total += r.total
    out.sending = r.sending
    Object.entries(r.added).forEach(([k, v]) => { out.added[k] = (out.added[k] || 0) + v })
    r.left_out.forEach(x => {
      const same = out.left_out.find(o => o.why === x.why)
      if (same) { same.n += x.n; same.names = [...same.names, ...x.names].slice(0, 5) } else out.left_out.push({ ...x })
    })
  }
  return out
}
