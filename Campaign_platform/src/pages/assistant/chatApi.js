import { buildApiUrl } from "../../config"
import { authFetch } from "../../utils/api"

// Client for the AI Assistant chat API (/api/kb/chat, /api/kb/conversations).

const errorFrom = async (res) => {
  const data = await res.json().catch(() => ({}))
  const detail = typeof data.detail === "string" ? data.detail : null
  return new Error(detail || `Request failed (${res.status})`)
}

async function call(path, options) {
  const res = await authFetch(buildApiUrl(`/api/kb${path}`), options)
  if (!res.ok) throw await errorFrom(res)
  return res.json()
}

// Omit conversationId to start a new conversation; the response carries its id.
export const sendChat = (conversationId, message) =>
  call("/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(conversationId ? { conversation_id: conversationId, message } : { message }),
  })

export const listConversations = (limit = 50) => call(`/conversations?limit=${limit}`)
export const getConversation = (id) => call(`/conversations/${encodeURIComponent(id)}`)
export const deleteConversation = (id) =>
  call(`/conversations/${encodeURIComponent(id)}`, { method: "DELETE" })
