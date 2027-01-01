/** HR > Candidates: everyone who applied, with filters in the address bar. */
import { useEffect, useState } from "react"
import { Link, useNavigate, useSearchParams } from "react-router-dom"
import Modal from "../../components/ui/Modal"
import { date, fitTone, get, save, stageName, STAGES, STAGE_TONE, upload, years } from "./hrApi"
import useLoad from "./useLoad"
import "./hr.css"

const SIZE = 50

export default function Candidates() {
  const [params, setParams] = useSearchParams()
  const f = Object.fromEntries(["q", "stage", "job", "min_exp", "resume", "check", "sort", "degree", "max_ctc", "notice"].map(k => [k, params.get(k) || ""]))
  const page = Number(params.get("page")) || 1
  const [q, setQ] = useState(f.q)
  const [adding, setAdding] = useState(false)
  const [problem, setProblem] = useState("")
  const jobs = useLoad(() => get("/jobs"), []).data?.rows || []
  const { data, error } = useLoad(() => get("/candidates", { ...f, page, page_size: SIZE }), [params.toString()], 60000)

  const set = (k, v) => setParams(p => { const n = new URLSearchParams(p); v ? n.set(k, v) : n.delete(k); if (k !== "page") n.delete("page"); return n }, { replace: true })
  useEffect(() => {
    if (q === f.q) return undefined
    const t = setTimeout(() => set("q", q.trim()), 350)
    return () => clearTimeout(t)
  }, [q]) // eslint-disable-line react-hooks/exhaustive-deps
  const title = id => jobs.find(j => j.id === id)?.title
  const last = Math.max(1, Math.ceil((data?.total || 0) / SIZE))

  return (
    <div className="hr">
      <header className="hr-head">
        <div><h1 className="cx-page-title">Candidates</h1><p>{data ? `${data.total.toLocaleString("en-IN")} people` : "Loading…"}</p></div>
        <div className="hr-row">
          <button type="button" className="btn btn-secondary" onClick={() => save("/candidates/export", "candidates.xlsx", f).catch(e => setProblem(e.message))}>Export to Excel</button>
          <button type="button" className="btn btn-primary" onClick={() => setAdding(true)}>Add candidate</button>
        </div>
      </header>
      {(error || problem) && <p className="hr-error" role="alert">{error || problem}</p>}
      <div className="cx-toolbar">
        <div className="cx-toolbar-group">
          <input type="search" aria-label="Search" placeholder="Name, skill, company, college, city" value={q} onChange={e => setQ(e.target.value)} />
          <select aria-label="Stage" value={f.stage} onChange={e => set("stage", e.target.value)}>
            <option value="">All stages</option><option value="active">Active (new to offer)</option>
            {STAGES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
          <select aria-label="Role" value={f.job} onChange={e => set("job", e.target.value)}>
            <option value="">All roles</option><option value="none">No role set</option>
            {jobs.map(j => <option key={j.id} value={j.id}>{j.title}</option>)}
          </select>
          <select aria-label="Experience" value={f.min_exp} onChange={e => set("min_exp", e.target.value)}>
            <option value="">Any experience</option>{[1, 2, 3, 5, 8].map(n => <option key={n} value={n}>{n}+ years</option>)}
          </select>
          <select aria-label="Education" value={f.degree} onChange={e => set("degree", e.target.value)}>
            <option value="">Any education</option><option value="Bachelor's">Bachelor's or higher</option><option value="Master's">Master's or higher</option><option value="PhD">PhD</option>
          </select>
          <select aria-label="Expected CTC" value={f.max_ctc} onChange={e => set("max_ctc", e.target.value)}>
            <option value="">Any expected CTC</option>{[3, 5, 8, 12, 20].map(n => <option key={n} value={n}>Up to {n} LPA</option>)}
          </select>
          <select aria-label="Notice period" value={f.notice} onChange={e => set("notice", e.target.value)}>
            <option value="">Any notice period</option><option value="0">Can join now</option>{[15, 30, 60].map(n => <option key={n} value={n}>Up to {n} days</option>)}
          </select>
          {f.check && <button type="button" className="cx-chip is-active" onClick={() => set("check", "")}>To check ✕</button>}
        </div>
        <select aria-label="Sort" value={f.sort} onChange={e => set("sort", e.target.value)}>
          <option value="">Newest first</option><option value="fit">Best fit first</option><option value="experience">Most experience first</option><option value="name">Name A–Z</option>
        </select>
      </div>
      <div className="cx-table-card">
        <div className="cx-table-scroll">
          <table className="cx-table">
            <thead><tr><th>Name</th><th>Role</th><th>Fit</th><th>Experience</th><th>Skills</th><th>City</th><th>CTC</th><th>Stage</th><th>Applied</th></tr></thead>
            <tbody>
              {data?.rows.map(c => {
                const p = c.profile || {}
                return (
                  <tr key={c.id}>
                    <td className="who"><Link className="hr-link" to={`/admin/hr/candidates/${c.id}`}>{c.name || c.emails[0] || "No name"}</Link>
                      <p className="hr-soft">{c.emails[0]}</p><p className="hr-soft">{c.phones[0]}</p></td>
                    <td className="role">{title(c.job_id) || "No role set"}{!c.job_id && <p className="hr-soft">{c.applied_for}</p>}</td>
                    <td>{c.fit == null ? "–" : <span className={`cx-status no-dot ${fitTone(c.fit)}`} title={c.fit_reason || ""}>{c.fit}</span>}</td>
                    <td className="nowrap">{years(p.experience_years)}{p.current_title && <p className="hr-soft" style={{ whiteSpace: "normal" }}>{[p.current_title, p.current_company].filter(Boolean).join(", ")}</p>}</td>
                    <td className="skills">{p.skills?.length ? p.skills.slice(0, 5).join(", ") : c.profile_status === "pending" ? <span className="hr-soft">Being read</span> : "–"}</td>
                    <td>{p.city || "–"}</td>
                    <td>{p.current_ctc || p.expected_ctc ? <>{p.current_ctc && <p>Now {p.current_ctc}</p>}{p.expected_ctc && <p>Wants {p.expected_ctc}</p>}</> : "–"}</td>
                    <td><span className={`cx-status ${STAGE_TONE[c.stage]}`}>{stageName(c.stage)}</span>{!c.files.length && <p className="hr-soft">No resume</p>}{c.check && <p className="hr-soft">{c.check}</p>}</td>
                    <td className="nowrap">{date(c.last_applied_at)}{c.applications > 1 && <p className="hr-soft">{c.applications} times</p>}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
        {data && !data.rows.length && <p className="hr-empty">Nobody matches these filters.</p>}
        {last > 1 && (
          <div className="cx-pagination">
            <span>Page {page} of {last}</span>
            <div className="hr-row">
              <button type="button" className="btn btn-secondary" disabled={page <= 1} onClick={() => set("page", String(page - 1))}>Previous</button>
              <button type="button" className="btn btn-secondary" disabled={page >= last} onClick={() => set("page", String(page + 1))}>Next</button>
            </div>
          </div>
        )}
      </div>
      {adding && <AddCandidate jobs={jobs} onClose={() => setAdding(false)} />}
    </div>
  )
}

function AddCandidate({ jobs, onClose }) {
  const go = useNavigate()
  const [problem, setProblem] = useState("")
  const [busy, setBusy] = useState(false)
  const submit = async e => {
    e.preventDefault()
    const form = new FormData(e.currentTarget)
    if (!form.get("file")?.size) form.delete("file")
    setBusy(true)
    setProblem("")
    try { go(`/admin/hr/candidates/${(await upload("/candidates", form)).id}`) } catch (x) { setProblem(x.message); setBusy(false) }
  }
  return (
    <Modal isOpen onClose={onClose} title="Add candidate">
      <form className="hr-form" onSubmit={submit}>
        {problem && <p className="hr-error wide" role="alert">{problem}</p>}
        <label className="wide">Resume<input type="file" name="file" accept=".pdf,.doc,.docx,.rtf,.odt,.txt,.jpg,.jpeg,.png" /></label>
        <p className="wide hr-soft">Name, email and phone are read from the resume when left empty.</p>
        <label>Name<input name="name" /></label>
        <label>Email<input name="email" type="email" /></label>
        <label>Phone<input name="phone" /></label>
        <label>Role<select name="job_id"><option value="">No role set</option>{jobs.filter(j => j.status === "open").map(j => <option key={j.id} value={j.id}>{j.title}</option>)}</select></label>
        <div className="wide hr-row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? "Saving…" : "Add"}</button>
        </div>
      </form>
    </Modal>
  )
}
