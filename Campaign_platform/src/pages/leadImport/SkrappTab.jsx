import { useEffect, useRef, useState } from "react"
import { UNITS, n, post, put, unitKey } from "./leadImportApi"

const when = iso => (iso ? new Date(iso).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "")

export default function SkrappTab({ summary, onReload }) {
  const s = summary?.skrapp
  const [pulling, setPulling] = useState(false)
  const [error, setError] = useState("")
  const [fillExisting, setFillExisting] = useState(false)
  const [choice, setChoice] = useState({}) // list id -> unit being saved
  const [done, setDone] = useState("")
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])

  if (!s) return <p className="li-sub">Loading…</p>
  const running = s.running || pulling

  const pull = async () => {
    setPulling(true); setError(""); setDone("")
    try {
      await post("/skrapp/pull")
      if (alive.current) await onReload()
      // the run may take a moment to show as running; look again so the 3 s refresh starts
      setTimeout(() => { if (alive.current) onReload() }, 2000)
    } catch (e) {
      if (alive.current) setError(e.message)
    } finally {
      if (alive.current) setPulling(false)
    }
  }

  const setList = async (list, value) => {
    setError(""); setDone("")
    setChoice(c => ({ ...c, [list.id]: value }))
    try {
      const r = await put(`/skrapp/lists/${encodeURIComponent(list.id)}/business`, { business: value, existing: fillExisting })
      if (alive.current) {
        setDone(fillExisting && r?.updated != null
          ? `${list.name}: ${n(r.updated)} people already imported were filled in.` : `${list.name}: saved for new people.`)
        await onReload()
      }
    } catch (e) {
      if (alive.current) setError(`Could not save the Business unit for ${list.name}. ${e.message}`)
    } finally {
      if (alive.current) setChoice(c => { const { [list.id]: _x, ...rest } = c; return rest })
    }
  }

  return (
    <div className="li-card">
      <div className="li-row">
        <button type="button" className="li-btn" onClick={pull} disabled={running || s.configured === false}>
          {running ? "Pulling…" : "Pull now"}
        </button>
        <p className="li-sub" role="status">
          {s.configured === false ? "Skrapp is not connected on this server." : (<>
            {s.last_run_at ? `Last pull ${when(s.last_run_at)}, ${n(s.last_new)} new ${s.last_new === 1 ? "person" : "people"}. ` : "Not pulled yet. "}
            Torpedo pulls every {s.every_minutes || 5} minutes.
            {s.credits_left != null && ` ${n(s.credits_left)} credits left.`}
          </>)}
        </p>
      </div>
      {s.last_error && <p className="li-error" role="alert">The last pull had a problem: {s.last_error}</p>}
      {error && <p className="li-error" role="alert">{error}</p>}
      {done && <p className="li-note" role="status">{done}</p>}

      <h2>Skrapp lists</h2>
      <label className="li-check">
        <input type="checkbox" checked={fillExisting} onChange={e => setFillExisting(e.target.checked)} />
        When I change a list, also fill the people already imported from it who have no Business unit
      </label>
      {s.lists?.length ? (
        <div className="li-scroll">
          <table className="li-table">
            <thead><tr><th>List</th><th>People</th><th>Business unit</th></tr></thead>
            <tbody>
              {s.lists.map(l => (
                <tr key={l.id}>
                  <td>{l.name}</td>
                  <td>{n(l.people)}</td>
                  <td>
                    <select aria-label={`Business unit for the list ${l.name}`} value={l.id in choice ? choice[l.id] : unitKey(l.business)}
                            disabled={l.id in choice} onChange={e => setList(l, e.target.value)}>
                      <option value="">Not set</option>
                      {UNITS.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
                    </select>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p className="li-sub">No lists yet. They appear after the first pull.</p>}
      <p className="li-sub">New people from a list get the list’s Business unit. A person who already has one keeps it.</p>
    </div>
  )
}
