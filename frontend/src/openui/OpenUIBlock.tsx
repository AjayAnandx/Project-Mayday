import { Component, useMemo, type ReactNode } from 'react'
import { Renderer, createParser } from '@openuidev/react-lang'
import { Maximize2 } from 'lucide-react'
import { library, safeUrl } from './library'
import { CardEnvContext } from './shared'
import type { UiPayload } from '../types/chat'

interface Props {
  ui: UiPayload
  onSend?: (text: string) => void
  onConfirmPhase?: (phase: string) => void
  expandable?: boolean
  /** The spec is still arriving: render what has parsed so far, no fallback, interactions off. */
  streaming?: boolean
  /** Mail text is in the conversation: remote images stay off (FRD 13.6.4). */
  tainted?: boolean
}

const parser = createParser(library.toJSONSchema(), library.root)

function countElements(node: unknown): number {
  if (Array.isArray(node)) return node.reduce((n, x) => n + countElements(x), 0)
  if (!node || typeof node !== 'object') return 0
  const el = node as { type?: string; props?: Record<string, unknown> }
  if (el.type === 'element') {
    return 1 + Object.values(el.props ?? {}).reduce<number>((n, v) => n + countElements(v), 0)
  }
  // plain objects such as Tabs' {label, children} can hold components too
  return Object.values(el).reduce<number>((n, v) => n + countElements(v), 0)
}

/** True when the spec renders at least one real component (Stack alone doesn't count). */
export function renderable(lang: string): boolean {
  try {
    const r = parser.parse(lang)
    if (r.meta.errors.length || r.meta.unresolved.length) {
      console.warn('[openui] card problems', { errors: r.meta.errors, unresolved: r.meta.unresolved })
    }
    return !!r.root && countElements(r.root) > 1
  } catch (e) {
    console.warn('[openui] card failed to parse', e)
    return false
  }
}

/** Shown instead of a card the parser can't use: the reply text around it still reads fine. */
export function CardFallback({ lang }: { lang: string }) {
  return (
    <details className="rounded-xl border border-white/[0.06] bg-white/[0.02] px-3 py-2 text-xs text-overlay1">
      <summary className="cursor-pointer select-none">This card couldn't be displayed</summary>
      <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words font-mono text-[10.5px] text-overlay2">{lang}</pre>
    </details>
  )
}

class CardBoundary extends Component<{ lang: string; children: ReactNode }, { failed: boolean; lang: string }> {
  state = { failed: false, lang: this.props.lang }
  // A new (or further-streamed) spec gets a fresh chance to render.
  static getDerivedStateFromProps(p: { lang: string }, s: { failed: boolean; lang: string }) {
    return p.lang !== s.lang ? { failed: false, lang: p.lang } : null
  }
  static getDerivedStateFromError() { return { failed: true } }
  componentDidCatch(e: unknown) { console.warn('[openui] card crashed while rendering', e) }
  render() { return this.state.failed ? <CardFallback lang={this.props.lang} /> : this.props.children }
}

/** Renders an OpenUI spec (backend-built or model-written) and routes its actions into Mayday's existing paths. */
export function OpenUIBlock({ ui, onSend, onConfirmPhase, expandable = true, streaming = false, tainted = false }: Props) {
  const ok = useMemo(() => streaming || renderable(ui.lang), [ui.lang, streaming])
  const env = useMemo(() => ({ send: (t: string) => onSend?.(t), streaming, tainted }), [onSend, streaming, tainted])
  if (!ok) return <CardFallback lang={ui.lang} />

  const onAction = (event: { type: string; params: Record<string, unknown>; humanFriendlyMessage: string }) => {
    const p = event.params ?? {}
    if (event.type === 'open_url') {
      const url = safeUrl(String(p.url ?? ''))
      if (url) window.open(url, '_blank', 'noopener')
    } else if (event.type === 'continue_conversation') {
      onSend?.(event.humanFriendlyMessage)
    } else if (event.type === 'approve_phase') {
      onConfirmPhase?.(String(p.phase ?? 'any'))
    } else if (event.type === 'reject_phase') {
      onSend?.(`Stop: do not continue phase ${String(p.phase ?? '')}.`)
    }
  }
  // Popping out only helps for larger content; small cards (a download link) stay inline.
  const canExpand = expandable && !streaming && /\b(Chart|Table|Card|Items)\(/.test(ui.lang)
  return (
    <CardBoundary lang={ui.lang}>
      <CardEnvContext.Provider value={env}>
      <div className="relative">
        {canExpand && (
          <button type="button" title="Open in side panel" aria-label="Open in side panel"
                  onClick={() => window.dispatchEvent(new CustomEvent('open-card', { detail: { ui, title: ui.title } }))}
                  className="absolute right-2 top-2 z-10 rounded-lg p-1.5 text-overlay1 hover:bg-white/[0.06] hover:text-text">
            <Maximize2 className="h-3.5 w-3.5" />
          </button>
        )}
        <Renderer response={ui.lang} library={library} onAction={onAction as never} isStreaming={streaming} />
      </div>
      </CardEnvContext.Provider>
    </CardBoundary>
  )
}
