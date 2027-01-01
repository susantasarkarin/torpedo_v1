/** HR > Employees: the staff list, with their documents. */
import { useState } from "react"
import { Link } from "react-router-dom"
import Modal from "../../components/ui/Modal"
import { get, patch, plainDay, post, save, upload } from "./hrApi"
import useLoad from "./useLoad"
import "./hr.css"

const FIELDS = [["name", "Name"], ["title", "Job title"], ["department", "Department"], ["type", "Type"], ["email", "Email", "email"], ["phone", "Phone"],
  ["location", "Location"], ["joined_on", "Joining date", "date"], ["left_on", "Last working day", "date"]]

export default function Employees() {
  const { data, error, load } = useLoad(() => get("/employees"), [])
  const [who, setWho] = useState(null)
  const open = who?.id ? data?.rows.find(e => e.id === who.id) || who : who
  return (
    <div className="hr">
      <header className="hr-head">
        <div><h1 className="cx-page-title">Employees</h1><p>People you hire from Candidates appear here. Existing staff can be added by hand.</p></div>
        <button type="button" className="btn btn-primary" onClick={() => setWho({})}>Add employee</button>
      </header>
      {error && <p className="hr-error" role="alert">{error}</p>}
      <div className="cx-table-card"><div className="cx-table-scroll">
        <table className="cx-table">
          <thead><tr><th>Name</th><th>Job title</th><th>Department</th><th>Contact</th><th>Joined</th><th>Status</th><th>Files</th></tr></thead>
          <tbody>{data?.rows.map(e => (
            <tr key={e.id}>
              <td className="who"><button type="button" className="hr-link" onClick={() => setWho(e)}>{e.name}</button></td>
              <td>{e.title || "–"}</td><td>{e.department || "–"}</td>
              <td>{e.email || "–"}<p className="hr-soft">{e.phone}</p></td><td className="nowrap">{plainDay(e.joined_on)}</td>
              <td><span className={`cx-status ${e.left_on ? "" : "is-success"}`}>{e.left_on ? `Left ${plainDay(e.left_on)}` : "Working"}</span></td><td>{e.files.length}</td>
            </tr>))}</tbody>
        </table>
      </div>{data && !data.rows.length && <p className="hr-empty">No employees yet.</p>}</div>
      {open && <Employee e={open} onClose={() => setWho(null)} onChanged={load} />}
    </div>
  )
}

function Employee({ e, onClose, onChanged }) {
  const [problem, setProblem] = useState("")
  const go = fn => fn().then(() => onChanged()).catch(x => { setProblem(x.message); throw x })
  const submit = ev => {
    ev.preventDefault()
    const v = Object.fromEntries(new FormData(ev.currentTarget))
    go(() => (e.id ? patch(`/employees/${e.id}`, v) : post("/employees", v))).then(onClose, () => {})
  }
  const addFile = ev => {
    const file = ev.target.files[0]
    if (!file) return
    const form = new FormData()
    form.append("file", file)
    ev.target.value = ""
    go(() => upload(`/employees/${e.id}/files`, form)).catch(() => {})
  }
  return (
    <Modal isOpen onClose={onClose} title={e.name || "Add employee"} size="lg">
      <form className="hr-form" onSubmit={submit}>
        {problem && <p className="hr-error wide" role="alert">{problem}</p>}
        {FIELDS.map(([k, l, type]) => <label key={k}>{l}<input name={k} type={type || "text"} required={k === "name"} defaultValue={e[k] || ""} /></label>)}
        <label className="wide">Notes<textarea name="notes" rows={3} defaultValue={e.notes || ""} /></label>
        {e.id && <div className="wide">
          <strong>Documents</strong>
          <ul className="hr-list">{e.files.map(f => <li key={f.id}><button type="button" className="hr-link" onClick={() => save(`/files/${f.id}`, f.filename).catch(x => setProblem(x.message))}>{f.filename}</button></li>)}</ul>
          <label>Add a document<input type="file" onChange={addFile} /></label>
          {e.candidate_id && <p style={{ marginTop: 8 }}><Link className="hr-link" to={`/admin/hr/candidates/${e.candidate_id}`}>Open their application</Link></p>}
        </div>}
        <div className="wide hr-row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button><button type="submit" className="btn btn-primary">Save</button>
        </div>
      </form>
    </Modal>
  )
}
