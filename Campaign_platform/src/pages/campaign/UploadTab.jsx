import { useRef, useState } from "react"
import Button from "../../components/ui/Button"
import { L, Th } from "../../components/ui/ListTable"
import { BRANDS, WAITING, follow, n, sendFile } from "./campaignApi"
import Place from "./Place"

const START = { mapping: null, icp_map: {}, default_icp: "", replace: false }
const body = c => ({ ...c, mapping: c.mapping || "" })

const Figure = ({ label, value, note }) => (
  <div className="cmp-fig"><strong>{n(value)}</strong><span>{label}</span>{note && <small>{note}</small>}</div>
)

export default function UploadTab({ onDone, onShowRecords }) {
  const [file, setFile] = useState(null)
  const [choice, setChoice] = useState(START)
  const [view, setView] = useState(null)
  const [state, setState] = useState("idle") // idle | reading | ready | saving | done
  const [percent, setPercent] = useState(0)
  const [result, setResult] = useState(null)
  const [error, setError] = useState("")
  const [over, setOver] = useState(false)
  const input = useRef(null)
  const latest = useRef(0)

  const preview = async (f, c, had) => {
    const mine = ++latest.current
    setFile(f); setChoice(c); setState("reading"); setError("")
    try {
      const d = await sendFile("/upload/preview", f, body(c))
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
    setState("saving"); setPercent(0); setError("")
    try {
      const { job_id } = await sendFile("/upload/import", file, body(choice))
      setResult(await follow(job_id, setPercent))
      setState("done")
      onDone()
    } catch (e) {
      setError(e.message)
      setState("ready")
    }
  }

  const s = view?.summary
  const labels = view?.labels || {}
  const locked = state === "saving"

  if (state === "done") {
    return (
      <div className="cmp-card">
        <h2>Upload finished</h2>
        <div className="cmp-figs">
          <Figure label="added" value={result.added} />
          <Figure label="updated" value={result.updated} />
          <Figure label="repeated in the file" value={result.repeated_in_file} />
          <Figure label="not usable" value={result.skipped + result.not_saved} />
        </div>
        <Where buckets={result.buckets} labels={labels} title="Where they went" />
        <div className="cmp-row">
          <Button onClick={onShowRecords}>Show records</Button>
          <Button variant="secondary" onClick={reset}>Upload another file</Button>
        </div>
      </div>
    )
  }

  if (!view) {
    return (
      <div className="cmp-card">
        <div className={`cmp-drop${over ? " over" : ""}`} onDragOver={e => { e.preventDefault(); setOver(true) }}
             onDragLeave={() => setOver(false)} onDrop={e => { e.preventDefault(); setOver(false); open(e.dataTransfer.files[0]) }}>
          <h2>{state === "reading" ? `Reading ${file?.name}…` : "Drop a CSV or Excel file here"}</h2>
          <p>Nothing is saved until you have checked the result.</p>
          <input ref={input} type="file" accept=".csv,.tsv,.xlsx,.xlsm" hidden aria-label="CSV or Excel file"
                 onChange={e => { open(e.target.files[0]); e.target.value = "" }} />
          <Button loading={state === "reading"} onClick={() => input.current.click()}>Choose a file</Button>
        </div>
        {error && <p className="cmp-error" role="alert">{error}</p>}
        <ol className="cmp-steps">
          <li><strong>Columns</strong>Each column is matched to the right field. You can change any match.</li>
          <li><strong>Duplicates</strong>A person repeated in the file, or already stored, is kept once.</li>
          <li><strong>Cold mail bucket</strong>The ICP column puts each record with Survey Fieldwork, Cogentix Research or BIMwave.</li>
        </ol>
      </div>
    )
  }

  const unknown = view.icp_values?.filter(v => !v.icp || choice.icp_map[v.value]) || []
  const { email, linkedin_url, lead_id } = choice.mapping || {}
  const missing = !email && !linkedin_url && !lead_id
  const toSave = s ? s.new + s.updated : 0

  return (
    <div className="cmp-upload" aria-busy={state === "reading"}>
      <div className="cmp-card cmp-file">
        <div><strong>{file.name}</strong><div className="cmp-sub">{n(view.rows)} records</div></div>
        <Button variant="ghost" size="sm" disabled={locked} onClick={reset}>Choose another file</Button>
      </div>
      {error && <p className="cmp-error" role="alert">{error} {state === "failed" &&
        <button type="button" onClick={() => change({})}>Retry</button>}</p>}

      <section className="cmp-card">
        <h2>1. Columns</h2>
        {missing && <p className="cmp-error">Choose the Email or LinkedIn profile column, so each person can be recognised.</p>}
        <div className="cmp-cols">
          {view.fields.map(f => {
            const col = choice.mapping?.[f.key] || ""
            return (
              <label key={f.key} className={col ? "" : "off"}>
                <span>{f.label}</span>
                <select value={col} disabled={locked} onChange={e => map(f.key, e.target.value)}>
                  <option value="">Not in this file</option>
                  {view.columns.map(c => <option key={c} value={c}>{c}</option>)}
                </select>
                <small title={view.examples[col]}>{col && (view.examples[col] || "Empty")}</small>
              </label>
            )
          })}
        </div>
      </section>

      {s && <>
        <section className="cmp-card">
          <h2>2. Duplicates</h2>
          <div className="cmp-figs">
            <Figure label="new" value={s.new} />
            <Figure label="already stored" value={s.already_stored} note={`${n(s.updated)} will be updated`} />
            <Figure label="repeated in the file" value={s.repeated_in_file} note="Joined into one" />
            <Figure label="not usable" value={s.skipped} note={Object.entries(s.skipped_why).map(([w, c]) => `${w}: ${n(c)}`).join(". ")} />
          </div>
          {s.already_stored > 0 && (
            <fieldset className="cmp-choice" disabled={locked}>
              <legend>For records already stored</legend>
              <label><input type="radio" name="replace" checked={!choice.replace} onChange={() => change({ replace: false })} /> Fill empty fields only</label>
              <label><input type="radio" name="replace" checked={choice.replace} onChange={() => change({ replace: true })} /> Replace with what is in the file</label>
              <small>Either way, the ICP in the file is used.</small>
            </fieldset>
          )}
        </section>

        <section className="cmp-card">
          <h2>3. Cold mail bucket, by ICP</h2>
          {view.icp_blank > 0 && (
            <label className="cmp-line">
              <span>{n(view.icp_blank)} records have no ICP in the file. Put them in</span>
              <select style={L.select} value={choice.default_icp} disabled={locked} onChange={e => change({ default_icp: e.target.value })}>
                <option value="">Decide later</option>
                {BRANDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
              </select>
            </label>
          )}
          {unknown.map(v => (
            <label key={v.value} className="cmp-line">
              <span>Torpedo doesn’t know the ICP “{v.value}” ({n(v.n)} records). It means</span>
              <select style={L.select} value={choice.icp_map[v.value] || ""} disabled={locked}
                      onChange={e => change({ icp_map: { ...choice.icp_map, [v.value]: e.target.value } })}>
                <option value="">Decide later</option>
                {BRANDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                <option value="No fit">No fit, do not mail</option>
              </select>
            </label>
          ))}
          {!view.icp_blank && !unknown.length && <p className="cmp-sub">Every record has an ICP Torpedo knows.</p>}
          <Where buckets={s.buckets} labels={labels} title="Where they will go" />
          <div style={L.scroll}>
            <table style={L.table}>
              <thead><tr style={L.headRow}><Th>Record</Th><Th>Person</Th><Th>Company</Th><Th>ICP</Th><Th>Goes to</Th></tr></thead>
              <tbody>{view.sample.map((r, i) => (
                <tr key={i} style={{ borderBottom: "1px solid #f5f3ef" }}>
                  <td style={L.td}>{r.kind}</td>
                  <td style={L.td}><div style={L.first}>{r.name || "No name"}</div><div className="cmp-sub">{r.email || "No email"}</div></td>
                  <td style={L.td}>{r.company}</td>
                  <td style={L.td}>{r.icp || <span className="cmp-sub">Not set</span>}</td>
                  <td style={L.td}><Place bucket={r.bucket} note={r.reason} labels={labels} /></td>
                </tr>))}</tbody>
            </table>
          </div>
          {view.sample.length === 50 && <p className="cmp-sub">The first 50 records are shown.</p>}
        </section>

        <div className="cmp-save">
          {locked && <progress max="100" value={percent} aria-label="Upload progress" />}
          <Button size="lg" loading={locked} disabled={state !== "ready" || missing || !toSave} onClick={save}>
            {locked ? `Saving, ${percent}%` : toSave ? `Save ${n(toSave)} records` : "Nothing to save"}
          </Button>
        </div>
      </>}
    </div>
  )
}

function Where({ buckets, labels, title }) {
  return (
    <div className="cmp-where">
      <h3>{title}</h3>
      <ul>{[...BRANDS, ...WAITING].filter(([k]) => buckets?.[k]).map(([k, label]) => (
        <li key={k}><span>{labels[k] || label}</span><strong>{n(buckets[k])}</strong></li>))}</ul>
    </div>
  )
}
