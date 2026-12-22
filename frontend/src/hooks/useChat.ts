import { useState, useRef, useCallback, useEffect } from 'react'
import { ChatWebSocket } from '../services/websocket'
import type { UiPayload, WsResponse } from '../types/chat'
import { markAssistantDone, markUserSend, wireVisibility } from '../services/brainSignals'

wireVisibility()

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant' | 'tool'
  content: string
  voice_content?: string
  /** Mayday started this message itself (a check-in); voice mode speaks it. */
  proactive?: boolean
  tool_name?: string
  image_url?: string
  ui?: UiPayload
  /** Assistant text still arriving token by token (cleared by `final` / `done`). */
  streaming?: boolean
  /** This message read mail (a gmail read tool): remote images in this conversation's cards stay off (FRD 13.6.4). */
  mail?: boolean
}

const MAIL_READ_TOOLS = new Set(['gmail_list', 'gmail_read', 'gmail_search', 'gmail_thread'])
/** True when mail text is in the conversation, so a card could carry an injected, data-leaking image URL. */
export const hasMailText = (msgs: ChatMessage[]) => msgs.some(m => m.mail || (m.role === 'tool' && MAIL_READ_TOOLS.has(m.tool_name ?? '')))

export interface PendingSkill {
  name: string
  context: string
}

let msgId = 0
const nextId = () => `msg-${++msgId}`

/** Stored message → chat message. Tool results that carried an inline OpenUI card keep it. */
function restoreMessage(m: { role: string; content: string; tool_calls?: { function?: { name?: string } }[] }): ChatMessage {
  const mail = (m.tool_calls ?? []).some(tc => MAIL_READ_TOOLS.has(tc?.function?.name ?? ''))
  const base: ChatMessage = { id: nextId(), role: m.role as ChatMessage['role'], content: m.content, ...(mail ? { mail } : {}) }
  if (m.role !== 'tool' || !m.content?.includes('"ui"')) return base
  try {
    const data = JSON.parse(m.content)
    if (data && typeof data.ui?.lang === 'string') {
      return { ...base, content: data.message || data.ui.fallback_text || '', ui: data.ui, tool_name: 'tool' }
    }
  } catch { /* plain text tool result */ }
  return base
}

