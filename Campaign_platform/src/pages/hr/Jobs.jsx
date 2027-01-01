/** HR > Jobs: open roles, and the words that link an email to each. */
import { useState } from "react"
import { Link } from "react-router-dom"
import Modal from "../../components/ui/Modal"
import { get, patch, post } from "./hrApi"
import useLoad from "./useLoad"
import "./hr.css"

const sum = (s, keys) => keys.reduce((t, k) => t + (s[k] || 0), 0)

export default function Jobs() {
  const { data, error, load } = useLoad(() => get("/jobs"), [])
  const [job, setJob] = useState(null)
  return (
    <div className="hr">
      <header className="hr-head">
        <div><h1 className="cx-page-title">Jobs</h1><p>New applications are linked to open and closed roles by the words in their subject.</p></div>
        <button type="button" className="btn btn-primary" onClick={() => setJob({})}>Add job</button>
      </header>
      {error && <p className="hr-error" role="alert">{error}</p>}
      <div className="cx-table-card"><div className="cx-table-scroll">
        <table className="cx-table">
          <thead><tr><th>Job</th><th>Status</th><th>New</th><th>In progress</th><th>Hired</th><th>All</th><th><span className="sr-only">Edit</span></th></tr></thead>
          <tbody>
            {data?.rows.map(j => (
              <tr key={j.id}>
                <td className="role"><Link className="hr-link" to={`/admin/hr/candidates?job=${j.id}`}>{j.title}</Link><p className="hr-soft">{[j.location, j.type].filter(Boolean).join(", ")}</p></td>
                <td><span className={`cx-status ${j.status === "open" ? "is-success" : ""}`}>{j.status === "open" ? "Open" : "Closed"}</span></td>
                <td>{sum(j.stages, ["new"])}</td><td>{sum(j.stages, ["shortlisted", "interview", "offer"])}</td><td>{sum(j.stages, ["hired"])}</td><td>{sum(j.stages, Object.keys(j.stages))}</td>
                <td><button type="button" className="hr-link" onClick={() => setJob(j)}>Edit</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div></div>
      {job && <JobForm job={job} onClose={() => setJob(null)} onSaved={() => { setJob(null); load() }} />}
    </div>
  )
}

function JobForm({ job, onClose, onSaved }) {
  const [problem, setProblem] = useState("")
  const submit = async e => {
    e.preventDefault()
    const v = Object.fromEntries(new FormData(e.currentTarget))
    v.keywords = v.keywords.split(",").map(s => s.trim()).filter(Boolean)
    try { await (job.id ? patch(`/jobs/${job.id}`, v) : post("/jobs", v)); onSaved() } catch (x) { setProblem(x.message) }
  }
  return (
    <Modal isOpen onClose={onClose} title={job.id ? "Edit job" : "Add job"} size="lg">
      <form className="hr-form" onSubmit={submit}>
        {problem && <p className="hr-error wide" role="alert">{problem}</p>}
        <label className="wide">Title<input name="title" required defaultValue={job.title || ""} /></label>
        <label>Location<input name="location" defaultValue={job.location || "Bangalore"} /></label>
        <label>Type<input name="type" defaultValue={job.type || "Full-time"} /></label>
        <label className="wide">What the person does<textarea name="about" rows={4} defaultValue={job.about || ""} /></label>
        <label className="wide">Words that link an email to this job, separated by commas<input name="keywords" defaultValue={(job.keywords || []).join(", ")} /></label>
        <label>Status<select name="status" defaultValue={job.status || "open"}><option value="open">Open</option><option value="closed">Closed</option></select></label>
        <p className="wide hr-soft">This does not change the careers page on the website.</p>
        <div className="wide hr-row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button><button type="submit" className="btn btn-primary">Save</button>
        </div>
      </form>
    </Modal>
  )
}
