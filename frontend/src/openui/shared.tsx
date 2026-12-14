/** Helpers shared by the OpenUI components (no OpenUI imports, so it is cheap to load). */
import { Component, createContext, useContext, useState, type ComponentType, type ReactNode } from 'react'
import { ImageOff } from 'lucide-react'
import { cn } from '../lib/utils'

export const COLORS = ['#22c55e', '#3b82f6', '#eab308', '#a855f7', '#f97316', '#14b8a6', '#ec4899', '#737373']

/** http(s) and same-origin paths only: model-written cards must never run javascript: URLs. */
export function safeUrl(url: string | undefined | null): string | undefined {
  if (!url) return undefined
  return /^https?:\/\//i.test(url) || (url.startsWith('/') && !url.startsWith('//')) ? url : undefined
}

/** What a card can do in the chat: send a message as the user, and whether the reply is still streaming. */
export interface CardEnv {
  send: (text: string) => void
  streaming: boolean
  /** Mail text is in this conversation: only same-origin images load (an injected URL could leak data). */
  tainted?: boolean
}

export const CardEnvContext = createContext<CardEnv>({ send: () => {}, streaming: false })
export const useCardEnv = () => useContext(CardEnvContext)

/** An image that disappears (or shows a quiet placeholder) when the URL fails to load. */
export function SafeImage({ src, alt = '', className, placeholder = false }: {
  src?: string; alt?: string; className?: string; placeholder?: boolean
}) {
  const { tainted } = useCardEnv()
  const safe = safeUrl(src)
  const url = tainted && safe && !safe.startsWith('/') ? undefined : safe
  const [failed, setFailed] = useState(false)
  if (!url || failed) {
    return placeholder
      ? <div className={cn('flex items-center justify-center bg-white/[0.03] text-overlay0', className)}><ImageOff className="h-5 w-5" /></div>
      : null
  }
  return <img src={url} alt={alt} loading="lazy" referrerPolicy="no-referrer" onError={() => setFailed(true)}
              className={cn('object-cover bg-white/[0.03]', className)} />
}

/** Small pill used by several components. */
export function Chip({ children, tone = 'neutral' }: { children: ReactNode; tone?: 'neutral' | 'green' | 'yellow' | 'red' | 'blue' }) {
  const tones = {
    neutral: 'bg-white/[0.06] text-subtext1', green: 'bg-green/15 text-green', yellow: 'bg-yellow/15 text-yellow',
    red: 'bg-red/15 text-red', blue: 'bg-blue-500/15 text-blue-300',
  }
  return <span className={cn('inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[10.5px]', tones[tone])}>{children}</span>
}

/** Card surface used by most components. */
export const SURFACE = 'rounded-2xl border border-white/[0.06] bg-white/[0.02]'

/**
 * One component's error boundary. While a reply streams in, a component can receive
 * half-written props (a chart series without its values yet); it then renders nothing until the
 * next chunk instead of taking the whole card down. It resets whenever its props change.
 */
class PartBoundary extends Component<{ resetKey: string; streaming: boolean; name: string; children: ReactNode },
  { failed: boolean; key: string }> {
  state = { failed: false, key: this.props.resetKey }
  static getDerivedStateFromProps(p: { resetKey: string }, s: { failed: boolean; key: string }) {
    return p.resetKey !== s.key ? { failed: false, key: p.resetKey } : null
  }
  static getDerivedStateFromError() { return { failed: true } }
  componentDidCatch(e: unknown) { if (!this.props.streaming) console.warn(`[openui] ${this.props.name} failed to render`, e) }
  render() {
    if (!this.state.failed) return this.props.children
    return this.props.streaming ? null : <p className="text-[11px] text-overlay1">({this.props.name} couldn't be displayed)</p>
  }
}

function propsKey(p: unknown): string {
  try { return JSON.stringify(p) } catch { return String(Math.random()) }
}

/** Wraps a defined component's renderer in a PartBoundary (applied to the whole library). */
export function guarded<T extends { name: string; component: unknown }>(def: T): T {
  const Inner = def.component as ComponentType<{ props: unknown }>
  function Guarded(p: { props: unknown }) {
    const { streaming } = useCardEnv()
    return (
      <PartBoundary resetKey={propsKey(p.props)} streaming={streaming} name={def.name}>
        <Inner {...p} />
      </PartBoundary>
    )
  }
  Guarded.displayName = `Guarded(${def.name})`
  return { ...def, component: Guarded }
}
