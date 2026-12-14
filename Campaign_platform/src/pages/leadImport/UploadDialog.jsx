import { useEffect, useLayoutEffect, useRef, useState } from "react"
import { UNITS, follow, n, sendFile, unitKey } from "./leadImportApi"

const START = { mapping: null, icp_map: {}, default_business: null, replace: false } // null: not asked yet
const body = c => ({
  mapping: c.mapping || "",
  icp_map: Object.keys(c.icp_map).length ? c.icp_map : "",
  default_business: c.default_business || "",
  replace: c.replace,
})
const unitLabel = v => UNITS.find(([k]) => k === unitKey(v))?.[1] || v

const Figure = ({ label, value, note }) => (
  <div className="li-fig"><strong>{n(value)}</strong><span>{label}</span>{note && <small>{note}</small>}</div>
)

export default function UploadDialog({ onClose, onDone, onShowPeople }) {
  const [file, setFile] = useState(null)
  const [choice, setChoice] = useState(START)
  const [view, setView] = useState(null)
  const [state, setState] = useState("idle") // idle | reading | ready | failed | saving | done
  const [percent, setPercent] = useState(0)
  const [result, setResult] = useState(null)
  const [error, setError] = useState("")
  const [over, setOver] = useState(false)
  const input = useRef(null)
  const dialog = useRef(null)
  const latest = useRef(0)
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false; latest.current++ } }, [])

  useLayoutEffect(() => {
    const d = dialog.current
    if (!d.open) d.showModal()
    return () => d.close() // gives the focus back to the button that opened it
  }, [])

  const preview = async (f, c, had) => {
    const mine = ++latest.current
    setFile(f); setChoice(c); setState("reading"); setError("")
    try {
      const d = await sendFile("/file/preview", f, body(c))
      if (mine !== latest.current) return
      setView(d)
      setChoice({ ...c, mapping: d.mapping })
      setState("ready")
    } catch (e) {
      if (mine !== latest.current) return
      setError(e.message)
      setState(had ? "failed" : "idle")
    }
  }
  const open = f => { if (f) { setView(null); setResult(null); preview(f, START, false) } }
  const change = part => preview(file, { ...choice, ...part }, true)
  const map = (field, column) => {
    const mapping = Object.fromEntries(Object.entries(choice.mapping || {}).filter(([k, v]) => k !== field && v !== column))
    if (column) mapping[field] = column
    change({ mapping })
  }
  const reset = () => {
    latest.current++
    setFile(null); setView(null); setResult(null); setChoice(START); setState("idle"); setError("")
  }

  const save = async () => {
    const mine = ++latest.current
    setState("saving"); setPercent(0); setError("")
    try {
      const { job_id } = await sendFile("/file/import", file, body(choice))
      const r = await follow(job_id, p => { if (alive.current) setPercent(p) }, () => !alive.current || mine !== latest.current)
      if (!alive.current || mine !== latest.current) return
      setResult(r)
      setState("done")
      onDone?.()
    } catch (e) {
      if (!alive.current || mine !== latest.current) return
      setError(e.message)
      setState("ready")
    }
  }

  const s = view?.summary
  const locked = state === "saving"

  const frame = content => (
    <dialog ref={dialog} className="li-dialog" aria-labelledby="li-upload-title"
            // the file chooser's own "cancel" bubbles up to here: only the popup's counts
            onCancel={e => { if (e.target !== e.currentTarget) return; e.preventDefault(); if (!locked) onClose() }}
            onClose={e => { if (!e.currentTarget.open) onClose() }}>
      <header>
        <h2 id="li-upload-title">Upload file</h2>
        <button type="button" className="li-close" aria-label="Close" title={locked ? "Wait for the import to finish" : "Close"}
                disabled={locked} onClick={onClose}>×</button>
      </header>
      <div className="li-dialog-body">{content}</div>
    </dialog>
  )

  if (state === "done" && result) {
    return frame(
      <div className="li-card">
        <h3>Import finished</h3>
        <div className="li-figs">
          <Figure label="added" value={result.added} />
          <Figure label="updated" value={result.updated} />
          <Figure label="repeated in the file" value={result.repeated_in_file} />
          <Figure label="not usable" value={(result.skipped || 0) + (result.not_saved || 0)} />
        </div>
        <div className="li-row">
          <button type="button" className="li-btn" onClick={onShowPeople}>Show people</button>
          <button type="button" className="li-btn secondary" onClick={reset}>Import another file</button>
        </div>
      </div>,
    )
  }

  const picker = (
    <input ref={input} type="file" accept=".csv,.tsv,.xls,.xlsx,.xlsm" hidden aria-label="CSV or Excel file"
           onChange={e => { const f = e.target.files[0]; e.target.value = ""; open(f) }} />
  )

  if (!view) {
    return frame(
      <div className="li-card">
        <div className={`li-drop${over ? " over" : ""}`} onDragOver={e => { e.preventDefault(); setOver(true) }}
             onDragLeave={() => setOver(false)} onDrop={e => { e.preventDefault(); setOver(false); open(e.dataTransfer.files[0]) }}>
          <h3>{state === "reading" ? `Reading ${file?.name}…` : "Drop a CSV or Excel file here"}</h3>
          <p>Nothing is saved until you have checked the result.</p>
          {picker}
          <button type="button" className="li-btn" disabled={state === "reading"} onClick={() => input.current.click()}>Choose a file</button>
        </div>
        {error && <p className="li-error" role="alert">{error}</p>}
        <ol className="li-steps">
          <li><strong>Columns</strong>Each column is matched to a field. You can change any match.</li>
          <li><strong>Business unit</strong>Taken from the file’s own column, or chosen by you. It is never guessed.</li>
          <li><strong>Check</strong>Anyone already stored is kept once and only has blanks filled, plus the unit.</li>
        </ol>
      </div>,
    )
  }

  const { email, linkedin_url } = choice.mapping || {}
  const missing = !email && !linkedin_url
  const askUnit = view.business_blank > 0 && choice.default_business === null
  const toSave = s ? s.new + s.updated : 0
  // a value the person mapped stays in the list, so the choice can be changed
  const asks = v => !v.business || v.value in choice.icp_map
  const unknown = (view.business_values || []).filter(asks)
  const known = (view.business_values || []).filter(v => !asks(v))

  return frame(
    <div className="li-upload" aria-busy={state === "reading"}>
      {picker}
      <div className="li-card li-file">
        <div><strong>{file.name}</strong><div className="li-sub">{n(view.rows)} rows</div></div>
        <button type="button" className="li-btn secondary" disabled={locked} onClick={reset}>Choose another file</button>
      </div>
      {error && <p className="li-error" role="alert">{error} {state === "failed" &&
        <button type="button" onClick={() => change({})}>Retry</button>}</p>}
      {view.problem && <p className="li-error" role="alert">{view.problem}</p>}

      <section className="li-card">
        <h3>1. Columns</h3>
        {missing && <p className="li-error">Choose the Email or LinkedIn profile column, so each person can be recognised.</p>}
        <div className="li-cols">
          {(view.fields || []).map(f => {
            const col = choice.mapping?.[f.key] || ""
            return (
              <label key={f.key} className={col ? "" : "off"}>
                <span>{f.label}</span>
                <select aria-label={`Column for ${f.label}`} value={col} disabled={locked} onChange={e => map(f.key, e.target.value)}>
                  <option value="">Not in this file</option>
                  {(view.columns || []).map(c => <option key={c} value={c}>{c}</option>)}
                </select>
                <small title={view.examples?.[col]?.join?.(", ")}>{col && ((view.examples?.[col] || []).filter(Boolean).slice(0, 2).join(", ") || "Empty")}</small>
              </label>
            )
          })}
        </div>
      </section>

      {s && <>
        <section className="li-card">
          <h3>2. Business unit</h3>
          {known.length > 0 && (
            <p className="li-sub">From the file: {known.map(v => `${unitLabel(v.business)} (${n(v.n)})`).join(", ")}.</p>
          )}
          {unknown.map(v => (
            <label key={v.value} className="li-line">
              <span>Torpedo doesn’t know “{v.value}” ({n(v.n)} rows). It means</span>
              <select aria-label={`What ${v.value} means`} value={choice.icp_map[v.value] || ""} disabled={locked}
                      onChange={e => change({ icp_map: { ...choice.icp_map, [v.value]: e.target.value } })}>
                <option value="">Leave not set</option>
                {UNITS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
              </select>
            </label>
          ))}
          {view.business_blank > 0 && (
            <label className="li-line">
              <span>{view.business_blank === view.rows ? "The file has no Business unit. Give everyone in it"
                : `${n(view.business_blank)} rows have no Business unit in the file. Give them`}</span>
              <select aria-label="Business unit for rows without one" value={choice.default_business ?? "ask"} disabled={locked}
                      onChange={e => change({ default_business: e.target.value })}>
                <option value="ask" disabled>Choose…</option>
                <option value="">Leave not set</option>
                {UNITS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
              </select>
            </label>
          )}
          {s.unit_changed > 0 && <p className="li-sub">{n(s.unit_changed)} already stored {s.unit_changed === 1 ? "person moves" : "people move"} to the unit marked here.</p>}
          {!unknown.length && !view.business_blank && <p className="li-sub">Every row has a Business unit Torpedo knows.</p>}
        </section>

        <section className="li-card">
          <h3>3. People</h3>
          <div className="li-figs">
            <Figure label="new" value={s.new} />
            <Figure label="already stored" value={s.already_stored} note={`${n(s.updated)} will have blanks filled`} />
            <Figure label="repeated in the file" value={s.repeated_in_file} note="Joined into one" />
            <Figure label="not usable" value={s.skipped}
                    note={Object.entries(s.skipped_why || {}).map(([w, c]) => `${w}: ${n(c)}`).join(". ")} />
          </div>
          <label className="li-check">
            <input type="checkbox" checked={choice.replace} disabled={locked} onChange={e => change({ replace: e.target.checked })} />
            Replace what is stored with what is in the file
          </label>
          <p className="li-sub">Off: only empty fields of people already stored are filled in. The Business unit marked above applies to everyone either way.</p>

          <div className="li-scroll">
            <table className="li-table">
              <thead><tr><th>Row</th><th>Person</th><th>Company</th><th>Business unit</th></tr></thead>
              <tbody>{(view.sample || []).map((r, i) => (
                <tr key={i}>
                  <td>{r.kind}</td>
                  <td><div>{r.name || "No name"}</div><div className="li-sub">{r.email || "No email"}</div></td>
                  <td>{r.company}</td>
                  <td>{r.business ? unitLabel(r.business) : <span className="li-sub">Not set</span>}</td>
                </tr>))}</tbody>
            </table>
          </div>
          {(view.sample || []).length >= 50 && <p className="li-sub">The first 50 rows are shown.</p>}
        </section>

        <div className="li-save">
          {locked && <progress max="100" value={percent} aria-label="Import progress" />}
          <button type="button" className="li-btn" disabled={state !== "ready" || missing || askUnit || !toSave} onClick={save}>
            {locked ? `Saving, ${percent}%` : askUnit ? "Choose a Business unit first" : toSave ? `Import ${n(toSave)} people` : "Nothing to import"}
          </button>
        </div>
      </>}
    </div>,
  )
}