export function useChat() {
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const messageCountRef = useRef(0) // read by the WebSocket callbacks, which don't re-bind per render
  messageCountRef.current = messages.length
  const [connected, setConnected] = useState(false)
  const [streaming, setStreaming] = useState(false)
  const [toolCallCount, setToolCallCount] = useState(0)
  const [pendingSkill, setPendingSkill] = useState<PendingSkill | null>(null)
  const [activeSkill, setActiveSkill] = useState<string | null>(null)
  const wsRef = useRef<ChatWebSocket | null>(null)
  const currentAssistantId = useRef<string | null>(null)
  // Mid-session asking: Mayday may speak up only after the user has been idle for a while.
  const lastActivityRef = useRef(Date.now())
  const streamingRef = useRef(false)
  streamingRef.current = streaming

  const addMessage = useCallback((msg: ChatMessage) => {
    setMessages((prev) => [...prev, msg])
  }, [])

  useEffect(() => {
    const handler = (e: Event) => {
      const detail = (e as CustomEvent).detail
      addMessage({
        id: `reminder-${detail.id}`,
        role: 'assistant',
        content: `**${detail.title}** — ${detail.body}`,
      })
    }
    window.addEventListener('reminder-fired', handler)
    return () => window.removeEventListener('reminder-fired', handler)
  }, [addMessage])

  const appendToAssistant = useCallback((text: string, voiceContent?: string) => {
    setMessages((prev) => {
      const copy = [...prev]
      let last = copy[copy.length - 1]
      if (last && last.role === 'assistant') {
        copy[copy.length - 1] = { ...last, content: last.content + text, voice_content: voiceContent ?? last.voice_content }
      } else {
        const newId = nextId()
        currentAssistantId.current = newId
        copy.push({ id: newId, role: 'assistant', content: text, voice_content: voiceContent })
      }
      return copy
    })
  }, [])

  /** A streamed delta: extend the live assistant message, or start one. */
  const appendDelta = useCallback((text: string) => {
    setMessages((prev) => {
      const last = prev[prev.length - 1]
      if (last?.role === 'assistant' && last.streaming) {
        return [...prev.slice(0, -1), { ...last, content: last.content + text }]
      }
      const id = nextId()
      currentAssistantId.current = id
      return [...prev, { id, role: 'assistant', content: text, streaming: true }]
    })
  }, [])

  /** The exact text of a streamed call: replaces the live message (or adds one if nothing streamed). */
  const finalizeAssistant = useCallback((text: string, voiceContent?: string, proactive?: boolean) => {
    setMessages((prev) => {
      const last = prev[prev.length - 1]
      if (last?.role === 'assistant' && last.streaming) {
        return [...prev.slice(0, -1), { ...last, content: text, voice_content: voiceContent, proactive, streaming: false }]
      }
      if (!text) return prev
      return [...prev, { id: nextId(), role: 'assistant', content: text, voice_content: voiceContent, proactive }]
    })
  }, [])

  const closeStreaming = useCallback(() => {
    setMessages(prev => prev.some(m => m.streaming) ? prev.map(m => m.streaming ? { ...m, streaming: false } : m) : prev)
  }, [])

  // Shared server-message handler: used by /ws/chat AND by realtime worker
  // progress events forwarded over the realtime socket (ingestEvent).
  const handleServerMessage = useCallback((data: WsResponse) => {
    switch (data.type) {
      case 'token':
        setStreaming(true)
        if (data.stream) appendDelta(data.content || '')
        else appendToAssistant(data.content || '', data.voice_content)
        break
      case 'final':
        setStreaming(true)
        finalizeAssistant(data.content || '', data.voice_content ?? data.speech, data.proactive)
        break
      case 'tool_call':
        addMessage({
          id: nextId(),
          role: 'tool',
          content: data.result || '',
          tool_name: data.name,
          image_url: data.image_url,
          ui: data.ui,
        })
        setToolCallCount((c) => c + 1)
        break
      case 'done':
        setStreaming(false)
        closeStreaming()
        currentAssistantId.current = null
        markAssistantDone()
        break
      case 'error':
        closeStreaming()
        addMessage({ id: nextId(), role: 'assistant', content: `Error: ${data.content}` })
        setStreaming(false)
        break
      case 'skill_suggested':
        setPendingSkill({ name: data.name || '', context: data.content || '' })
        break
      case 'skill_activated':
        setPendingSkill(null)
        setActiveSkill(data.name || '')
        break
      case 'skill_deactivated':
        setActiveSkill(null)
        break
      case 'approval_gate': {
        // The backend can announce the same pause twice (socket + engine); keep one card per
        // pending phase. "Approved" notices (no ui) clear the card.
        const msg: ChatMessage = { id: nextId(), role: 'tool', tool_name: 'approval', content: data.message || '', ui: data.ui }
        setMessages(prev => {
          const last = prev[prev.length - 1]
          const lastIsApproval = last?.role === 'tool' && last.tool_name === 'approval' && !!last.ui
          if (!data.ui) return lastIsApproval ? prev.slice(0, -1) : prev
          return lastIsApproval ? [...prev.slice(0, -1), msg] : [...prev, msg]
        })
        break
      }
      case 'conversation_loaded':
        if (data.conversation) {
          const msgs = data.conversation.messages.map((m) => restoreMessage(m))
          setMessages(msgs)
        }
        break
      case 'music':
        window.dispatchEvent(new CustomEvent('mayday-music', { detail: data }))
        break
    }
  }, [addMessage, appendToAssistant, appendDelta, finalizeAssistant, closeStreaming])

  // Ingest engine events arriving over another socket (realtime worker progress).
  const ingestEvent = useCallback((data: WsResponse) => {
    handleServerMessage(data)
  }, [handleServerMessage])

  const addUserMessage = useCallback((text: string) => {
    if (!text.trim()) return
    lastActivityRef.current = Date.now()
    addMessage({ id: nextId(), role: 'user', content: text })
  }, [addMessage])

  useEffect(() => {
    const ws = new ChatWebSocket('/ws/chat', {
      onMessage: (data: WsResponse) => handleServerMessage(data),
      onOpen: () => {
        setConnected(true)
        setStreaming(false)
        currentAssistantId.current = null
        // A due check-in opens an EMPTY chat. After a reconnect the server's conversation is empty
        // even though one is on screen, so the client must not ask then.
        if (messageCountRef.current === 0) ws.sendFollowupOpener()
      },
      onClose: () => setConnected(false),
    })
    ws.connect()
    wsRef.current = ws
    // Coming back to the tab is a "visit" too.
    const onVisible = () => {
      if (document.visibilityState === 'visible' && messageCountRef.current === 0) ws.sendFollowupOpener()
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      document.removeEventListener('visibilitychange', onVisible)
      ws.disconnect()
    }
  }, [handleServerMessage])

  // Mid-session asking ("did you prepare for tomorrow's exam?"): while the tab is visible and the user has
  // been idle (no typing, clicks, voice) for IDLE_MS, ask the server every POLL_MS whether a question is due.
  // The server decides (due, not in focus mode, not already asked); most polls return nothing.
  useEffect(() => {
    const IDLE_MS = 90_000
    const POLL_MS = 5 * 60_000
    const bump = () => { lastActivityRef.current = Date.now() }
    const events = ['keydown', 'pointerdown', 'input']
    events.forEach(e => window.addEventListener(e, bump, true))
    const id = setInterval(() => {
      if (document.visibilityState !== 'visible' || streamingRef.current) return
      if (Date.now() - lastActivityRef.current < IDLE_MS) return
      wsRef.current?.sendFollowupPoll()
    }, POLL_MS)
    return () => {
      clearInterval(id)
      events.forEach(e => window.removeEventListener(e, bump, true))
    }
  }, [])

  const sendMessage = useCallback(
    (text: string) => {
      if (!text.trim() || !wsRef.current) return
      lastActivityRef.current = Date.now()
      addMessage({ id: nextId(), role: 'user', content: text })
      markUserSend(text.length)
      wsRef.current.send({ type: 'message', content: text })
    },
    [addMessage],
  )

  const newConversation = useCallback(() => {
    setMessages([])
    setStreaming(false)
    setPendingSkill(null)
    setActiveSkill(null)
    currentAssistantId.current = null
    wsRef.current?.send({ type: 'new_conversation' })
  }, [])

  const confirmSkill = useCallback((name: string) => {
    setPendingSkill(null)
    wsRef.current?.sendConfirmSkill(name)
  }, [])

  const dismissSkill = useCallback(() => {
    setPendingSkill(null)
    wsRef.current?.sendDismissSkill()
  }, [])

  const addSystemMessage = useCallback((content: string) => {
    addMessage({ id: nextId(), role: 'assistant', content })
  }, [addMessage])

  const confirmPhase = useCallback((phase: string) => {
    wsRef.current?.sendConfirmPhase(phase)
  }, [])

  const sendMusicCommand = useCallback((payload: { action: string; video_id?: string; title?: string; artist?: string; thumb?: string; language?: string }) => {
    wsRef.current?.sendMusicCommand(payload)
  }, [])

  return {
    messages,
    connected,
    streaming,
    sendMessage,
    confirmPhase,
    newConversation,
    toolCallCount,
    pendingSkill,
    activeSkill,
    confirmSkill,
    dismissSkill,
    addSystemMessage,
    sendMusicCommand,
    ingestEvent,
    addUserMessage,
  }
}
