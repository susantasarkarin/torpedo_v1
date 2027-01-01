/** HR > Pipeline: active candidates by stage. Drag a card, or use its menu. */
import { useState } from "react"
import { Link } from "react-router-dom"
import { date, fitTone, get, patch, STAGES } from "./hrApi"
import useLoad from "./useLoad"
import "./hr.css"

const COLS = STAGES.slice(0, 5)
const SHOW = 40

export default function Pipeline() {
  const [job, setJob] = useState("")
  const [over, setOver] = useState("")
  const [problem, setProblem] = useState("")
  const jobs = useLoad(() => get("/jobs"), []).data?.rows || []
  const { data, error, load } = useLoad(() => Promise.all(COLS.map(([stage]) => get("/candidates", { stage, job, sort: "fit", page_size: SHOW }))), [job], 60000)
  const move = async (id, stage) => {
    setProblem("")
    try { await patch(`/candidates/${id}`, { stage }) } catch (e) { setProblem(e.message) }
    load()
  }
  return (
    <div className="hr">
      <header className="hr-head">
        <div><h1 className="cx-page-title">Pipeline</h1><p>Best fit first. Drag a card to another stage, or use the menu on it.</p></div>
        <select aria-label="Role" value={job} onChange={e => setJob(e.target.value)}>
          <option value="">All roles</option>{jobs.map(j => <option key={j.id} value={j.id}>{j.title}</option>)}
        </select>
      </header>
      {(problem || error) && <p className="hr-error" role="alert">{problem || error}</p>}
      <div className="cx-board">
        {COLS.map(([k, label], i) => {
          const col = data?.[i]
          return (
            <section key={k} className={`cx-board-col ${over === k ? "over" : ""}`} aria-label={label}
              onDragOver={e => { e.preventDefault(); setOver(k) }} onDragLeave={e => { if (!e.currentTarget.contains(e.relatedTarget)) setOver("") }}
              onDrop={e => { e.preventDefault(); setOver(""); const [id, from] = e.dataTransfer.getData("text/plain").split("|"); if (id && from && from !== k) move(id, k) }}>
              <div className="cx-board-head"><h3>{label}</h3><span className="cx-board-count">{col?.total ?? "–"}</span></div>
              <div className="cx-board-body">
                {col?.rows.map(c => (
                  <article key={c.id} className="cx-board-card" draggable onDragStart={e => e.dataTransfer.setData("text/plain", `${c.id}|${k}`)}>
                    <div className="hr-row" style={{ justifyContent: "space-between", flexWrap: "nowrap" }}>
                      <Link className="hr-link" draggable={false} to={`/admin/hr/candidates/${c.id}`}>{c.name || c.emails[0]}</Link>
                      {c.fit != null && <span className={`cx-status no-dot ${fitTone(c.fit)}`}>{c.fit}</span>}
                    </div>
                    <p className="hr-soft">{jobs.find(j => j.id === c.job_id)?.title || c.applied_for || "No role set"}</p>
                    <p className="hr-soft">Applied {date(c.last_applied_at)}</p>
                    <select aria-label={`Stage of ${c.name || "candidate"}`} value={k} onChange={e => move(c.id, e.target.value)}>{STAGES.map(([s, l]) => <option key={s} value={s}>{l}</option>)}</select>
                  </article>
                ))}
                {col?.total > SHOW && <Link className="hr-link" to={`/admin/hr/candidates?stage=${k}&sort=fit${job ? `&job=${job}` : ""}`}>See all {col.total}</Link>}
              </div>
            </section>
          )
        })}
      </div>
    </div>
  )
}
