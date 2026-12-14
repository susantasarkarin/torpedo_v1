import { useEffect, useLayoutEffect, useRef, useState } from "react"
import { UNITS, coldMail, n } from "./leadImportApi"

const people = k => `${n(k)} ${k === 1 ? "person" : "people"}`

// Shows who would be added to which campaign and who is left out, and adds them only on the button.
export default function ColdMailDialog({ ids, onClose, onAdded }) {
  const [view, setView] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const dialog = useRef(null)
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])

  useLayoutEffect(() => {
    const d = dialog.current
    if (!d.open) d.showModal()
    return () => d.close()
  }, [])

  const check = async () => {
    setError("")
    try {
      const r = await coldMail(ids, false)
      if (alive.current) setView(r)
    } catch (e) {
      if (alive.current) setError(e.message)
    }
  }
  useEffect(() => { check() }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const add = async () => {
    setBusy(true)
    setError("")
    try {
      const r = await coldMail(ids, true)
      if (alive.current) onAdded(r.total)
    } catch (e) {
      if (!alive.current) return
      setBusy(false)
      setError(`${e.done ? `${people(e.done)} added, then it stopped. ` : "Nobody was added. "}${e.message}`)
    }
  }

  const left = (view?.left_out || []).reduce((sum, r) => sum + r.n, 0)
  const on = UNITS.filter(([k]) => view?.added[k] && view.sending.includes(k)).map(([, l]) => l)

  return (
    <dialog ref={dialog} className="li-dialog li-narrow" aria-labelledby="li-cold-title"
            onCancel={e => { e.preventDefault(); if (!busy) onClose() }}
            onClose={e => { if (!e.currentTarget.open) onClose() }}>
      <header>
        <h2 id="li-cold-title">Add to cold mail</h2>
        <button type="button" className="li-close" aria-label="Close" disabled={busy} onClick={onClose}>×</button>
      </header>
      <div className="li-dialog-body">
        {error && <p className="li-error" role="alert">{error}{!view && <> <button type="button" onClick={check}>Retry</button></>}</p>}
        {!view && !error && <p className="li-sub" role="status">Checking {people(ids.length)}…</p>}
        {view && (
          <>
            <h3>{view.total ? `${people(view.total)} will be added` : "Nobody can be added"}</h3>
            {view.total > 0 && (
              <ul className="li-counts">
                {UNITS.filter(([k]) => view.added[k]).map(([k, l]) => <li key={k}><span>{l}</span><strong>{n(view.added[k])}</strong></li>)}
              </ul>
            )}
            {left > 0 && (
              <>
                <h3>{people(left)} left out</h3>
                <ul className="li-counts">
                  {view.left_out.map(r => (
                    <li key={r.why}>
                      <span>{r.why}<small>{r.names.join(", ")}{r.n > r.names.length ? ` and ${n(r.n - r.names.length)} more` : ""}</small></span>
                      <strong>{n(r.n)}</strong>
                    </li>
                  ))}
                </ul>
              </>
            )}
            {view.total > 0 && (
              <p className="li-note">
                {on.length ? `Sending is on for ${on.join(" and ")}, so mails can start going out soon after you add people.`
                  : "Sending is switched off. People wait in the campaign and no mail goes out until it is switched on."}
              </p>
            )}
            <div className="li-row li-end">
              <button type="button" className="li-btn secondary" onClick={onClose} disabled={busy}>{view.total ? "Cancel" : "Close"}</button>
              {view.total > 0 && (
                <button type="button" className="li-btn" onClick={add} disabled={busy}>
                  {busy ? "Adding…" : `Add ${people(view.total)}`}
                </button>
              )}
            </div>
          </>
        )}
      </div>
    </dialog>
  )
}
