/** Correct what was read from the CV. Only changed fields are sent, so the rest can still be filled in later. */
import { useState } from "react"
import Modal from "../../components/ui/Modal"
import { FACTS } from "./hrApi"

const WORK = [["company", "Company"], ["title", "Title"], ["start", "Joined (YYYY-MM)"], ["end", "Left (YYYY-MM)"]]
const EDU = [["degree", "Degree"], ["subject", "Subject"], ["institution", "Institution"], ["start", "Start (YYYY-MM)"], ["end", "End (YYYY-MM)"], ["marks", "Marks"]]
const TYPES = ["full-time", "part-time", "internship", "freelance", "contract"]
const LEVELS = ["PhD", "Master's", "Bachelor's", "Diploma", "12th", "10th", "Other"]
const MONTH = "(19|20)[0-9]{2}(-(0[1-9]|1[0-2]))?"

export default function EditDetails({ c, onClose, onSave }) {
  const p = c.profile || {}
  const [work, setWork] = useState(p.work || [])
  const [edu, setEdu] = useState(p.education || [])
  const submit = async e => {
    e.preventDefault()
    const v = Object.fromEntries(new FormData(e.currentTarget))
    const was = { name: c.name || "", emails: c.emails.join(", "), phones: c.phones.join(", "), experience_years: p.experience_years ?? "", skills: (p.skills || []).join(", "), ...Object.fromEntries(FACTS.map(([k]) => [k, p[k] || ""])) }
    const body = Object.fromEntries(Object.entries(v).filter(([k, x]) => String(x) !== String(was[k])))
    if ("experience_years" in body) body.experience_years = body.experience_years === "" ? null : Number(body.experience_years)
    if ("skills" in body) body.skills = body.skills.split(",").map(s => s.trim()).filter(Boolean)
    if (work !== (p.work || work) || (!p.work && work.length)) body.work = work
    if (edu !== (p.education || edu) || (!p.education && edu.length)) body.education = edu
    if (!Object.keys(body).length || await onSave(body)) onClose()
  }
  return (
    <Modal isOpen onClose={onClose} title="Edit details" size="xl">
      <form className="hr-form" onSubmit={submit}>
        <label>Name<input name="name" defaultValue={c.name || ""} /></label>
        <label>Emails<input name="emails" defaultValue={c.emails.join(", ")} /></label>
        <label>Phones<input name="phones" defaultValue={c.phones.join(", ")} /></label>
        <label>Experience in years<input name="experience_years" type="number" min="0" max="60" step="0.1" defaultValue={p.experience_years ?? ""} /></label>
        {FACTS.map(([k, l]) => <label key={k}>{l}<input name={k} defaultValue={p[k] || ""} placeholder={k.endsWith("ctc") ? "6 LPA" : undefined} /></label>)}
        <label className="wide">Skills, separated by commas<textarea name="skills" rows={3} defaultValue={(p.skills || []).join(", ")} /></label>
        <Rows title="Jobs" one="job" rows={work} set={setWork} fields={WORK} blank={{ type: "full-time", current: false }} choice={["type", "Type", TYPES]} now />
        <Rows title="Education" one="degree" rows={edu} set={setEdu} fields={EDU} blank={{ level: "Bachelor's" }} choice={["level", "Level", LEVELS]} />
        <div className="wide hr-row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary">Save</button>
        </div>
      </form>
    </Modal>
  )
}

function Rows({ title, one, rows, set, fields, blank, choice, now }) {
  const [key, label, options] = choice
  const put = (i, k, v) => set(rows.map((r, n) => (n === i ? { ...r, [k]: v } : r)))
  return (
    <fieldset className="wide hr-rows">
      <legend>{title}</legend>
      {rows.map((r, i) => (
        <div key={i} className="hr-form hr-rowbox">
          {fields.map(([k, l]) => <label key={k}>{l}<input value={r[k] || ""} disabled={k === "end" && r.current} pattern={/YYYY/.test(l) ? MONTH : undefined} title={/YYYY/.test(l) ? "Year and month, like 2022-07" : undefined} onChange={e => put(i, k, e.target.value)} /></label>)}
          <label>{label}<select value={r[key] || options[0]} onChange={e => put(i, key, e.target.value)}>{options.map(o => <option key={o}>{o}</option>)}</select></label>
          <div className="hr-row">
            {now && <label className="hr-tick"><input type="checkbox" checked={!!r.current} onChange={e => put(i, "current", e.target.checked)} />Works here now</label>}
            <button type="button" className="hr-link" onClick={() => set(rows.filter((_, n) => n !== i))}>Remove this {one}</button>
          </div>
        </div>
      ))}
      <button type="button" className="btn btn-secondary" onClick={() => set([...rows, blank])}>Add a {one}</button>
    </fieldset>
  )
}
