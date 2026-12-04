import { useEffect, useState } from "react"
import Markdown from "./Markdown"
import { kbDocument, humanize, citationText } from "./kbApi"

const itemLabel = (x) =>
  typeof x === "string" ? x : x?.source_rel || x?.path || x?.source_path || x?.title || JSON.stringify(x)

// Right-hand drawer with the full document.
export default function DocViewer({ docId, onClose, onUseInDraft }) {
  const [doc, setDoc] = useState(null)
  const [error, setError] = useState("")
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    let live = true
    setDoc(null)
    setError("")
    kbDocument(docId).then((d) => live && setDoc(d)).catch((e) => live && setError(e.message))
    return () => { live = false }
  }, [docId])

  useEffect(() => {
    const onKey = (e) => e.key === "Escape" && onClose()
    document.addEventListener("keydown", onKey)
    return () => document.removeEventListener("keydown", onKey)
  }, [onClose])

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(citationText(doc))
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      setError("Could not copy to the clipboard")
    }
  }

  const list = (label, items) =>
    items?.length ? (
      <div className="kb-meta-row">
        <dt>{label}</dt>
        <dd><ul>{items.map((x, i) => <li key={i}>{itemLabel(x)}</li>)}</ul></dd>
      </div>
    ) : null

  return (
    <>
      <div className="kb-scrim" onClick={onClose} aria-hidden="true" />
      <aside className="kb-drawer" role="dialog" aria-label="Document">
        <div className="kb-drawer-head">
          <div>
            <h2>{doc?.title || (error ? "Document" : "Loading…")}</h2>
            {doc && (
              <div className="kb-card-meta">
                {doc.doc_type && <span className="kb-badge">{humanize(doc.doc_type)}</span>}
                {(doc.project || doc.counterparty) && <span>{doc.project || doc.counterparty}</span>}
                {doc.year && <span>{doc.year}</span>}
              </div>
            )}
          </div>
          <button type="button" className="kb-x" onClick={onClose} aria-label="Close">×</button>
        </div>

        {doc && (
          <div className="kb-drawer-actions">
            <button type="button" className="kb-btn kb-btn-outline" onClick={copy}>{copied ? "Copied" : "Copy citation"}</button>
            <button type="button" className="kb-btn kb-btn-primary" onClick={() => onUseInDraft(doc)}>Use in draft</button>
          </div>
        )}

        <div className="kb-drawer-body">
          {error && <div className="kb-error">{error}</div>}
          {!doc && !error && <div className="kb-loading"><span className="kb-spinner" /> Loading document…</div>}
          {doc && (
            <>
              <dl className="kb-meta">
                <div className="kb-meta-row"><dt>Path</dt><dd className="kb-path">{doc.source_rel || doc.source_path}</dd></div>
                {doc.source && <div className="kb-meta-row"><dt>Source</dt><dd>{humanize(doc.source)}{doc.file_type ? ` · ${doc.file_type}` : ""}</dd></div>}
                {doc.party && <div className="kb-meta-row"><dt>Party</dt><dd>{doc.party}</dd></div>}
                {doc.modified && <div className="kb-meta-row"><dt>Modified</dt><dd>{new Date(doc.modified).toLocaleString()}</dd></div>}
                {list("Exact copies", doc.exact_copies)}
                {list("Versions & near-duplicates", doc.versions_and_near_duplicates)}
              </dl>
              <Markdown>{doc.markdown}</Markdown>
              {doc.sidecar_tables?.length > 0 && (
                <div className="kb-sidecars">
                  <h3>Tables</h3>
                  {doc.sidecar_tables.map((t, i) => (
                    <Markdown key={i}>{typeof t === "string" ? t : t?.markdown || t?.html || ""}</Markdown>
                  ))}
                </div>
              )}
            </>
          )}
        </div>
      </aside>
    </>
  )
}
