import { useEffect, useState } from "react"
import { RefreshCw, Check, X, GitBranch, Rocket } from "lucide-react"
import { notify } from "../../utils/notify"
import { formatDateTime } from "../../utils/format"
import { marketingApi } from "./api"

// Marketing > Websites: growth proposals from the daily analysis (traffic + rankings).
// Approve or reject each change. "Commit" applies an approved file change to the local
// site clone on a branch; nothing is pushed or deployed from here.
const api = marketingApi("/api/marketing")

const TYPE_LABEL = {
  title: "Title", meta_description: "Meta description", update_page: "Update page", new_article: "New article",
  internal_link: "Internal link", cta_text: "Call to action", schema: "Structured data",
  robots_policy: "AI crawler access", llms_txt: "llms.txt", sitemap: "Sitemap",
}

const STATUS_TEXT = {
  drafting: "AI writing the exact edit (within the hour)",
  drafted: "Edit drafted",
  manual: "Needs a developer",
}

const EDIT_PRE = { whiteSpace: "pre-wrap", margin: 0, fontSize: 13, maxHeight: 240, overflow: "auto", padding: 8, borderRadius: 6 }

function Proposal({ p, onChange }) {
  const [busy, setBusy] = useState(false)
  const act = async (path, label) => {
    setBusy(true)
    try {
      const r = await api(`/growth/proposals/${p.id}/${path}`, { method: "POST" })
      notify(label, "success")
      onChange(r)
    } catch (e) {
      notify(e.message, "error")
    } finally {
      setBusy(false)
    }
  }
  const deploy = async () => {
    if (!window.confirm(`Deploy this change to ${p.site} now? It merges the branch, pushes to GitHub and updates the live site.`)) return
    setBusy(true)
    try {
      const r = await api(`/growth/proposals/${p.id}/deploy`, { method: "POST" })
      notify("Deploying…", "success")
      onChange(r)
    } catch (e) {
      notify(e.message, "error")
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="mk-card" style={{ padding: "14px 16px", marginBottom: 12 }}>
      <div style={{ display: "flex", justifyContent: "space-between", gap: 12, alignItems: "flex-start" }}>
        <div>
          <span className="mk-pill">{TYPE_LABEL[p.type] || p.type}</span>{" "}
          <span className="mk-muted">{p.source === "rule" ? "rule" : "Claude"} · {p.site}</span>
          <h3 style={{ margin: "6px 0 4px", fontSize: 15 }}>{p.title}</h3>
          {p.url && <div className="mk-muted" style={{ fontSize: 12 }}>{p.url}</div>}
        </div>
        <div className="mk-actions" style={{ flexShrink: 0 }}>
          {p.status === "proposed" && (
            <>
              <button className="btn btn-primary" disabled={busy} onClick={() => act("approve", "Approved")}><Check size={14} /> Approve</button>
              <button className="btn btn-secondary" disabled={busy} onClick={() => act("reject", "Rejected")}><X size={14} /> Reject</button>
            </>
          )}
          {(p.status === "approved" || p.status === "drafted") && (
            <button className="btn btn-primary" disabled={busy} onClick={() => act("publish", "Committed to the local branch")}>
              <GitBranch size={14} /> Commit to branch
            </button>
          )}
          {(p.status === "committed" || p.status === "deploy_failed") && (
            <>
              {p.branch && <span className="mk-muted" style={{ fontSize: 12 }}>{p.branch}</span>}
              <button className="btn btn-primary" disabled={busy} onClick={deploy}><Rocket size={14} /> Deploy live</button>
            </>
          )}
          {!["proposed", "approved", "drafted"].includes(p.status) && (
            <span className="mk-pill">{STATUS_TEXT[p.status] || p.status}</span>
          )}
        </div>
      </div>
      {p.status === "deploy_failed" && (
        <details style={{ marginTop: 10 }}>
          <summary className="mk-muted" style={{ fontSize: 12, cursor: "pointer" }}>Deploy log</summary>
          <pre style={{ whiteSpace: "pre-wrap", margin: "6px 0 0", fontSize: 12, maxHeight: 300, overflow: "auto" }}>{p.deploy_log || "No output"}</pre>
        </details>
      )}

      {p.status === "drafted" && (
        <div style={{ marginTop: 10 }}>
          <div className="mk-muted" style={{ fontSize: 12 }}>File: {p.file}</div>
          {(p.edits || []).map((e, i) => (
            <div key={i} style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginTop: 8 }}>
              <div><div className="mk-muted" style={{ fontSize: 12 }}>Before</div><pre style={{ ...EDIT_PRE, background: "#fdecec" }}>{e.before || "(new file)"}</pre></div>
              <div><div className="mk-muted" style={{ fontSize: 12 }}>After</div><pre style={{ ...EDIT_PRE, background: "#e8f7ec" }}>{e.after}</pre></div>
            </div>
          ))}
          {p.note && <p className="mk-muted" style={{ fontSize: 12, margin: "8px 0 0" }}>{p.note}</p>}
        </div>
      )}
      {p.status === "manual" && p.reason && (
        <p className="mk-muted" style={{ fontSize: 12, margin: "8px 0 0" }}>{p.reason}</p>
      )}
      {p.status !== "drafted" && (p.before || p.after) && (
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginTop: 10 }}>
          <div><div className="mk-muted" style={{ fontSize: 12 }}>Before</div><pre style={{ whiteSpace: "pre-wrap", margin: 0, fontSize: 13 }}>{p.before || "—"}</pre></div>
          <div><div className="mk-muted" style={{ fontSize: 12 }}>After</div><pre style={{ whiteSpace: "pre-wrap", margin: 0, fontSize: 13 }}>{p.after}</pre></div>
        </div>
      )}
      {p.rationale && <p style={{ margin: "10px 0 4px", fontSize: 13 }}>{p.rationale}</p>}
      {(p.evidence || []).length > 0 && (
        <ul className="mk-muted" style={{ margin: "4px 0", paddingLeft: 18, fontSize: 12 }}>
          {p.evidence.map((e, i) => <li key={i}>{e}</li>)}
        </ul>
      )}
      {p.metric && <div className="mk-muted" style={{ fontSize: 12 }}>Measured by: {p.metric}</div>}
    </div>
  )
}

