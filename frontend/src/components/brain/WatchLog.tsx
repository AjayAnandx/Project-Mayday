import { useCallback, useEffect, useState } from 'react'
import { RefreshCw } from 'lucide-react'

interface WatchEvent {
  id: string; ts: string; source: string; kind: string; summary: string
  decision: 'ignored' | 'suggested' | 'held' | 'handled' | 'pending'; reason: string; compartment?: string | null
}
interface WatchData { events: WatchEvent[]; today: { line: string } }

const DECISION: Record<WatchEvent['decision'], { label: string; cls: string }> = {
  suggested: { label: 'suggested something', cls: 'text-green' },
  held: { label: 'held back', cls: 'text-yellow' },
  handled: { label: 'handled', cls: 'text-subtext1' },
  ignored: { label: 'ignored', cls: 'text-overlay0' },
  pending: { label: 'looking', cls: 'text-overlay1' },
}

function when(iso: string) {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

/** "What I watched": every mail Mayday looked at, what it decided, and why. Most decisions are "ignored". */
export function WatchLog() {
  const [data, setData] = useState<WatchData | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const r = await fetch('/api/brain/watch?limit=30')
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      setData(await r.json()); setError(null)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }, [])
  useEffect(() => { void load() }, [load])

  return (
    <section aria-labelledby="watch-h">
      <div className="flex items-center justify-between mb-2">
        <h3 id="watch-h" className="text-xs font-semibold text-subtext1">What Mayday watched</h3>
        <button onClick={() => void load()} className="text-overlay1 hover:text-text p-1" aria-label="Refresh watch log">
          <RefreshCw className="h-3.5 w-3.5" />
        </button>
      </div>
      {error && <p className="text-xs text-red">Couldn't load the watch log ({error}).</p>}
      {data && <p className="text-[11px] text-overlay1 mb-1.5">Today: {data.today.line}</p>}
      {data && data.events.length === 0
        ? <p className="text-xs text-overlay0">Nothing yet. New mail shows up here with what Mayday decided about it.</p>
        : (
          <ul className="space-y-1.5">
            {data?.events.map(e => {
              const d = DECISION[e.decision] ?? DECISION.pending
              return (
                <li key={e.id} className="rounded-xl border border-surface1 bg-surface0/40 px-3 py-2">
                  <p className="text-sm text-text">{e.summary}
                    {(e.compartment === 'health' || e.compartment === 'finance') &&
                      <span className="ml-2 rounded-full bg-surface1 px-2 py-0.5 text-[10px] text-overlay1">{e.compartment}</span>}
                  </p>
                  <p className={`mt-0.5 text-[11px] ${d.cls}`}>
                    {d.label}{e.reason ? ` — ${e.reason}` : ''}
                    <span className="ml-1 text-overlay0">· {e.source.replace('gmail:', 'mail · ')} · {when(e.ts)}</span>
                  </p>
                </li>
              )
            })}
          </ul>
        )}
    </section>
  )
}
