/**
 * Lead Import: the people brought in, each with a Business unit, and a popup
 * to upload a file. Backend: backend/routers/lead_import.py.
 */
import { useCallback, useEffect, useRef, useState } from "react"
import { get } from "./leadImportApi"
import PeopleList from "./PeopleList"
import UploadDialog from "./UploadDialog"
import "./leadImport.css"

const REFRESH = 60000

export default function LeadImportPage() {
  const [summary, setSummary] = useState(null)
  const [error, setError] = useState("")
  const [reloadKey, setReloadKey] = useState(0)
  const [view, setView] = useState({ key: 0, origin: "" }) // a new key starts the list afresh
  const [uploading, setUploading] = useState(false)
  const latest = useRef(0)
  useEffect(() => () => { latest.current++ }, [])

  const load = useCallback(async () => {
    const mine = ++latest.current
    try {
      const d = await get("/summary")
      if (mine !== latest.current) return
      setSummary(d)
      setError("")
    } catch (e) {
      if (mine === latest.current) setError(e.message)
    }
  }, [])
  useEffect(() => {
    load()
    const t = setInterval(load, REFRESH)
    return () => clearInterval(t)
  }, [load])

  return (
    <div className="li">
      <header className="li-head">
        <div>
          <h1 className="cx-page-title">Lead Import</h1>
          <p>Bring people in from a file. Each person can have a Business unit. Nothing here sends mail.</p>
        </div>
        <button type="button" className="li-btn" aria-haspopup="dialog" onClick={() => setUploading(true)}>Upload file</button>
      </header>

      {error && <p className="li-error" role="alert">{error} <button type="button" onClick={load}>Retry</button></p>}

      <PeopleList key={view.key} summary={summary} initialOrigin={view.origin} reloadKey={reloadKey} onChanged={load} />
      {uploading && (
        <UploadDialog
          onClose={() => setUploading(false)}
          onDone={() => { load(); setReloadKey(k => k + 1) }}
          onShowPeople={() => { setUploading(false); setView(v => ({ key: v.key + 1, origin: "file" })) }}
        />
      )}
    </div>
  )
}
