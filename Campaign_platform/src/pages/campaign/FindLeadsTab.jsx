/** Searches the web for people and adds them to the records. The search runs on
 *  the server, so leaving this page does not stop it. */
import { useCallback, useEffect, useState } from "react"
import Button from "../../components/ui/Button"
import { L, Th } from "../../components/ui/ListTable"
import { formatDate } from "../../utils/format"
import { notify } from "../../utils/notify"
import { COUNTRIES, SENIORITY, leads, n } from "./campaignApi"

const LIVE = ["running", "pending"]
const WAITS = ["paused", "quota_exceeded"] // starts again by itself unless it is stopped
const SAYS = { running: "Searching", pending: "Starting", paused: "Paused", quota_exceeded: "Waiting, daily search limit reached",
  completed: "Finished", stopped: "Stopped", failed: "Failed", api_error: "Failed, the search service refused the request" }
const BLANK = { designation: "", countries: [], seniorities: [], industries: "", custom_query: "" }

function Several({ label, options, value, onChange }) {
  return (
    <div className="cmp-several">
      <label><span>{label}</span>
        <select value="" onChange={e => onChange([...value, e.target.value])}>
          <option value="">{value.length ? "Add another" : "Any"}</option>
          {options.filter(o => !value.includes(o)).map(o => <option key={o} value={o}>{o}</option>)}
        </select>
      </label>
      {value.length > 0 && <div className="cmp-chips">{value.map(v => (
        <button key={v} type="button" aria-label={`Remove ${v}`} onClick={() => onChange(value.filter(x => x !== v))}>{v} ×</button>))}</div>}
    </div>
  )
}

export default function FindLeadsTab({ onFound, onShowRecords }) {
  const [form, setForm] = useState(BLANK)
  const [jobs, setJobs] = useState(null)
  const [now, setNow] = useState(null)
  const [error, setError] = useState("")
  const [busy, setBusy] = useState("")

  const load = useCallback(async () => {
    try {
      const d = await leads("/import/web-search/jobs?limit=10")
      setJobs(d.jobs); setError("")
    } catch (e) { setError(e.message) }
  }, [])
  useEffect(() => { load() }, [load])

  const live = jobs?.find(j => LIVE.includes(j.status))
  const id = live?.job_id
  useEffect(() => {
    if (!id) { setNow(null); return }
    let on = true
    const look = async () => {
      try {
        const s = await leads(`/import/web-search/status/${id}`)
        if (!on) return
        setNow(s)
        if (!LIVE.includes(s.status)) { load(); onFound() }
      } catch { /* the next look tries again */ }
    }
    look()
    const t = setInterval(look, 4000)
    return () => { on = false; clearInterval(t) }
  }, [id, load, onFound])

  const list = v => v.split(",").map(x => x.trim()).filter(Boolean)
  const empty = !form.designation.trim() && !form.countries.length && !form.seniorities.length && !form.industries.trim() && !form.custom_query.trim()
  const start = async e => {
    e.preventDefault()
    setBusy("start")
    try {
      const r = await leads("/import/web-search", { ...form, industries: list(form.industries) })
      if (r.success === false) throw new Error(r.message)
      await load()
    } catch (err) { notify(err.message, "error") }
    setBusy("")
  }
  const stop = async job => {
    setBusy(job)
    try {
      await leads(`/import/web-search/stop/${job}`, {})
      await load()
      onFound()
    } catch (err) { notify(err.message, "error") }
    setBusy("")
  }
  const field = (key, label, hint) => (
    <label><span>{label}</span>
      <input value={form[key]} placeholder={hint} onChange={e => setForm(f => ({ ...f, [key]: e.target.value }))} />
    </label>
  )
  const about = c => [c?.designations, c?.seniorities, c?.industries, c?.countries].flatMap(x => x || []).concat(c?.custom_query || []).filter(Boolean).join(", ")

  return (
    <div className="cmp-upload">
      {error && <p className="cmp-error" role="alert">{error} <button type="button" onClick={load}>Retry</button></p>}
      {live ? (
        <section className="cmp-card" aria-live="polite">
          <div className="cmp-dup-head">
            <h2>{SAYS[now?.status || live.status]}</h2>
            <Button variant="secondary" loading={busy === id} onClick={() => stop(id)}>Stop search</Button>
          </div>
          <p className="cmp-sub">{about(live.config)}</p>
          <div className="cmp-figs">
            <div className="cmp-fig"><strong>{n(now?.total_imported ?? live.total_imported)}</strong><span>added</span></div>
            <div className="cmp-fig"><strong>{n(now?.total_duplicates)}</strong><span>already stored</span></div>
            <div className="cmp-fig"><strong>{n(now?.emails_found)}</strong><span>emails found</span></div>
            <div className="cmp-fig"><strong>{n(now?.leads_today)}</strong><span>today</span><small>{now?.daily_limit ? `Limit ${n(now.daily_limit)} a day` : ""}</small></div>
          </div>
          <p className="cmp-sub">The search continues if you leave this page. It runs until you stop it.</p>
        </section>
      ) : (
        <form className="cmp-card" onSubmit={start}>
          <h2>Search the web for people</h2>
          <div className="cmp-cols">
            {field("designation", "Job titles", "Insights Manager, Research Director")}
            <Several label="Seniority" options={SENIORITY} value={form.seniorities} onChange={seniorities => setForm(f => ({ ...f, seniorities }))} />
            <Several label="Countries" options={COUNTRIES} value={form.countries} onChange={countries => setForm(f => ({ ...f, countries }))} />
            {field("industries", "Industries", "Pharma, Retail")}
            {field("custom_query", "Extra words", "Consumer insights")}
          </div>
          <div className="cmp-row"><Button type="submit" loading={busy === "start"} disabled={empty || !jobs}>Start search</Button></div>
          <p className="cmp-sub">New people are added to the records under Needs ICP. Set their ICP there to place them.</p>
        </form>
      )}
      {jobs?.length > 0 && (
        <section className="cmp-card">
          <div className="cmp-dup-head"><h2>Last searches</h2><Button variant="ghost" size="sm" onClick={onShowRecords}>Show records that need an ICP</Button></div>
          <div style={L.scroll}>
            <table style={L.table}>
              <thead><tr style={L.headRow}><Th>Started</Th><Th>Search</Th><Th>Result</Th><Th>Added</Th></tr></thead>
              <tbody>{jobs.map(j => (
                <tr key={j.job_id} style={{ borderBottom: "1px solid #f5f3ef" }}>
                  <td style={{ ...L.td, whiteSpace: "nowrap" }}>{formatDate(j.created_at)}</td>
                  <td style={L.td}><div className="cmp-clip" title={about(j.config)}>{about(j.config) || "No details"}</div></td>
                  <td style={L.td}>{SAYS[j.status] || j.status}{WAITS.includes(j.status) && <> <Button size="xs" variant="secondary"
                      loading={busy === j.job_id} disabled={Boolean(busy)} onClick={() => stop(j.job_id)}>Stop</Button></>}</td>
                  <td style={L.td}>{n(j.total_imported)}</td>
                </tr>))}</tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  )
}
