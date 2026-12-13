/**
 * Campaign: upload a file, join duplicates, and see which cold mail bucket the
 * ICP puts every record in. Rules: backend/leads/campaign_{upload,duplicates,buckets}.py.
 */
import { useCallback, useEffect, useState } from "react"
import { useSearchParams } from "react-router-dom"
import { get } from "./campaignApi"
import RecordsTab from "./RecordsTab"
import UploadTab from "./UploadTab"
import DuplicatesTab from "./DuplicatesTab"
import "./campaign.css"

const TABS = [["upload", "Upload"], ["duplicates", "Duplicates"], ["records", "Records & buckets"]]

export default function CampaignPage() {
  const [params, setParams] = useSearchParams()
  const tab = TABS.some(([k]) => k === params.get("tab")) ? params.get("tab") : "upload"
  const [summary, setSummary] = useState(null)
  const [error, setError] = useState("")

  const load = useCallback(() => get("/summary").then(d => { setSummary(d); setError("") }, e => setError(e.message)), [])
  useEffect(() => { load() }, [load])

  return (
    <div className="cmp">
      <header className="cmp-head">
        <h1 className="cx-page-title">Campaign</h1>
        <p>Upload a file. The ICP column decides which cold mail bucket each record goes to.</p>
      </header>

      {summary?.sending_paused && (
        <p className="cmp-note">
          Cold mail is paused{summary.paused_since && ` since ${new Date(summary.paused_since).toLocaleDateString("en-GB",
            { day: "numeric", month: "long" })}`}. Records are sorted into buckets; nothing is sent.
        </p>
      )}

      <nav className="cmp-tabs" aria-label="Campaign sections">
        {TABS.map(([k, label]) => (
          <button key={k} type="button" aria-current={tab === k ? "page" : undefined}
                  onClick={() => setParams(k === "upload" ? {} : { tab: k })}>{label}</button>
        ))}
      </nav>

      {error && <p className="cmp-error" role="alert">{error} <button type="button" onClick={load}>Retry</button></p>}
      {tab === "upload" && <UploadTab onDone={load} onShowRecords={() => setParams({ tab: "records" })} />}
      {tab === "duplicates" && <DuplicatesTab onDone={load} />}
      {tab === "records" && <RecordsTab summary={summary} onChanged={load} />}
    </div>
  )
}
