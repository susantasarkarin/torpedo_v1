import { useCallback, useEffect, useState } from "react"
import Markdown from "./Markdown"
import Filters from "./Filters"
import DocViewer from "./DocViewer"
import { kbHealth, kbFacets, kbSearch, kbAsk, kbDraft, kbExportDocx, humanize, EMPTY_FILTERS } from "./kbApi"
import { useJobList, useActiveJob, isAskJob } from "./jobs"
import "./KnowledgeBase.css"

const EXAMPLES = [
  "CATI brand tracker Nigeria sample design",
  "concept test questionnaire screener",
  "CPI quotes B2B IT decision makers",
]
const KINDS = [
  ["proposal", "Proposal"],
  ["questionnaire", "Questionnaire"],
  ["case_study", "Case study"],
  ["email_reply", "Email reply"],
]
const fmt = (n) => (typeof n === "number" ? n.toLocaleString() : "–")

function HealthStrip({ health, error }) {
  if (error) return <div className="kb-health kb-health-bad">Knowledge base unavailable: {error}</div>
  if (!health) return <div className="kb-health">Checking knowledge base…</div>
  const s = health.stats || {}
  return (
    <div className={`kb-health${health.ok ? "" : " kb-health-bad"}`}>
      <span className="kb-dot" />
      {fmt(s.documents)} documents · {fmt(s.emails)} email threads · {fmt(health.vectors)} vectors
    </div>
  )
}

function Loading({ text }) {
  return <div className="kb-loading"><span className="kb-spinner" /> {text}</div>
}

function Empty({ title, onPick }) {
  return (
    <div className="kb-empty">
      <p>{title}</p>
      <div className="kb-examples">
        {EXAMPLES.map((q) => <button key={q} type="button" className="kb-example" onClick={() => onPick(q)}>{q}</button>)}
      </div>
    </div>
  )
}

function ResultCard({ r, onOpen }) {
  return (
    <article className="kb-card kb-result" onClick={() => onOpen(r.doc_id)} tabIndex={0}
      onKeyDown={(e) => e.key === "Enter" && onOpen(r.doc_id)}>
      <header>
        <h3>{r.title || "Untitled"}</h3>
        {typeof r.score === "number" && <span className="kb-score">{r.score.toFixed(3)}</span>}
      </header>
      <div className="kb-card-meta">
        {r.doc_type && <span className="kb-badge">{humanize(r.doc_type)}</span>}
        {(r.project || r.counterparty) && <span>{r.project || r.counterparty}</span>}
        {r.year && <span>{r.year}</span>}
        {r.has_table && <span className="kb-tag">table</span>}
      </div>
      {r.heading_path && <div className="kb-heading">{r.heading_path}</div>}
      {r.source_rel && <div className="kb-path">{r.source_rel}</div>}
      <div className="kb-snippet"><Markdown>{r.text}</Markdown></div>
    </article>
  )
}

function SourcesList({ citations, onOpen }) {
  if (!citations?.length) return null
  return (
    <div className="kb-sources">
      <h3>Sources</h3>
      <ol>
        {citations.map((c) => (
          <li key={`${c.n}-${c.doc_id}`} value={c.n}>
            <button type="button" className="kb-link" onClick={() => onOpen(c.doc_id)}>{c.title || c.doc_id}</button>
            <span className="kb-muted"> {[humanize(c.doc_type), c.year].filter(Boolean).join(" · ")}</span>
            {c.heading_path && <span className="kb-muted"> — {c.heading_path}</span>}
            {c.source_rel && <div className="kb-path">{c.source_rel}</div>}
          </li>
        ))}
      </ol>
    </div>
  )
}

