/**
 * Campaign: every record, and the cold mail bucket its ICP puts it in.
 * The rules are the server's (backend/leads/campaign_buckets.py).
 */
import { useCallback, useEffect, useState } from "react"
import { useSearchParams } from "react-router-dom"
import { get } from "./campaignApi"
import RecordsTab from "./RecordsTab"
import UploadTab from "./UploadTab"
import DuplicatesTab from "./DuplicatesTab"
import FindLeadsTab from "./FindLeadsTab"
import "./campaign.css"

const TABS = [["records", "Records"], ["upload", "Upload"], ["find", "Find leads"], ["duplicates", "Duplicates"]]

export default function CampaignPage() {
  const [params, setParams] = useSearchParams()
  const tab = TABS.some(([k]) => k === params.get("tab")) ? params.get("tab") : "records"
  const [summary, setSummary] = useState(null)
  const [error, setError] = useState("")

  const load = useCallback(() => get("/summary").then(d => { setSummary(d); setError("") }, e => setError(e.message)), [])
  useEffect(() => { load() }, [load])

  return (
    <div className="cmp">
      <header className="cmp-head">
        <h1 className="cx-page-title">Campaign</h1>
        <p>The ICP column decides which cold mail bucket a record goes to.</p>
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
                  onClick={() => setParams(k === "records" ? {} : { tab: k })}>{label}</button>
        ))}
      </nav>

      {error && <p className="cmp-error" role="alert">{error} <button type="button" onClick={load}>Retry</button></p>}
      {tab === "records" && <RecordsTab summary={summary} onChanged={load} startIn={params.get("bucket") || ""} />}
      {tab === "upload" && <UploadTab onDone={load} onShowRecords={() => setParams({})} />}
      {tab === "find" && <FindLeadsTab onFound={load} onShowRecords={() => setParams({ bucket: "needs_icp" })} />}
      {tab === "duplicates" && <DuplicatesTab onDone={load} />}
    </div>
  )
}
