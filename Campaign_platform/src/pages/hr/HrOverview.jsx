/** HR > Overview: what needs attention in hiring. Backend: backend/routers/hr.py */
import { useState } from "react"
import { Link } from "react-router-dom"
import Modal from "../../components/ui/Modal"
import { date, dateTime, get, post, put, stageName, STAGE_TONE } from "./hrApi"
import useLoad from "./useLoad"
import "./hr.css"

const C = "/admin/hr/candidates"

export default function HrOverview() {
  const { data: d, error, load } = useLoad(() => get("/overview"), [], 60000)
  const [open, setOpen] = useState("")
  return (
    <div className="hr">
      <header className="hr-head">
        <div>
          <h1 className="cx-page-title">HR</h1>
          {d && <p>{d.mailbox.error ? `Mailbox problem: ${d.mailbox.error}` : `info@surveyfieldwork.com last checked ${dateTime(d.mailbox.last_ok)}. New mail is checked every 10 minutes.`}</p>}
        </div>
        <button type="button" className="btn btn-secondary" onClick={() => setOpen("settings")}>Automatic reply</button>
      </header>
      {error && <p className="hr-error" role="alert">{error}</p>}
      {!d ? !error && <p className="hr-empty">Loading…</p> : <>
        <div className="cx-stats-row">
          {[["New", d.stages.new, `${C}?stage=new`, `${d.this_week} applied in the last 7 days`],
            ["Shortlisted", d.stages.shortlisted, `${C}?stage=shortlisted`, ""],
            ["Interview and offer", d.stages.interview + d.stages.offer, "/admin/hr/pipeline", ""],
            ["Employees", d.employees, "/admin/hr/employees", ""]].map(([label, n, to, sub]) => (
            <Link key={label} to={to} className="cx-stat-card">
              <div className="cx-stat-label">{label}</div>
              <div className="cx-stat-value">{n.toLocaleString("en-IN")}</div>
              {sub && <div className="cx-stat-change">{sub}</div>}
            </Link>
          ))}
        </div>
        {(d.review > 0 || d.check > 0 || d.reading > 0) && (
          <div className="hr-note hr-row">
            {d.review > 0 && <button type="button" className="hr-link" onClick={() => setOpen("review")}>{d.review} emails need your decision</button>}
            {d.check > 0 && <Link className="hr-link" to={`${C}?check=true`}>{d.check} candidates to check</Link>}
            {d.reading > 0 && <span>{d.reading} resumes are still being read for details</span>}
          </div>
        )}
        <div className="hr-grid">
          <section className="hr-card">
            <h2>Latest applications</h2>
            <ul className="hr-list">
              {d.latest.map(c => (
                <li key={c.id}>
                  <div><Link className="hr-link" to={`${C}/${c.id}`}>{c.name || "No name"}</Link><p className="hr-soft">{c.applied_for || "Added by hand"}</p></div>
                  <span className="hr-soft nowrap">{date(c.last_applied_at)}</span>
                </li>
              ))}
              {!d.latest.length && <li>No applications yet.</li>}
            </ul>
          </section>
          <div style={{ display: "grid", gap: 16 }}>
            <section className="hr-card">
              <h2>Active candidates by open role</h2>
              <ul className="hr-list">
                {d.jobs.map(j => <li key={j.id}><Link className="hr-link" to={`${C}?stage=active&job=${j.id}`}>{j.title}</Link><strong>{j.n}</strong></li>)}
                <li><Link className="hr-link" to={`${C}?stage=active&job=none`}>No role set</Link><strong>{d.no_job}</strong></li>
              </ul>
            </section>
            <section className="hr-card">
              <h2>Upcoming interviews</h2>
              <ul className="hr-list">
                {d.interviews.map(c => <li key={c.id}><Link className="hr-link" to={`${C}/${c.id}`}>{c.name}</Link><span className="nowrap">{dateTime(c.interview.at)}</span></li>)}
                {!d.interviews.length && <li className="hr-soft">None scheduled.</li>}
              </ul>
            </section>
          </div>
        </div>
        <p className="hr-soft" style={{ marginTop: 16 }}>
          {d.total} people in total: {Object.entries(d.stages).filter(([, n]) => n).map(([s, n]) => <span key={s} className={`cx-status ${STAGE_TONE[s]}`} style={{ margin: "0 6px 6px 0" }}>{stageName(s)} {n}</span>)}
        </p>
      </>}
      {open === "review" && <Review onClose={() => { setOpen(""); load() }} />}
      {open === "settings" && <AutoReply onClose={() => setOpen("")} />}
    </div>
  )
}

function Review({ onClose }) {
  const { data, error, load } = useLoad(() => get("/review"), [])
  const [busy, setBusy] = useState("")
  const [problem, setProblem] = useState("")
  const decide = async (id, applicant) => {
    setBusy(id)
    setProblem("")
    try { await post(`/review/${id}`, { applicant }); await load() } catch (e) { setProblem(e.message) }
    setBusy("")
  }
  return (
    <Modal isOpen onClose={onClose} title="Is this a job application?" size="lg">
      <div className="hr">
        {(problem || error) && <p className="hr-error" role="alert">{problem || error}</p>}
        <ul className="hr-list">
          {data?.rows.map(m => (
            <li key={m.id}>
              <div>
                <strong>{m.subject || "No subject"}</strong>
                <p className="hr-soft">{m.from} · {date(m.received_at)}{m.filenames?.length ? ` · ${m.filenames.join(", ")}` : ""}</p>
                <p>{m.snippet}</p>
              </div>
              <div className="hr-row" style={{ flexShrink: 0 }}>
                <button type="button" className="btn btn-primary" disabled={!!busy} onClick={() => decide(m.id, true)}>{busy === m.id ? "Saving…" : "Yes"}</button>
                <button type="button" className="btn btn-secondary" disabled={!!busy} onClick={() => decide(m.id, false)}>No</button>
              </div>
            </li>
          ))}
          {data && !data.rows.length && <li>Nothing left to decide.</li>}
        </ul>
      </div>
    </Modal>
  )
}

function AutoReply({ onClose }) {
  const { data, error, setData } = useLoad(() => get("/settings"), [])
  const [problem, setProblem] = useState("")
  const save = async () => {
    try { await put("/settings", data); onClose() } catch (e) { setProblem(e.message) }
  }
  return (
    <Modal isOpen onClose={onClose} title="Automatic reply to applicants" footer={<>
      <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
      <button type="button" className="btn btn-primary" disabled={!data} onClick={save}>Save</button></>}>
      {(problem || error) && <p className="hr-error" role="alert">{problem || error}</p>}
      {data && <div className="hr-form">
        <label className="hr-tick wide"><input type="checkbox" checked={data.ack_on} onChange={e => setData({ ...data, ack_on: e.target.checked })} />Send this to everyone who applies from now on</label>
        <label className="wide">Message<textarea rows={9} value={data.ack_text} onChange={e => setData({ ...data, ack_text: e.target.value })} /></label>
        <p className="wide hr-soft">Sent once per person from info@surveyfieldwork.com. People who applied earlier get nothing.</p>
      </div>}
    </Modal>
  )
}
