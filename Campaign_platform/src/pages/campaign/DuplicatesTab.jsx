import { useCallback, useEffect, useState } from "react"
import Button from "../../components/ui/Button"
import { Pager } from "../../components/ui/ListTable"
import { confirmAction, notify } from "../../utils/notify"
import { follow, get, n, post } from "./campaignApi"

const HOW = { email: "Same email", linkedin: "Same LinkedIn profile", name: "Same name and company" }

export default function DuplicatesTab({ onDone }) {
  const [view, setView] = useState({ review: false, page: 1 })
  const [data, setData] = useState(null)
  const [error, setError] = useState("")
  const [busy, setBusy] = useState("")
  const { review } = view

  const load = useCallback(async () => {
    setData(null)
    try { setData(await get("/duplicates", view)); setError("") } catch (e) { setError(e.message) }
  }, [view])
  useEffect(() => { load() }, [load])

  const merge = async (what, key) => {
    setBusy(key)
    try {
      const { job_id } = await post("/duplicates/merge", what)
      const r = await follow(job_id)
      notify(`${n(r.records_removed)} duplicate record${r.records_removed === 1 ? "" : "s"} merged`, "success")
      await Promise.all([load(), onDone()])
    } catch (e) { notify(e.message, "error") }
    setBusy("")
  }
  const mergeAll = async () => {
    if (await confirmAction(`Merge ${n(data.extra)} duplicate records into ${n(data.people)} people? The fullest record is kept with the best email, and a copy of each merged record is stored.`)) {
      merge({ all: true }, "all")
    }
  }

  return (
    <div className="cmp-card">
      <div className="cmp-dup-head">
        <div className="cmp-switch" role="group" aria-label="Which duplicates">
          <button type="button" aria-pressed={!review} onClick={() => setView({ review: false, page: 1 })}>Sure matches{data && ` (${n(data.people)})`}</button>
          <button type="button" aria-pressed={review} onClick={() => setView({ review: true, page: 1 })}>Check these{data && ` (${n(data.to_review)})`}</button>
        </div>
        {!review && data?.people > 0 && (
          <Button loading={busy === "all"} disabled={Boolean(busy)} onClick={mergeAll}>Merge {n(data.extra)} duplicates</Button>
        )}
      </div>
      <p className="cmp-sub">{review
        ? "These may be two different people. Merge only the ones you are sure about."
        : "The same person stored more than once. The fullest record is kept with the best email; the other emails stay on it."}</p>
      {error && <p className="cmp-error" role="alert">{error} <button type="button" onClick={load}>Retry</button></p>}
      {!data && !error && <p className="cmp-sub">Comparing all records…</p>}
      {data && !data.groups.length && <p className="cmp-empty">{review ? "Nothing to check." : "No duplicates."}</p>}
      {data?.groups.map(g => {
        const key = g.records.map(r => r._id).join()
        return (
          <article key={key} className="cmp-dup">
            <header>
              <span>{g.review || HOW[g.how]}{g.icp_conflict && " · The ICPs differ, so the merged record goes to Needs ICP"}</span>
              <Button size="xs" variant="secondary" loading={busy === key} disabled={Boolean(busy)}
                      onClick={() => merge({ groups: [g.records.map(r => r._id)] }, key)}>Merge</Button>
            </header>
            <ul>{g.records.map(r => (
              <li key={r._id} className={r._id === g.keep._id ? "keep" : ""}>
                <b>{r._id === g.keep._id ? "Keep" : "Merge"}</b>
                <span><strong>{r.name || "No name"}</strong><small>{r.title}</small></span>
                <span>{r.email || "No email"}<small>{r.email && (r.email_status || "Unknown")}</small></span>
                <span>{r.company_name}<small>{r.business || "No ICP"}</small></span>
              </li>))}</ul>
            {g.keep.other_emails.length > 0 && <footer>Main email {g.keep.email}. Also stored: {g.keep.other_emails.join(", ")}</footer>}
          </article>
        )
      })}
      {data?.pages > 1 && <Pager page={data.page} pages={data.pages} total={review ? data.to_review : data.people} noun="people"
                                 onPage={page => setView({ review, page })} />}
    </div>
  )
}