function SearchTab({ facets, onOpen }) {
  const [q, setQ] = useState("")
  const [filters, setFilters] = useState(EMPTY_FILTERS)
  const [mode, setMode] = useState("hybrid")
  const [state, setState] = useState({ loading: false, error: "", data: null })

  const run = async (query = q) => {
    if (!query.trim()) return
    setQ(query)
    setState({ loading: true, error: "", data: null })
    try {
      setState({ loading: false, error: "", data: await kbSearch(query.trim(), filters, { mode, k: 20 }) })
    } catch (e) {
      setState({ loading: false, error: e.message, data: null })
    }
  }

  return (
    <section>
      <form className="kb-searchbar" onSubmit={(e) => { e.preventDefault(); run() }}>
        <input className="kb-input" placeholder="Search proposals, questionnaires, reports, emails…" value={q} onChange={(e) => setQ(e.target.value)} />
        <div className="kb-seg" role="group" aria-label="Mode">
          {["hybrid", "vector", "keyword"].map((m) => (
            <button key={m} type="button" className={mode === m ? "on" : ""} onClick={() => setMode(m)}>{humanize(m)}</button>
          ))}
        </div>
        <button type="submit" className="kb-btn kb-btn-primary" disabled={state.loading || !q.trim()}>Search</button>
      </form>
      <Filters facets={facets} value={filters} onChange={setFilters} />

      {state.loading && <Loading text="Searching…" />}
      {state.error && <div className="kb-error">{state.error}</div>}
      {!state.loading && !state.error && !state.data && <Empty title="Search across documents and email threads. Try:" onPick={run} />}
      {state.data && (
        <>
          <div className="kb-muted kb-resultcount">
            {state.data.results.length} result{state.data.results.length === 1 ? "" : "s"}
            {typeof state.data.took_ms === "number" ? ` · ${Math.round(state.data.took_ms)} ms` : ""}
          </div>
          {state.data.results.length === 0 && <div className="kb-empty"><p>No matches. Try fewer filters or another mode.</p></div>}
          <div className="kb-results">
            {state.data.results.map((r) => <ResultCard key={r.id} r={r} onOpen={onOpen} />)}
          </div>
        </>
      )}
    </section>
  )
}

const ago = (iso) => {
  if (!iso) return ""
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleString([], { dateStyle: "medium", timeStyle: "short" })
}
const kindLabel = (k) => (k === "ask" ? "Question" : KINDS.find(([v]) => v === k)?.[1] || humanize(k))

function StatusPill({ status }) {
  const label = status === "done" ? "Ready" : status === "failed" ? "Failed" : "Queued"
  return <span className={`kb-status kb-status-${status || "queued"}`}>{label}</span>
}

function Queued({ job }) {
  return (
    <div className="kb-queued">
      <span className="kb-spinner" />
      <div>
        <strong>Queued for Claude — usually answered within the hour.</strong>
        <div className="kb-muted">
          You can leave this page; the answer will be under “My requests”. This page checks every 30 seconds.
          {job?.queued_at || job?.created_at ? ` Queued ${ago(job.queued_at || job.created_at)}.` : ""}
        </div>
      </div>
    </div>
  )
}

function RequestsList({ title, jobs, error, activeId, onOpen, onRefresh }) {
  return (
    <aside className="kb-card kb-requests">
      <div className="kb-requests-head">
        <h3>{title}</h3>
        <button type="button" className="kb-link" onClick={onRefresh}>Refresh</button>
      </div>
      {error && <div className="kb-error">{error}</div>}
      {!error && jobs.length === 0 && <p className="kb-muted">No requests yet.</p>}
      <ul>
        {jobs.map((j) => (
          <li key={j.job_id}>
            <button type="button" className={`kb-req${activeId === j.job_id ? " on" : ""}`} onClick={() => onOpen(j)}>
              <span className="kb-req-top"><StatusPill status={j.status} /><span className="kb-muted">{kindLabel(j.kind)}</span></span>
              <span className="kb-req-text">{j.question_or_brief || "(no text)"}</span>
              <span className="kb-muted kb-req-date">{ago(j.created_at)}</span>
            </button>
          </li>
        ))}
      </ul>
    </aside>
  )
}

function JobResult({ job, onOpen, children }) {
  if (!job) return null
  return (
    <div className="kb-card kb-answer">
      {job.question_or_brief && <div className="kb-asked"><StatusPill status={job.status} /> {job.question_or_brief}</div>}
      {job.status === "queued" && <Queued job={job} />}
      {job.status === "failed" && <div className="kb-error">Claude could not complete this request. Try submitting it again.</div>}
      {job.status === "done" && children}
      {job.status === "done" && job.model && <div className="kb-muted kb-model">{job.model}{job.answered_at ? ` · answered ${ago(job.answered_at)}` : ""}</div>}
      <SourcesList citations={job.citations} onOpen={onOpen} />
    </div>
  )
}

