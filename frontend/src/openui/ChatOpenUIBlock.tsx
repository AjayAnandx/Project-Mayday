import { lazy, Suspense, useMemo } from 'react'
import { hasMailText } from '../hooks/useChat'
import { useChatContext } from '../context/ChatContext'
import type { UiPayload } from '../types/chat'

// OpenUI + Zod load only when a card is first shown, keeping them out of the main bundle.
const OpenUIBlock = lazy(() => import('./OpenUIBlock').then(m => ({ default: m.OpenUIBlock })))

/** OpenUIBlock wired to the chat: buttons send messages or approve paused phases. */
export function ChatOpenUIBlock({ ui, expandable = true, streaming = false }: { ui: UiPayload; expandable?: boolean; streaming?: boolean }) {
  const { sendMessage, confirmPhase, messages } = useChatContext()
  const tainted = useMemo(() => hasMailText(messages), [messages])
  return (
    <Suspense fallback={<p className="text-xs text-overlay1 animate-pulse">Loading…</p>}>
      <OpenUIBlock ui={ui} onSend={sendMessage} onConfirmPhase={confirmPhase} expandable={expandable} streaming={streaming} tainted={tainted} />
    </Suspense>
  )
}