export default function MarketingGrowth() {
  const [data, setData] = useState({ proposals: [], runs: [] })
  const [status, setStatus] = useState("action")
  const [loading, setLoading] = useState(true)
  const [running, setRunning] = useState(false)

  const load = async (s = status) => {
    try {
      setData(await api(`/growth/proposals?status=${encodeURIComponent(s)}`))
    } catch (e) {
      notify(e.message, "error")
    } finally {
      setLoading(false)
    }
  }
  useEffect(() => { load(status) }, [status]) // eslint-disable-line react-hooks/exhaustive-deps

  // A deploy runs in the background on the server: poll the list until nothing is "deploying"
  const anyDeploying = data.proposals.some((p) => p.status === "deploying")
  useEffect(() => {
    if (!anyDeploying) return undefined
    const timer = setInterval(() => load(status), 10000)
    return () => clearInterval(timer)
  }, [anyDeploying, status]) // eslint-disable-line react-hooks/exhaustive-deps

  // The exact edit is drafted in the background too: poll every 30s while any proposal is drafting
  const anyDrafting = data.proposals.some((p) => p.status === "drafting")
  useEffect(() => {
    if (!anyDrafting) return undefined
    const timer = setInterval(() => load(status), 30000)
    return () => clearInterval(timer)
  }, [anyDrafting, status]) // eslint-disable-line react-hooks/exhaustive-deps

  const runNow = async () => {
    setRunning(true)
    try {
      await api("/growth/run", { method: "POST", body: JSON.stringify({}) })
      notify("Analysis run for every site", "success")
      await load(status)
    } catch (e) {
      notify(e.message, "error")
    } finally {
      setRunning(false)
    }
  }

  const onChange = () => load(status)
  const lastRuns = (data.runs || []).slice(0, 4)

  return (
    <div className="mk-card" style={{ padding: 18, marginBottom: 24 }}>
      <div className="mk-section-head" style={{ marginBottom: 12 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 18 }}>Growth proposals</h2>
          <p className="mk-muted" style={{ margin: "4px 0 0" }}>
            Changes that would bring more visitors and better rankings, from the daily analysis of Search Console, GA4, the tracker, the SEO audit and the content scores, plus new articles drafted from our own documents. Each needs your approval.
          </p>
        </div>
        <div className="mk-actions">
          <select value={status} onChange={(e) => setStatus(e.target.value)} className="form-input" style={{ width: "auto" }}>
            <option value="action">Needs your action</option>
            <option value="proposed">Waiting for approval</option>
            <option value="approved">Approved</option>
            <option value="drafting">AI writing the edit</option>
            <option value="drafted">Edit drafted</option>
            <option value="committed">Committed to branch</option>
            <option value="deploying">Deploying</option>
            <option value="live">Live</option>
            <option value="deploy_failed">Deploy failed</option>
            <option value="manual">Needs a developer</option>
            <option value="rejected">Rejected</option>
            <option value="all">All</option>
          </select>
          <button className="btn btn-secondary" onClick={runNow} disabled={running}>
            <RefreshCw size={14} className={running ? "animate-spin" : ""} /> {running ? "Analysing…" : "Run analysis now"}
          </button>
        </div>
      </div>

      {lastRuns.length > 0 && (
        <div className="mk-muted" style={{ fontSize: 12, marginBottom: 12 }}>
          Last runs: {lastRuns.map((r) => `${r.site} ${formatDateTime(r.at)} · Claude ${r.claude} · ${r.stored} new`).join("  |  ")}
        </div>
      )}

      {loading ? <div className="loading-spinner" /> : data.proposals.length === 0 ? (
        <div className="empty-state py-6"><h3>Nothing here</h3><p>Proposals appear after the daily analysis, or run it now.</p></div>
      ) : (
        data.proposals.map((p) => <Proposal key={p.id} p={p} onChange={onChange} />)
      )}
    </div>
  )
}
