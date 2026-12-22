import { useCallback, useEffect, useState } from 'react'
import { RefreshCw } from 'lucide-react'

interface ToolStat { tool: string; calls: number; ok: number; rate: number | null; last_error: string | null }
interface Summary { block: string; stats: ToolStat[]; snapshot_ts: string | null }
interface SelfEvent { id: number; ts: string; kind: string; summary: string; source: string }
interface Item { text: string; evidence: string[] }
interface Episode { id: string; day: string; summary: string; data: { highlights?: Item[]; struggles?: Item[]; learned?: Item[] } }

const EMPTY = "I'm still building my history — check back after I've done some work."
const DOT: Record<string, string> = {
  milestone: '#22c55e', code_change: '#3b82f6', capability_added: '#eab308',
  capability_removed: '#eab308', model_change: '#a855f7',
}

function Card({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="rounded-xl border border-surface1 bg-base p-4">
      <h4 className="mb-2 text-xs font-semibold uppercase tracking-wide text-overlay1">{title}</h4>
      {children}
    </section>
  )
}

// Every line here comes from a stored record; the source is shown so it can be checked.
export function SelfView() {
  const [summary, setSummary] = useState<Summary | null>(null)
  const [timeline, setTimeline] = useState<SelfEvent[]>([])
  const [episodes, setEpisodes] = useState<Episode[]>([])
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const get = async (u: string) => {
        const r = await fetch(u)
        if (!r.ok) throw new Error(`HTTP ${r.status}`)
        return r.json()
      }
      const [s, t, e] = await Promise.all([
        get('/api/brain/self/summary'), get('/api/brain/self/timeline'), get('/api/brain/self/episodes?limit=14'),
      ])
      setSummary(s); setTimeline(t); setEpisodes(e); setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  return (
    <div className="h-full overflow-y-auto px-4 sm:px-6 py-4">
      <div className="mx-auto max-w-3xl space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="text-sm font-semibold text-text">Mayday's self-model</h3>
            <p className="text-xs text-overlay1">What Mayday did, can do, how it changed and how reliable it is — from records only.</p>
          </div>
          <button onClick={() => void load()} aria-label="Refresh"
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs text-overlay0 hover:text-text bg-surface0 hover:bg-surface1 rounded-full">
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
          </button>
        </div>
        {error && <p className="text-xs text-red">{error}</p>}

        <Card title="Who I am">
          <pre className="whitespace-pre-wrap font-mono text-xs text-subtext1">{summary?.block || EMPTY}</pre>
        </Card>

        <Card title="Timeline">
          {timeline.length === 0 ? <p className="text-xs text-overlay1">{EMPTY}</p> : (
            <ol className="space-y-1.5 max-h-80 overflow-y-auto">
              {[...timeline].reverse().slice(0, 200).map(ev => (
                <li key={ev.id} className="flex items-start gap-2 text-xs">
                  <span className="mt-1 h-2 w-2 shrink-0 rounded-full" style={{ background: DOT[ev.kind] ?? '#737373' }} />
                  <span className="w-20 shrink-0 text-overlay1">{new Date(ev.ts).toLocaleDateString()}</span>
                  <span className="text-text" title={ev.source}>{ev.summary}</span>
                </li>
              ))}
            </ol>
          )}
        </Card>

        <Card title="Tool reliability (30 days)">
          {!summary?.stats.length ? <p className="text-xs text-overlay1">{EMPTY}</p> : (
            <table className="w-full text-xs">
              <thead><tr className="text-left text-overlay1">
                <th className="py-1 font-normal">Tool</th><th className="font-normal">Calls</th>
                <th className="font-normal">Rate</th><th className="font-normal">Last error</th>
              </tr></thead>
              <tbody>
                {summary.stats.map(s => {
                  const weak = s.rate !== null && s.rate <= 0.7
                  return (
                    <tr key={s.tool} className={weak ? 'text-[#ef4444]' : 'text-text'}>
                      <td className="py-0.5 font-mono">{s.tool}</td><td>{s.calls}</td>
                      <td className={s.rate === null ? 'text-overlay1' : ''}>
                        {s.rate === null ? 'not enough data' : `${Math.round(s.rate * 100)}%`}
                      </td>
                      <td className="text-overlay1">{s.last_error ?? ''}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}
        </Card>

        <Card title="Recent days">
          {episodes.length === 0 ? <p className="text-xs text-overlay1">{EMPTY}</p> : (
            <div className="space-y-3">
              {episodes.map(ep => (
                <div key={ep.id} className="text-xs">
                  <div className="font-semibold text-text">{ep.day}</div>
                  {(['highlights', 'struggles', 'learned'] as const).map(k => (ep.data[k] ?? []).map((it, i) => (
                    <div key={`${k}${i}`} className={k === 'struggles' ? 'text-yellow' : 'text-subtext1'}
                      title={`Evidence: ${it.evidence.join(', ')}`}>
                      {k === 'highlights' ? '+ ' : k === 'struggles' ? '! ' : '~ '}{it.text}
                    </div>
                  )))}
                </div>
              ))}
            </div>
          )}
        </Card>
      </div>
    </div>
  )
}
