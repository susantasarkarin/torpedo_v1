import { useCallback, useEffect, useRef, useState } from "react"
import Markdown from "../knowledge/Markdown"
import DocViewer from "../knowledge/DocViewer"
import { kbExportDocx, humanize } from "../knowledge/kbApi"
import { sendChat, listConversations, getConversation, deleteConversation } from "./chatApi"
import "../knowledge/KnowledgeBase.css"
import "./AIAssistant.css"

const SUGGESTIONS = [
  "Draft a proposal for a CATI brand tracker in Nigeria, n=1,500",
  "What CPIs did we quote for B2B IT decision makers?",
  "Write a screener for a beverage usage & attitude study",
  "Summarise our past work for FedEx",
]

const CONV_POLL_MS = 20000
const LIST_POLL_MS = 60000

let localSeq = 0
const localId = () => `local-${Date.now()}-${++localSeq}`
const keyOf = (m) => m.local_id || m.job_id

function relTime(value) {
  if (!value) return ""
  const t = new Date(value).getTime()
  if (Number.isNaN(t)) return ""
  const s = Math.max(0, Math.round((Date.now() - t) / 1000))
  if (s < 60) return "just now"
  const m = Math.round(s / 60)
  if (m < 60) return `${m}m ago`
  const h = Math.round(m / 60)
  if (h < 24) return `${h}h ago`
  const d = Math.round(h / 24)
  if (d < 7) return `${d}d ago`
  return new Date(t).toLocaleDateString()
}

const Icon = {
  plus: <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M12 5v14M5 12h14" /></svg>,
  trash: <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6M10 11v6M14 11v6" /></svg>,
  copy: <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="9" y="9" width="12" height="12" rx="2" /><path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1" /></svg>,
  check: <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><path d="M5 12l5 5L20 7" /></svg>,
  word: <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z" /><path d="M14 3v6h6M12 12v6M9 15l3 3 3-3" /></svg>,
  send: <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 19V5M5 12l7-7 7 7" /></svg>,
  menu: <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M4 6h16M4 12h16M4 18h16" /></svg>,
  chevron: <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M9 6l6 6-6 6" /></svg>,
}

function AssistantMessage({ msg, onOpenDoc, onRetry }) {
  const [showSources, setShowSources] = useState(false)
  const [copied, setCopied] = useState(false)
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState("")
  const citations = msg.citations || []
  const status = msg.status

  const openCite = (n) => {
    const c = citations.find((x) => Number(x.n) === Number(n))
    if (c?.doc_id) onOpenDoc(c.doc_id)
  }

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(msg.result_markdown || "")
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      setActionError("Could not copy to the clipboard")
    }
  }

  const download = async () => {
    setBusy(true)
    setActionError("")
    try {
      const title = (msg.question_or_brief || "AI Assistant answer").trim().slice(0, 60)
      await kbExportDocx({ title, markdown: msg.result_markdown || "" })
    } catch (e) {
      setActionError(e.message || "Download failed")
    } finally {
      setBusy(false)
    }
  }

  let body
  if (status === "done") {
    body = (
      <>
        <Markdown className="aia-md" onCite={citations.length ? openCite : undefined}>
          {msg.result_markdown || ""}
        </Markdown>
        <div className="aia-msg-tools">
          {citations.length > 0 && (
            <button
              type="button"
              className={`aia-sources-toggle${showSources ? " is-open" : ""}`}
              onClick={() => setShowSources((v) => !v)}
              aria-expanded={showSources}
            >
              {Icon.chevron} Sources ({citations.length})
            </button>
          )}
          <button type="button" className="aia-icon-btn" onClick={copy} title="Copy" aria-label="Copy">
            {copied ? Icon.check : Icon.copy}
          </button>
          <button type="button" className="aia-icon-btn" onClick={download} disabled={busy} title="Download Word" aria-label="Download Word">
            {Icon.word}
          </button>
          {actionError && <span className="aia-inline-error">{actionError}</span>}
        </div>
        {showSources && citations.length > 0 && (
          <div className="aia-sources">
            {citations.map((c) => (
              <button
                type="button"
                key={`${c.n}-${c.doc_id}`}
                className="aia-chip"
                onClick={() => c.doc_id && onOpenDoc(c.doc_id)}
                title={c.source_rel || c.title}
              >
                <span className="aia-chip-n">{c.n}</span>
                <span className="aia-chip-text">
                  {[c.title || "Untitled", c.year, humanize(c.doc_type)].filter(Boolean).join(" · ")}
                </span>
              </button>
            ))}
          </div>
        )}
      </>
    )
  } else if (status === "failed") {
    body = (
      <div className="aia-error">
        <span>{msg.error || "Something went wrong with this message."}</span>
        <button type="button" className="aia-retry" onClick={() => onRetry(msg)}>Retry</button>
      </div>
    )
  } else {
    body = (
      <div className="aia-thinking">
        <div className="aia-thinking-title">
          Thinking<span className="aia-dots"><i /><i /><i /></span>
        </div>
        {status !== "sending" && (
          <div className="aia-thinking-sub">
            Queued for Claude — the answer usually arrives within the hour. You can leave this page; it will be here when you come back.
          </div>
        )}
      </div>
    )
  }

  return (
    <div className="aia-row aia-row-ai">
      <div className="aia-avatar" aria-hidden="true">AI</div>
      <div className="aia-ai-body">{body}</div>
    </div>
  )
}

