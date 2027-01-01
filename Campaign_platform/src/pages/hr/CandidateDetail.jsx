/** One candidate: details, decisions and the resume side by side. */
import { useEffect, useState } from "react"
import { Link, useNavigate, useParams } from "react-router-dom"
import Modal from "../../components/ui/Modal"
import { blobUrl, date, dateTime, del, fitTone, get, istInput, patch, post, save, STAGES, years } from "./hrApi"
import useLoad from "./useLoad"
import "./hr.css"

const FACTS = [["city", "City"], ["current_title", "Current title"], ["current_company", "Company"], ["current_salary", "Current salary"],
  ["expected_salary", "Expected salary"], ["notice_period", "Notice period"], ["available_from", "Available from"]]

export default function CandidateDetail() {
  const { id } = useParams()
  const go = useNavigate()
  const { data: c, error, setData } = useLoad(() => get(`/candidates/${id}`), [id])
  const jobs = useLoad(() => get("/jobs"), []).data?.rows || []
  const [open, setOpen] = useState("")
  const [note, setNote] = useState("")
  const [problem, setProblem] = useState("")
  const run = async fn => {
    setProblem("")
    try { const r = await fn(); if (r?.emails) setData(r); return true } catch (e) { setProblem(e.message); return false }
  }
  const change = body => run(() => patch(`/candidates/${id}`, body))
  if (!c) return <div className="hr">{error ? <p className="hr-error" role="alert">{error}</p> : <p className="hr-empty">Loading…</p>}</div>

  const p = c.profile || {}
  const job = jobs.find(j => j.id === c.job_id)
  const log = [...c.history.map(h => ({ ...h, kind: "h" })), ...c.notes.map(n => ({ ...n, kind: "n" }))].sort((a, b) => (a.at < b.at ? 1 : -1))
  const remove = async () => {
    if (window.confirm(`Delete ${c.name || "this candidate"} and their resume? This cannot be undone.`) && await run(() => del(`/candidates/${id}`))) go("/admin/hr/candidates")
  }
  return (
    <div className="hr">
      <header className="hr-head">
        <div>
          <p><Link className="hr-link" to="/admin/hr/candidates">Candidates</Link></p>
          <h1 className="cx-page-title">{c.name || c.emails[0] || "No name"}</h1>
          <p>{[p.current_title, p.current_company].filter(Boolean).join(", ") || c.applied_for}</p>
        </div>
        <div className="hr-row">
          <button type="button" className="btn btn-secondary" disabled={!c.emails.length} onClick={() => setOpen("email")}>Email</button>
          <button type="button" className="btn btn-secondary" onClick={() => setOpen("interview")}>{c.interview ? "Change interview" : "Schedule interview"}</button>
          {c.employee_id ? <Link className="btn btn-secondary" to="/admin/hr/employees">Employee record</Link>
            : <button type="button" className="btn btn-primary" onClick={() => setOpen("hire")}>Hire</button>}
        </div>
      </header>
      {problem && <p className="hr-error" role="alert">{problem}</p>}
      {c.check && <p className="hr-note">{c.check}. <button type="button" className="hr-link" onClick={() => change({ check_cleared: true })}>This is fine</button></p>}

      <div className="hr-person">
        <div>
          <section className="hr-card">
            <div className="hr-form">
              <label>Stage<select value={c.stage} onChange={e => change({ stage: e.target.value })}>{STAGES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
              <label>Role<select value={c.job_id || ""} onChange={e => change({ job_id: e.target.value || null })}>
                <option value="">No role set</option>{jobs.map(j => <option key={j.id} value={j.id}>{j.title}{j.status === "closed" ? " (closed)" : ""}</option>)}</select></label>
            </div>
            <div className="hr-row" style={{ marginTop: 14 }}>
              <span>Your rating</span>
              <span className="hr-stars">{[1, 2, 3, 4, 5].map(n => (
                <button key={n} type="button" className={n <= (c.rating || 0) ? "on" : ""} aria-label={`${n} of 5`} aria-pressed={c.rating === n} onClick={() => change({ rating: c.rating === n ? null : n })}>★</button>))}</span>
              {c.fit != null && <span className={`cx-status no-dot ${fitTone(c.fit)}`}>Fit {c.fit} of 100</span>}
            </div>
            {c.fit_reason && <p style={{ marginTop: 10 }}>{c.fit_reason}{c.fit_job && c.fit_job !== c.job_id && ` Scored for ${jobs.find(j => j.id === c.fit_job)?.title || c.fit_job}.`} <span className="hr-soft">Scored by AI from skills, experience and education.</span></p>}
            {c.interview && <p className="hr-note" style={{ marginTop: 12 }}>Interview {dateTime(c.interview.at)} IST{[c.interview.mode, c.interview.where, c.interview.with && `with ${c.interview.with}`].filter(Boolean).map(x => `, ${x}`)}</p>}
          </section>

          <section className="hr-card">
            <div className="hr-row" style={{ justifyContent: "space-between", marginBottom: 12 }}><h2>Details</h2><button type="button" className="hr-link" onClick={() => setOpen("edit")}>Edit</button></div>
            {c.profile_status === "pending" && <p className="hr-note">The resume is still being read. Details fill in on their own, usually within an hour or two.</p>}
            {p.summary && <p style={{ marginBottom: 12 }}>{p.summary}</p>}
            <dl className="hr-facts">
              <dt>Email</dt><dd>{c.emails.join(", ") || "–"}</dd>
              <dt>Phone</dt><dd>{c.phones.length ? c.phones.map(t => <a key={t} className="hr-link" href={`tel:${t}`}>{t} </a>) : "–"}</dd>
              <dt>Experience</dt><dd>{years(p.experience_years)}</dd>
              {FACTS.filter(([k]) => p[k]).map(([k, l]) => [<dt key={k}>{l}</dt>, <dd key={`${k}v`}>{p[k]}</dd>])}
              {p.education?.length > 0 && <><dt>Education</dt><dd>{p.education.map((e, i) => <p key={i}>{[e.degree, e.institution, e.year].filter(Boolean).join(", ")}</p>)}</dd></>}
              {p.languages?.length > 0 && <><dt>Languages</dt><dd>{p.languages.join(", ")}</dd></>}
              {c.links?.length > 0 && <><dt>Links</dt><dd>{c.links.map(u => <p key={u}><a className="hr-link" href={u} target="_blank" rel="noopener noreferrer">{u.replace(/^https?:\/\/(www\.)?/, "").slice(0, 60)}</a></p>)}</dd></>}
            </dl>
            {p.skills?.length > 0 && <div className="hr-tags" style={{ marginTop: 14 }}>{p.skills.map(s => <span key={s} className="cx-tag">{s}</span>)}</div>}
          </section>

          <section className="hr-card">
            <h2>Notes and activity</h2>
            <form onSubmit={async e => { e.preventDefault(); if (note.trim() && await run(() => post(`/candidates/${id}/notes`, { text: note }))) setNote("") }} className="hr-row" style={{ marginBottom: 14 }}>
              <input aria-label="New note" placeholder="Write a note" value={note} onChange={e => setNote(e.target.value)} style={{ flex: 1, minWidth: 180 }} />
              <button type="submit" className="btn btn-secondary">Add</button>
            </form>
            <ul className="hr-log">{log.map((h, i) => <li key={i}><p>{h.kind === "n" && <strong>Note: </strong>}{h.text}</p><p className="hr-soft">{h.by}, {dateTime(h.at)}</p></li>)}</ul>
          </section>
          <button type="button" className="hr-link" style={{ color: "var(--cx-danger)", justifySelf: "start" }} onClick={remove}>Delete this candidate</button>
        </div>

        <div>
          <Resume c={c} onProblem={setProblem} />
          <section className="hr-card">
            <h2>Applications ({c.applied.length})</h2>
            {c.applied.map((a, i) => (
              <details key={a.id} open={i === 0} style={{ padding: "8px 0" }}>
                <summary><strong>{a.subject || "No subject"}</strong> <span className="hr-soft">{date(a.received_at)}{a.folder && a.folder !== "inbox" ? `, was in ${a.folder}` : ""}</span></summary>
                <p style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", marginTop: 8 }}>{a.body || "No message."}</p>
              </details>
            ))}
          </section>
        </div>
      </div>

      {open === "edit" && <Edit c={c} onClose={() => setOpen("")} onSave={change} />}
      {open === "interview" && <Interview c={c} onClose={() => setOpen("")} onSave={async iv => { if (await change({ interview: iv, ...(iv && ["new", "shortlisted", "past"].includes(c.stage) ? { stage: "interview" } : {}) })) setOpen(iv ? "invite" : "") }} />}
      {(open === "email" || open === "invite") && <Email c={c} job={job} first={open === "invite" ? "interview" : ""} onClose={() => setOpen("")} onSend={m => post(`/candidates/${id}/email`, m).then(setData)} />}
      {open === "hire" && <Hire job={job} onClose={() => setOpen("")} onSave={async b => { await post(`/candidates/${id}/hire`, b); go("/admin/hr/employees") }} />}
    </div>
  )
}

function Resume({ c, onProblem }) {
  const [n, setN] = useState(0)
  const [asText, setAsText] = useState(false)
  const [src, setSrc] = useState("")
  const file = c.files[n]
  const pdf = /\.pdf$/i.test(file?.filename || "")
  useEffect(() => {
    let href = ""
    let off = false
    setSrc("")
    if (file && pdf) blobUrl(`/files/${file.id}`).then(u => { href = u; off ? URL.revokeObjectURL(u) : setSrc(u) }).catch(e => !off && onProblem(e.message))
    return () => { off = true; if (href) URL.revokeObjectURL(href) }
  }, [file?.id, pdf]) // eslint-disable-line react-hooks/exhaustive-deps
  if (!file) return <section className="hr-card"><h2>Resume</h2><p>No resume came with this application. Check the message and links below.</p></section>
  return (
    <section className="hr-card">
      <div className="hr-row" style={{ justifyContent: "space-between", marginBottom: 12 }}>
        {c.files.length > 1 ? <select aria-label="File" value={n} onChange={e => setN(Number(e.target.value))}>{c.files.map((f, i) => <option key={f.id} value={i}>{f.filename}</option>)}</select> : <h2 style={{ overflowWrap: "anywhere" }}>{file.filename}</h2>}
        <div className="hr-row">
          {pdf && n === 0 && c.resume_text && <button type="button" className="hr-link" onClick={() => setAsText(!asText)}>{asText ? "Show file" : "Show as text"}</button>}
          <button type="button" className="hr-link" onClick={() => save(`/files/${file.id}`, file.filename).catch(e => onProblem(e.message))}>Download</button>
        </div>
      </div>
      {pdf && !(asText && n === 0) ? (src ? <iframe className="hr-file" title={file.filename} src={src} /> : <p className="hr-empty">Opening…</p>)
        : n === 0 && c.resume_text ? <pre className="hr-text">{c.resume_text}</pre> : <p>Download the file to read it.</p>}
    </section>
  )
}

function Edit({ c, onClose, onSave }) {
  const p = c.profile || {}
  const submit = async e => {
    e.preventDefault()
    const v = Object.fromEntries(new FormData(e.currentTarget))
    const was = { name: c.name || "", emails: c.emails.join(", "), phones: c.phones.join(", "), experience_years: p.experience_years ?? "", skills: (p.skills || []).join(", "), ...Object.fromEntries(FACTS.map(([k]) => [k, p[k] || ""])) }
    const body = Object.fromEntries(Object.entries(v).filter(([k, x]) => String(x) !== String(was[k]))) // only changed fields, so the rest can still fill in
    if ("experience_years" in body) body.experience_years = body.experience_years === "" ? null : Number(body.experience_years)
    if ("skills" in body) body.skills = body.skills.split(",").map(s => s.trim()).filter(Boolean)
    if (!Object.keys(body).length || await onSave(body)) onClose()
  }
  return (
    <Modal isOpen onClose={onClose} title="Edit details" size="lg">
      <form className="hr-form" onSubmit={submit}>
        <label>Name<input name="name" defaultValue={c.name || ""} /></label>
        <label>Emails<input name="emails" defaultValue={c.emails.join(", ")} /></label>
        <label>Phones<input name="phones" defaultValue={c.phones.join(", ")} /></label>
        <label>Experience in years<input name="experience_years" type="number" min="0" max="60" step="0.1" defaultValue={p.experience_years ?? ""} /></label>
        {FACTS.map(([k, l]) => <label key={k}>{l}<input name={k} defaultValue={p[k] || ""} /></label>)}
        <label className="wide">Skills, separated by commas<textarea name="skills" rows={3} defaultValue={(p.skills || []).join(", ")} /></label>
        <Buttons onClose={onClose} label="Save" />
      </form>
    </Modal>
  )
}

const Buttons = ({ onClose, label, busy }) => (
  <div className="wide hr-row" style={{ justifyContent: "flex-end" }}>
    <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
    <button type="submit" className="btn btn-primary" disabled={busy}>{label}</button>
  </div>
)

function Interview({ c, onClose, onSave }) {
  const iv = c.interview || {}
  return (
    <Modal isOpen onClose={onClose} title="Interview">
      <form className="hr-form" onSubmit={e => { e.preventDefault(); onSave(Object.fromEntries(new FormData(e.currentTarget))) }}>
        <label>Date and time (IST)<input name="at" type="datetime-local" required defaultValue={istInput(iv.at)} /></label>
        <label>How<select name="mode" defaultValue={iv.mode || "Video call"}>{["Video call", "Phone", "In person"].map(m => <option key={m}>{m}</option>)}</select></label>
        <label className="wide">Link or address<input name="where" defaultValue={iv.where || ""} /></label>
        <label className="wide">Interviewer<input name="with" defaultValue={iv.with || ""} /></label>
        <p className="wide hr-soft">Saving opens an invitation email for you to check. Nothing is sent until you press Send.</p>
        {c.interview && <button type="button" className="hr-link" onClick={() => onSave(null)}>Cancel this interview</button>}
        <Buttons onClose={onClose} label="Save" />
      </form>
    </Modal>
  )
}

function template(kind, c, job) {
  const hi = `Hello ${(c.name || "").split(" ")[0] || "there"},\n\n`
  const bye = "\n\nRegards,\nHR Team\nCogentix Research"
  const role = job ? `the ${job.title} role` : "a role"
  const iv = c.interview
  if (kind === "interview") return { subject: `Interview with Cogentix Research${job ? `: ${job.title}` : ""}`, text: `${hi}Thank you for applying for ${role} at Cogentix Research. We would like to speak with you.\n\nWhen: ${iv ? `${dateTime(iv.at)} IST` : "[date and time]"}\nHow: ${iv?.mode || "[video call]"}${iv?.where ? `\nWhere: ${iv.where}` : ""}${iv?.with ? `\nWith: ${iv.with}` : ""}\n\nPlease reply to confirm, or suggest another time.${bye}` }
  if (kind === "reject") return { subject: "Your application to Cogentix Research", text: `${hi}Thank you for applying for ${role} at Cogentix Research. We have decided not to take your application forward this time.\n\nWe wish you the best in your search.${bye}` }
  if (kind === "offer") return { subject: `Offer from Cogentix Research${job ? `: ${job.title}` : ""}`, text: `${hi}We are pleased to offer you ${role} at Cogentix Research.\n\nStart date: [date]\nSalary: [amount]\n\nPlease reply to confirm by [date].${bye}` }
  return { subject: "", text: `${hi}${bye}` }
}

function Email({ c, job, first, onClose, onSend }) {
  const [m, setM] = useState(() => template(first, c, job))
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState("")
  const blank = /\[[^\]]+\]/.test(m.text)
  const submit = async e => {
    e.preventDefault()
    setBusy(true)
    setProblem("")
    try { await onSend(m); onClose() } catch (x) { setProblem(x.message); setBusy(false) }
  }
  return (
    <Modal isOpen onClose={onClose} title={`Email ${c.name || c.emails[0]}`} size="lg">
      <form className="hr-form" onSubmit={submit}>
        {problem && <p className="hr-error wide" role="alert">{problem}</p>}
        <label className="wide">Start from<select defaultValue={first} onChange={e => setM(template(e.target.value, c, job))}><option value="">Blank</option><option value="interview">Interview invitation</option><option value="reject">Not selected</option><option value="offer">Offer</option></select></label>
        <label className="wide">Subject<input required value={m.subject} onChange={e => setM({ ...m, subject: e.target.value })} /></label>
        <label className="wide">Message<textarea required rows={12} value={m.text} onChange={e => setM({ ...m, text: e.target.value })} /></label>
        <p className="wide hr-soft">{blank ? "Fill in the parts in [brackets] before sending." : `Goes to ${c.emails[0]} from info@surveyfieldwork.com.`}</p>
        <Buttons onClose={onClose} label={busy ? "Sending…" : "Send"} busy={busy || blank} />
      </form>
    </Modal>
  )
}

function Hire({ job, onClose, onSave }) {
  const [problem, setProblem] = useState("")
  return (
    <Modal isOpen onClose={onClose} title="Hire">
      <form className="hr-form" onSubmit={async e => { e.preventDefault(); try { await onSave(Object.fromEntries(new FormData(e.currentTarget))) } catch (x) { setProblem(x.message) } }}>
        {problem && <p className="hr-error wide" role="alert">{problem}</p>}
        <label>Job title<input name="title" defaultValue={job?.title || ""} required /></label>
        <label>Department<input name="department" /></label>
        <label>Joining date<input name="joined_on" type="date" /></label>
        <p className="wide hr-soft">This adds them to Employees and moves them to Hired. No email is sent.</p>
        <Buttons onClose={onClose} label="Hire" />
      </form>
    </Modal>
  )
}
