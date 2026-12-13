import { useCallback, useEffect, useRef, useState } from "react"
import { useNavigate } from "react-router-dom"
import { LeadStatusBadge } from "../../components/leads/LeadTable"
import Button from "../../components/ui/Button"
import { L, Pager, Row, Th } from "../../components/ui/ListTable"
import { confirmAction, notify } from "../../utils/notify"
import { BRANDS, COUNTRIES, WAITING, download, get, leads, n, post, toVendorLeads } from "./campaignApi"
import Place from "./Place"

const brand = Object.fromEntries(BRANDS)
const MORE = [["lead_status", "Any reply status", ["Positive", "Needs Human", "Neutral", "Negative"]],
  ["seniority", "Any seniority", ["C-Level", "VP", "Director", "Manager", "IC"]], ["location", "Any country", COUNTRIES]]

export default function RecordsTab({ summary, onChanged, startIn = "" }) {
  const navigate = useNavigate()
  const [filter, setFilter] = useState({ bucket: startIn, q: "", reason: "", status: "", lead_status: "", seniority: "", location: "", page: 1, limit: 50 })
  const [typed, setTyped] = useState("")
  const [data, setData] = useState(null)
  const [error, setError] = useState("")
  const [chosen, setChosen] = useState(new Set())
  const [busy, setBusy] = useState("")
  const latest = useRef(0)

  const load = useCallback(async () => {
    const mine = ++latest.current
    try {
      const d = await get("/records", filter)
      if (mine === latest.current) { setData(d); setError("") }
    } catch (e) {
      if (mine === latest.current) setError(e.message)
    }
  }, [filter])
  useEffect(() => { load() }, [load])

  const narrow = change => { setChosen(new Set()); setFilter(f => ({ ...f, page: 1, ...change })) }
  const pick = bucket => narrow({ bucket: filter.bucket === bucket ? "" : bucket, reason: "", status: "" })
  useEffect(() => {
    const t = setTimeout(() => { if (typed.trim() !== filter.q) narrow({ q: typed.trim() }) }, 350)
    return () => clearTimeout(t)
  }, [typed, filter.q])

  const setIcp = async (ids, icp) => {
    setBusy("icp")
    try {
      const { updated } = await post("/icp", { ids, icp })
      notify(`ICP set on ${n(updated)} record${updated === 1 ? "" : "s"}: ${brand[icp] || "No fit, do not mail"}`, "success")
      setChosen(new Set())
      await Promise.all([load(), onChanged()])
    } catch (e) { notify(e.message, "error") }
    setBusy("")
  }
  const move = async (to, send) => {
    const ids = [...chosen], s = ids.length === 1 ? "" : "s"
    if (!await confirmAction(`Move ${n(ids.length)} record${s} to ${to}?`)) return
    setBusy("move")
    try {
      const moved = await send(ids)
      notify(`${n(moved)} of ${n(ids.length)} record${s} moved to ${to}`, moved === ids.length ? "success" : "error")
      setChosen(new Set())
      await Promise.all([load(), onChanged()])
    } catch (e) { notify(e.message, "error") }
    setBusy("")
  }
  const toContacts = async ids => {
    let done = 0
    for (const id of ids) {
      try { await leads(`/${id}/move-to-contacts`, { stage: "discovery_call" }); done++ } catch { /* counted as not moved */ }
    }
    return done
  }
  const save = async () => {
    setBusy("file")
    try { await download({ ...filter, page: "", limit: "" }) } catch (e) { notify(e.message, "error") }
    setBusy("")
  }

  const rows = data?.records || []
  const b = summary?.buckets || {}
  const reasons = Object.entries(summary?.reasons?.[filter.bucket] || {}).sort((x, y) => y[1] - x[1])
  const statuses = Object.entries(summary?.statuses?.[filter.bucket] || {}).sort((x, y) => y[1] - x[1])
  const allChosen = rows.length > 0 && rows.every(r => chosen.has(r._id))
  const toggle = id => setChosen(s => { const t = new Set(s); if (!t.delete(id)) t.add(id); return t })
  // the old automatic score's suggestion, offered only when every chosen record has the same one
  const hints = new Set(rows.filter(r => chosen.has(r._id)).map(r => r.suggested_icp))
  const hint = hints.size === 1 ? [...hints][0] : null

  return (
    <>
      <section className="cmp-buckets" aria-label="Cold mail buckets">
        {BRANDS.map(([k, label]) => {
          const s = summary?.statuses?.[k] || {}
          return (
            <button key={k} type="button" className="cmp-bucket" aria-pressed={filter.bucket === k} onClick={() => pick(k)}>
              <span>{label}</span>
              <strong>{summary ? n(b[k]) : "–"}</strong>
              <small>{["Queued", "In sequence", "Finished"].map(x => `${n(s[x])} ${x.toLowerCase()}`).join(" · ")}</small>
            </button>
          )
        })}
      </section>
      <section className="cmp-waiting" aria-label="Records not in a bucket">
        {WAITING.map(([k, label, why]) => (
          <button key={k} type="button" className="cmp-wait" aria-pressed={filter.bucket === k} onClick={() => pick(k)} title={why}>
            <span>{label}</span><strong>{summary ? n(b[k]) : "–"}</strong>
          </button>
        ))}
      </section>

      <div className="cmp-card">
        <div style={L.filters}>
          <input style={L.search} type="search" value={typed} onChange={e => setTyped(e.target.value)}
                 placeholder="Search name, email, company or job title" aria-label="Search records" />
          {reasons.length > 1 && (
            <select style={L.select} value={filter.reason} onChange={e => narrow({ reason: e.target.value })} aria-label="Reason">
              <option value="">All reasons</option>
              {reasons.map(([r, c]) => <option key={r} value={r}>{r} ({n(c)})</option>)}
            </select>
          )}
          {statuses.length > 1 && (
            <select style={L.select} value={filter.status} onChange={e => narrow({ status: e.target.value })} aria-label="Cold mail status">
              <option value="">All statuses</option>
              {statuses.map(([r, c]) => <option key={r} value={r}>{r} ({n(c)})</option>)}
            </select>
          )}
          {MORE.map(([k, any, options]) => (
            <select key={k} style={L.select} value={filter[k]} onChange={e => narrow({ [k]: e.target.value })} aria-label={any.replace("Any ", "Filter by ")}>
              <option value="">{any}</option>
              {options.map(o => <option key={o} value={o}>{o === "IC" ? "Individual contributor" : o}</option>)}
            </select>
          ))}
          <Button variant="secondary" size="sm" loading={busy === "file"} onClick={save}>Download CSV</Button>
        </div>

        {chosen.size > 0 ? (
          <div className="cmp-chosen">
            <strong>{n(chosen.size)} chosen</strong>
            <span>Set ICP to</span>
            {BRANDS.map(([k, label]) => (
              <Button key={k} size="xs" variant={hint === k ? "primary" : "secondary"} disabled={busy === "icp"}
                      onClick={() => setIcp([...chosen], k)}>{label}{hint === k ? " (suggested)" : ""}</Button>
            ))}
            <Button size="xs" variant="secondary" disabled={busy === "icp"} onClick={() => setIcp([...chosen], "No fit")}>No fit</Button>
            <span className="cmp-gap">Move to</span>
            <Button size="xs" variant="secondary" disabled={Boolean(busy)} onClick={() => move("Contacts", toContacts)}>Contacts</Button>
            <Button size="xs" variant="secondary" disabled={Boolean(busy)}
                    onClick={() => move("Vendor Leads", async ids => (await toVendorLeads(ids)).transferred_count)}>Vendor Leads</Button>
            <Button size="xs" variant="ghost" onClick={() => setChosen(new Set())}>Clear</Button>
          </div>
        ) : (
          <div style={L.count}>{data ? `${n(data.total)} records` : "Loading records…"}
            {filter.bucket && <> · <button type="button" className="cmp-link" onClick={() => pick(filter.bucket)}>Show all</button></>}
          </div>
        )}

        {error && <p className="cmp-error" role="alert">{error} <button type="button" onClick={load}>Retry</button></p>}
        <div style={L.scroll}>
          <table style={L.table}>
            <thead><tr style={L.headRow}>
              <Th style={{ width: 36 }}><input type="checkbox" aria-label="Choose every record on this page" checked={allChosen}
                  onChange={() => setChosen(allChosen ? new Set() : new Set(rows.map(r => r._id)))} /></Th>
              <Th>Person</Th><Th>Email</Th><Th>Company</Th><Th>ICP</Th><Th>Goes to</Th><Th>Reply status</Th>
            </tr></thead>
            <tbody>
              {rows.map(r => (
                <Row key={r._id} onClick={() => navigate(`/admin/campaign/records/${r._id}`)}>
                  <td style={L.td} onClick={e => e.stopPropagation()}>
                    <input type="checkbox" aria-label={`Choose ${r.name || r.email}`} checked={chosen.has(r._id)} onChange={() => toggle(r._id)} />
                  </td>
                  <td style={L.td}><div style={L.first}>{r.name || "No name"}</div><div className="cmp-sub">{r.title}</div></td>
                  <td style={L.td}>{r.email || <span className="cmp-sub">None</span>}<div className="cmp-sub">{r.email && (r.email_status || "Unknown")}</div></td>
                  <td style={L.td}>{r.company_name || <span className="cmp-sub">Unknown</span>}<div className="cmp-sub">{r.company_industry}</div></td>
                  <td style={L.td}>{r.business || <span className="cmp-sub">{r.suggested_icp ? `Suggested: ${brand[r.suggested_icp]}` : "Not set"}</span>}</td>
                  <td style={L.td}><Place bucket={r.campaign_bucket} note={r.campaign_status || r.campaign_reason} labels={summary?.labels} /></td>
                  <td style={L.td}><LeadStatusBadge lead={r} onUpdated={(id, lead_status) => setData(d => ({ ...d,
                    records: d.records.map(x => x._id === id ? { ...x, lead_status } : x) }))} /></td>
                </Row>
              ))}
            </tbody>
          </table>
          {data && !rows.length && <div style={L.empty}>No records match. Clear the search or choose another bucket.</div>}
        </div>
        {data && data.total > 0 && (
          <Pager page={data.page} pages={data.pages} total={data.total} noun="records"
                 onPage={page => { setChosen(new Set()); setFilter(f => ({ ...f, page })) }}
                 pageSize={filter.limit} onPageSize={limit => narrow({ limit })} sizes={[50, 100, 200]} />
        )}
      </div>
    </>
  )
}
