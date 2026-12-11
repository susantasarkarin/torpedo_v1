import { useCallback, useEffect, useState } from "react"
import { buildApiUrl } from "../../../config"
import { authFetch } from "../../../utils/api"

export const fmt = (n) => (typeof n === "number" ? Math.round(n).toLocaleString("en-IN") : "—")
export const inr = (n) => (typeof n === "number" ? `₹${Math.round(n).toLocaleString("en-IN")}` : "—")
export const day = (iso) => {
  const d = new Date(`${String(iso || "").slice(0, 10)}T00:00:00`)
  return Number.isNaN(d.getTime()) ? "—" : d.toLocaleDateString("en-IN", { day: "numeric", month: "short" })
}

/** One report. The last answer stays on screen (dimmed) while another time frame loads. */
export function useReport(path) {
  const [state, setState] = useState({ path: null, data: null, error: null })
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let off = false
    if (!path) return undefined
    authFetch(buildApiUrl(path), { headers: { Authorization: localStorage.getItem("session_id") } })
      .then(async (r) => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json() })
      .then((data) => { if (!off) setState({ path, data, error: null }) })
      .catch((e) => { if (!off) setState({ path, data: null, error: e.message || "no answer" }) })
    return () => { off = true }
  }, [path, attempt])
  const retry = useCallback(() => { setState((s) => ({ ...s, path: null, error: null })); setAttempt((n) => n + 1) }, [])
  return { data: state.data, error: state.path === path ? state.error : null, loading: Boolean(path) && state.path !== path, retry }
}

// Two columns that stack when there is no room for both.
export const columns = (min = 360) => ({ display: "grid", gridTemplateColumns: `repeat(auto-fit, minmax(min(100%, ${min}px), 1fr))`, gap: "2rem 3rem", alignItems: "start" })