function AskTab({ facets, onOpen }) {
  const [question, setQuestion] = useState("")
  const [filters, setFilters] = useState(EMPTY_FILTERS)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState("")
  const list = useJobList(isAskJob)
  const { job, setJob, open } = useActiveJob(list.refresh)

  const run = async (text = question) => {
    if (!text.trim()) return
    setQuestion(text)
    setSubmitting(true)
    setError("")
    try {
      const res = await kbAsk(text.trim(), filters)
      setJob({ kind: "ask", status: "queued", question_or_brief: text.trim(), ...res })
      list.refresh()
    } catch (e) {
      setError(e.message)
    } finally {
      setSubmitting(false)
    }
  }
  const openCite = (n) => {
    const c = job?.citations?.find((x) => x.n === n)
    if (c) onOpen(c.doc_id)
  }

  return (
    <section className="kb-split">
      <div className="kb-split-main">
        <form className="kb-askbox" onSubmit={(e) => { e.preventDefault(); run() }}>
          <textarea className="kb-input" rows={3} placeholder="Ask a question, e.g. What sample design did we propose for CATI brand trackers in Nigeria?"
            value={question} onChange={(e) => setQuestion(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) run() }} />
          <button type="submit" className="kb-btn kb-btn-primary" disabled={submitting || !question.trim()}>{submitting ? "Sending…" : "Ask"}</button>
        </form>
        <Filters facets={facets} value={filters} onChange={setFilters} />

        {submitting && <Loading text="Finding sources and queueing your question…" />}
        {error && <div className="kb-error">{error}</div>}
        {!submitting && !error && !job && <Empty title="Ask anything the knowledge base can answer, with sources. Try:" onPick={run} />}
        <JobResult job={job} onOpen={onOpen}>
          <Markdown onCite={openCite}>{job?.result_markdown}</Markdown>
        </JobResult>
      </div>
      <RequestsList title="My requests" jobs={list.jobs} error={list.error} activeId={job?.job_id} onOpen={open} onRefresh={list.refresh} />
    </section>
  )
}