export default function AIAssistant() {
  const [conversations, setConversations] = useState([])
  const [listError, setListError] = useState("")
  const [activeId, setActiveId] = useState(null)
  const [messages, setMessages] = useState([])
  const [convLoading, setConvLoading] = useState(false)
  const [convError, setConvError] = useState("")
  const [input, setInput] = useState("")
  const [docId, setDocId] = useState(null)
  const [sidebarOpen, setSidebarOpen] = useState(false)

  const activeRef = useRef(null)
  const skipLoadRef = useRef(null)
  const threadRef = useRef(null)
  const inputRef = useRef(null)

  useEffect(() => { activeRef.current = activeId }, [activeId])

  const refreshList = useCallback(async () => {
    try {
      const data = await listConversations(50)
      setConversations(data.conversations || [])
      setListError("")
    } catch (e) {
      setListError(e.message)
    }
  }, [])

  // Replace server messages, keep local unsent/failed ones at the end.
  const mergeServer = useCallback((serverMsgs) => {
    setMessages((prev) => [...(serverMsgs || []), ...prev.filter((m) => m.local_id)])
  }, [])

  useEffect(() => { refreshList() }, [refreshList])

  // Load the open conversation.
  useEffect(() => {
    if (!activeId) return undefined
    if (skipLoadRef.current === activeId) {
      skipLoadRef.current = null
      return undefined
    }
    let live = true
    setConvLoading(true)
    setConvError("")
    setMessages([])
    getConversation(activeId)
      .then((d) => live && setMessages(d.messages || []))
      .catch((e) => live && setConvError(e.message))
      .finally(() => live && setConvLoading(false))
    return () => { live = false }
  }, [activeId])

  const hasQueued = messages.some((m) => m.status === "queued")

  // Poll while an answer is queued.
  useEffect(() => {
    if (!activeId || !hasQueued) return undefined
    const id = activeId
    const convTimer = setInterval(() => {
      getConversation(id)
        .then((d) => { if (activeRef.current === id) mergeServer(d.messages) })
        .catch(() => {})
    }, CONV_POLL_MS)
    const listTimer = setInterval(refreshList, LIST_POLL_MS)
    return () => {
      clearInterval(convTimer)
      clearInterval(listTimer)
    }
  }, [activeId, hasQueued, mergeServer, refreshList])

  // Keep the newest message in view.
  useEffect(() => {
    const el = threadRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [messages, activeId])

  const autoGrow = () => {
    const el = inputRef.current
    if (!el) return
    el.style.height = "auto"
    el.style.height = `${Math.min(el.scrollHeight, 220)}px`
  }
  useEffect(autoGrow, [input])

  const send = async (rawText, { replaceKey } = {}) => {
    const text = (rawText || "").trim()
    if (!text) return
    const convId = activeRef.current
    const lid = localId()
    const pending = { local_id: lid, question_or_brief: text, status: "sending", created_at: new Date().toISOString() }
    setMessages((prev) => [...prev.filter((m) => keyOf(m) !== replaceKey), pending])
    try {
      const res = await sendChat(convId, text)
      if (activeRef.current !== convId) {
        refreshList()
        return
      }
      if (!convId && res.conversation_id) {
        skipLoadRef.current = res.conversation_id
        activeRef.current = res.conversation_id
        setActiveId(res.conversation_id)
      }
      setMessages((prev) => prev.map((m) => (m.local_id === lid ? res : m)))
      refreshList()
    } catch (e) {
      if (activeRef.current !== convId) return
      setMessages((prev) => prev.map((m) => (m.local_id === lid ? { ...m, status: "failed", error: e.message } : m)))
    }
  }

  const submit = () => {
    if (!input.trim()) return
    const text = input
    setInput("")
    send(text)
  }

  const onKeyDown = (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault()
      submit()
    }
  }

  const retry = (msg) => send(msg.question_or_brief, { replaceKey: msg.local_id ? msg.local_id : undefined })

  const newChat = () => {
    activeRef.current = null
    setActiveId(null)
    setMessages([])
    setConvError("")
    setInput("")
    setSidebarOpen(false)
    setTimeout(() => inputRef.current?.focus(), 0)
  }

  const openConversation = (id) => {
    setSidebarOpen(false)
    if (id === activeId) return
    activeRef.current = id
    setActiveId(id)
  }

  const removeConversation = async (e, conv) => {
    e.stopPropagation()
    if (!window.confirm(`Delete "${conv.title || "this conversation"}"? This cannot be undone.`)) return
    try {
      await deleteConversation(conv.conversation_id)
      setConversations((prev) => prev.filter((c) => c.conversation_id !== conv.conversation_id))
      if (conv.conversation_id === activeId) newChat()
    } catch (err) {
      setListError(err.message)
    }
  }

  const pickSuggestion = (s) => {
    setInput(s)
    setTimeout(() => {
      const el = inputRef.current
      if (el) {
        el.focus()
        el.setSelectionRange(s.length, s.length)
      }
    }, 0)
  }

  const draftFromDoc = useCallback((doc) => {
    setDocId(null)
    setInput((prev) => `${prev ? `${prev}\n` : ""}Using "${doc?.title || "this document"}" as a reference, `)
    setTimeout(() => inputRef.current?.focus(), 0)
  }, [])
  const closeDoc = useCallback(() => setDocId(null), [])

  const empty = !activeId && messages.length === 0
  const activeTitle = conversations.find((c) => c.conversation_id === activeId)?.title

  return (
    <div className="aia-page">
      <aside className={`aia-side${sidebarOpen ? " is-open" : ""}`}>
        <button type="button" className="aia-new" onClick={newChat}>{Icon.plus} New chat</button>
        <div className="aia-conv-list">
          {listError && <div className="aia-inline-error aia-side-error">{listError}</div>}
          {conversations.length === 0 && !listError && <div className="aia-side-empty">No conversations yet</div>}
          {conversations.map((c) => (
            <div
              key={c.conversation_id}
              role="button"
              tabIndex={0}
              className={`aia-conv${c.conversation_id === activeId ? " is-active" : ""}`}
              onClick={() => openConversation(c.conversation_id)}
              onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), openConversation(c.conversation_id))}
            >
              <div className="aia-conv-main">
                <div className="aia-conv-title">{c.title || "New conversation"}</div>
                <div className="aia-conv-time">
                  {c.pending && <span className="aia-pending-dot" title="Reply pending" />}
                  {relTime(c.updated_at)}
                </div>
              </div>
              <button
                type="button"
                className="aia-conv-del"
                onClick={(e) => removeConversation(e, c)}
                title="Delete conversation"
                aria-label="Delete conversation"
              >
                {Icon.trash}
              </button>
            </div>
          ))}
        </div>
      </aside>
      {sidebarOpen && <div className="aia-side-scrim" onClick={() => setSidebarOpen(false)} aria-hidden="true" />}

      <section className="aia-main">
        <div className="aia-mobile-bar">
          <button type="button" className="aia-icon-btn" onClick={() => setSidebarOpen(true)} aria-label="Show conversations">{Icon.menu}</button>
          <span className="aia-mobile-title">{activeTitle || "AI Assistant"}</span>
          <button type="button" className="aia-icon-btn" onClick={newChat} aria-label="New chat">{Icon.plus}</button>
        </div>

        <div className="aia-thread" ref={threadRef}>
          {empty ? (
            <div className="aia-empty">
              <h1>How can I help?</h1>
              <div className="aia-suggestions">
                {SUGGESTIONS.map((s) => (
                  <button type="button" key={s} className="aia-suggestion" onClick={() => pickSuggestion(s)}>{s}</button>
                ))}
              </div>
            </div>
          ) : (
            <div className="aia-thread-inner">
              {convLoading && <div className="aia-status">Loading conversation…</div>}
              {convError && <div className="aia-inline-error">{convError}</div>}
              {messages.map((m) => (
                <div key={keyOf(m)} className="aia-turn">
                  <div className="aia-row aia-row-user">
                    <div className="aia-user-bubble">{m.question_or_brief}</div>
                  </div>
                  <AssistantMessage msg={m} onOpenDoc={setDocId} onRetry={retry} />
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="aia-composer-wrap">
          <div className="aia-composer">
            <textarea
              ref={inputRef}
              rows={1}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={onKeyDown}
              placeholder="Ask about past projects, or ask me to draft a proposal, questionnaire, case study or email…"
              aria-label="Message"
            />
            <button type="button" className="aia-send" onClick={submit} disabled={!input.trim()} aria-label="Send">
              {Icon.send}
            </button>
          </div>
          <div className="aia-composer-hint">Enter to send · Shift+Enter for a new line</div>
        </div>
      </section>

      {docId && <DocViewer docId={docId} onClose={closeDoc} onUseInDraft={draftFromDoc} />}
    </div>
  )
}
