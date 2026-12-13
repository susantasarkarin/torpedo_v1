/**
 * Lead Import: bring people in from Skrapp lists and uploaded files, and give
 * each one a Business unit. Backend: backend/routers/lead_import.py.
 */
import { useCallback, useEffect, useRef, useState } from "react"
import { useSearchParams } from "react-router-dom"
import { get } from "./leadImportApi"
import PeopleTab from "./PeopleTab"
import SkrappTab from "./SkrappTab"
import UploadTab from "./UploadTab"
import "./leadImport.css"

const TABS = [["people", "People"], ["skrapp", "Skrapp"], ["upload", "Upload file"]]
const FAST = 3000 // while a pull is running
const SLOW = 60000

export default function LeadImportPage() {
  const [params, setParams] = useSearchParams()
  const asked = params.get("tab")
  const tab = TABS.some(([k]) => k === asked) ? asked : "people"
  const [summary, setSummary] = useState(null)
  const [error, setError] = useState("")
  const [reloadKey, setReloadKey] = useState(0)
  const [origin, setOrigin] = useState("")
  const latest = useRef(0)
  const alive = useRef(true)
  const wasRunning = useRef(false)
  useEffect(() => { alive.current = true; return () => { alive.current = false; latest.current++ } }, [])

  const load = useCallback(async () => {
    const mine = ++latest.current
    try {
      const d = await get("/summary")
      if (mine !== latest.current) return
      setSummary(d)
      setError("")
      const running = !!d?.skrapp?.running
      // a pull just finished: the People list has new rows
      if (wasRunning.current && !running) setReloadKey(k => k + 1)
      wasRunning.current = running
    } catch (e) {
      if (mine === latest.current) setError(e.message)
    }
  }, [])

  const running = !!summary?.skrapp?.running
  useEffect(() => {
    load()
    const t = setInterval(load, running ? FAST : SLOW)
    return () => clearInterval(t)
  }, [load, running])

  const go = (k, from = "") => { setOrigin(from); setParams(k === "people" ? {} : { tab: k }) }

  return (
    <div className="li">
      <header className="li-head">
        <h1 className="cx-page-title">Lead Import</h1>
        <p>Bring people in from Skrapp or a file. Each person can have a Business unit. Nothing here sends mail.</p>
      </header>

      <nav className="li-tabs" aria-label="Lead Import sections">
        {TABS.map(([k, label]) => (
          <button key={k} type="button" aria-current={tab === k ? "page" : undefined} onClick={() => go(k)}>{label}</button>
        ))}
      </nav>

      {error && <p className="li-error" role="alert">{error} <button type="button" onClick={load}>Retry</button></p>}

      {tab === "people" && <PeopleTab key={origin} summary={summary} initialOrigin={origin} reloadKey={reloadKey} onChanged={load} />}
      {tab === "skrapp" && <SkrappTab summary={summary} onReload={load} />}
      {tab === "upload" && <UploadTab onDone={load} onShowPeople={() => go("people", "file")} />}
    </div>
  )
}