function DraftEditor({ job }) {
  const [markdown, setMarkdown] = useState(job.result_markdown || "")
  const [view, setView] = useState("preview")
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState("")

  const download = async () => {
    setExporting(true)
    setExportError("")
    try {
      const firstHeading = markdown.match(/^#\s+(.+)$/m)?.[1]
      await kbExportDocx({ title: firstHeading || kindLabel(job.kind), markdown, kind: job.kind })
    } catch (e) {
      setExportError(e.message)
    } finally {
      setExporting(false)
    }
  }

  return (
    <>
      <div className="kb-draft-bar">
        <div className="kb-seg" role="group" aria-label="View">
          <button type="button" className={view === "preview" ? "on" : ""} onClick={() => setView("preview")}>Preview</button>
          <button type="button" className={view === "edit" ? "on" : ""} onClick={() => setView("edit")}>Edit</button>
        </div>
        <button type="button" className="kb-btn kb-btn-dark" onClick={download} disabled={exporting || !markdown.trim()}>
          {exporting ? "Preparing…" : "Download Word"}
        </button>
      </div>
      {exportError && <div className="kb-error">{exportError}</div>}
      {view === "edit"
        ? <textarea className="kb-input kb-editor" value={markdown} onChange={(e) => setMarkdown(e.target.value)} />
        : <Markdown>{markdown}</Markdown>}
    </>
  )
}

function DraftTab({ pinned, onUnpin, onOpen }) {
  const [kind, setKind] = useState("proposal")
  const [brief, setBrief] = useState("")
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState("")
  const list = useJobList((j) => !isAskJob(j))
  const { job, setJob, open } = useActiveJob(list.refresh)

  const generate = async () => {
    if (!brief.trim()) return
    let full = brief.trim()
    if (pinned.length) {
      full += "\n\nReference documents to draw on:\n" + pinned.map((d) => `- ${d.title}${d.source_rel ? ` (${d.source_rel})` : ""}`).join("\n")
    }
    setSubmitting(true)
    setError("")
    try {
      const res = await kbDraft(kind, full, {})
      setJob({ kind, status: "queued", question_or_brief: full, ...res })
      list.refresh()
    } catch (e) {
      setError(e.message)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <section className="kb-split">
      <div className="kb-split-main kb-draft">
        <div className="kb-card kb-draft-form">
          <div className="kb-seg kb-kinds" role="group" aria-label="Kind">
            {KINDS.map(([k, l]) => <button key={k} type="button" className={kind === k ? "on" : ""} onClick={() => setKind(k)}>{l}</button>)}
          </div>
          <label className="kb-label" htmlFor="kb-brief">Brief</label>
          <textarea id="kb-brief" className="kb-input" rows={6} value={brief} onChange={(e) => setBrief(e.target.value)}
            placeholder="Client, country, audience, methodology, sample size, timings, anything the draft must cover…" />
          <div className="kb-label">Reference documents</div>
          {pinned.length === 0
            ? <p className="kb-muted">None pinned. Open a document from Search or Ask and click “Use in draft”.</p>
            : (
              <div className="kb-chips">
                {pinned.map((d) => (
                  <span key={d.doc_id} className="kb-chip">
                    <button type="button" className="kb-chip-title" onClick={() => onOpen(d.doc_id)}>{d.title}</button>
                    <button type="button" onClick={() => onUnpin(d.doc_id)} aria-label="Remove">×</button>
                  </span>
                ))}
              </div>
            )}
          <div className="kb-row">
            <button type="button" className="kb-btn kb-btn-primary" onClick={generate} disabled={submitting || !brief.trim()}>
              {submitting ? "Sending…" : "Generate"}
            </button>
          </div>
        </div>

        {submitting && <Loading text="Finding reference material and queueing your draft…" />}
        {error && <div className="kb-error">{error}</div>}
        <JobResult job={job} onOpen={onOpen}>
          {job && <DraftEditor key={`${job.job_id}-${job.status}`} job={job} />}
        </JobResult>
      </div>
      <RequestsList title="My drafts" jobs={list.jobs} error={list.error} activeId={job?.job_id} onOpen={open} onRefresh={list.refresh} />
    </section>
  )
}

export default function KnowledgeBase() {
  const [tab, setTab] = useState("search")
  const [health, setHealth] = useState(null)
  const [healthError, setHealthError] = useState("")
  const [facets, setFacets] = useState(null)
  const [openDoc, setOpenDoc] = useState(null)
  const [pinned, setPinned] = useState([])

  useEffect(() => {
    kbHealth().then(setHealth).catch((e) => setHealthError(e.message))
    kbFacets().then(setFacets).catch(() => setFacets({}))
  }, [])

  const closeDoc = useCallback(() => setOpenDoc(null), [])
  const useInDraft = (doc) => {
    setPinned((p) => (p.some((d) => d.doc_id === doc._id) ? p : [...p, { doc_id: doc._id, title: doc.title || doc._id, source_rel: doc.source_rel }]))
    setOpenDoc(null)
    setTab("draft")
  }

  const tabs = [["search", "Search"], ["ask", "Ask"], ["draft", `Draft${pinned.length ? ` (${pinned.length})` : ""}`]]

  return (
    <div className="kb-page">
      <div className="kb-head">
        <div>
          <h1>Knowledge Base</h1>
          <p className="kb-sub">Search past proposals, questionnaires, reports and email threads, ask questions with sources, and draft new documents.</p>
        </div>
        <HealthStrip health={health} error={healthError} />
      </div>

      <nav className="kb-tabs" role="tablist">
        {tabs.map(([k, l]) => (
          <button key={k} type="button" role="tab" aria-selected={tab === k} className={tab === k ? "on" : ""} onClick={() => setTab(k)}>{l}</button>
        ))}
      </nav>

      {/* Tabs stay mounted so results survive switching. */}
      <div hidden={tab !== "search"}><SearchTab facets={facets} onOpen={setOpenDoc} /></div>
      <div hidden={tab !== "ask"}><AskTab facets={facets} onOpen={setOpenDoc} /></div>
      <div hidden={tab !== "draft"}>
        <DraftTab pinned={pinned} onUnpin={(id) => setPinned((p) => p.filter((d) => d.doc_id !== id))} onOpen={setOpenDoc} />
      </div>

      {openDoc && <DocViewer docId={openDoc} onClose={closeDoc} onUseInDraft={useInDraft} />}
    </div>
  )
}
