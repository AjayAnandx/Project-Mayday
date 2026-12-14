import { useCallback, useEffect, useState } from 'react'
import { RefreshCw } from 'lucide-react'

interface Metric {
  key: string; label: string; value: number | null; unit: string; target: string
  ok: boolean | null; detail: string; n: number | null
}
interface Health {
  days: number; as_of: string; metrics: Metric[]; error?: string
  summary: { on_target: number; off_target: number; not_enough_data: number }
}

interface PolicyCheck {
  ran_at: string | null; ok: boolean | null; failures: string[]
  summary: Record<string, number>; deltas: Record<string, 'better' | 'worse'>
}

const DAYS = [7, 14, 30] as const
const CHECK_LABELS: [string, string][] = [
  ['decision_accuracy', 'Right decision'], ['speak_precision', 'Spoke only when right'],
  ['speak_recall', 'Spoke when it should'], ['mode_accuracy', 'Right kind of nudge'],
  ['unsupported_autonomy', 'Acted without permission'],
]

function show(m: Metric): string {
  if (m.value === null || m.value === undefined) return 'n/a'
  return m.unit === 'rate' ? `${Math.round(m.value * 100)}%` : String(Math.round(m.value * 100) / 100)
}

// ok: true = on target, false = off target, null = too little data to judge (never shown as a failure)
const BADGE = {
  true: { label: 'on target', cls: 'bg-green/15 text-green' },
  false: { label: 'off target', cls: 'bg-red/15 text-red' },
  null: { label: 'not enough data', cls: 'bg-surface1 text-overlay1' },
} as const

export function HealthView() {
  const [days, setDays] = useState<number>(14)
  const [data, setData] = useState<Health | null>(null)
  const [check, setCheck] = useState<PolicyCheck | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await fetch(`/api/brain/proactive/health?days=${days}`)
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      setData(await r.json())
      setError(null)
      const c = await fetch('/api/brain/proactive/eval').catch(() => null)  // optional: the page works without it
      setCheck(c && c.ok ? await c.json() : null)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load')
    } finally {
      setLoading(false)
    }
  }, [days])

  useEffect(() => { void load() }, [load])

  return (
    <div className="h-full overflow-y-auto px-4 sm:px-6 py-4">
      <div className="mx-auto max-w-3xl space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-text">How Mayday is doing</h3>
            <p className="text-xs text-overlay1">
              Is Mayday useful or annoying? A rate is only judged once it has at least 5 cases.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <div className="flex rounded-full bg-surface0 p-0.5" role="tablist" aria-label="Period">
              {DAYS.map(d => (
                <button key={d} role="tab" aria-selected={days === d} onClick={() => setDays(d)}
                  className={`px-2.5 py-1 text-xs rounded-full transition-colors ${days === d ? 'bg-surface1 text-text' : 'text-overlay1 hover:text-text'}`}>
                  {d} days
                </button>
              ))}
            </div>
            <button onClick={() => void load()} aria-label="Refresh"
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs text-overlay0 hover:text-text bg-surface0 hover:bg-surface1 rounded-full transition-colors">
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
              <span className="hidden sm:inline">Refresh</span>
            </button>
          </div>
        </div>

        {error && <p className="text-xs text-red">Couldn't load the health numbers ({error}).</p>}
        {data?.error && <p className="text-xs text-yellow">{data.error}</p>}

        {data && !data.error && (
          <>
            <p className="text-xs text-subtext1">
              <span className="text-green">{data.summary.on_target} on target</span>
              {' · '}<span className={data.summary.off_target ? 'text-red' : ''}>{data.summary.off_target} off target</span>
              {' · '}{data.summary.not_enough_data} not enough data yet
            </p>
            {check && <PolicyCheckCard check={check} />}
            <ul className="space-y-2">
              {data.metrics.map(m => {
                const b = BADGE[String(m.ok) as 'true' | 'false' | 'null']
                return (
                  <li key={m.key} className="rounded-xl border border-surface1 bg-surface0/50 px-4 py-3">
                    <div className="flex items-baseline justify-between gap-3">
                      <span className="text-sm text-text">{m.label}</span>
                      <span className="text-lg font-semibold text-text tabular-nums">{show(m)}</span>
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-overlay1">
                      <span className={`rounded-full px-2 py-0.5 ${b.cls}`}>{b.label}</span>
                      <span>target: {m.target || '—'}</span>
                      {m.n !== null && <span>{m.n} cases</span>}
                    </div>
                    {m.detail && <p className="mt-1 text-xs text-overlay0">{m.detail}</p>}
                  </li>
                )
              })}
            </ul>
          </>
        )}
        {loading && !data && <p className="text-xs text-overlay1">Loading…</p>}
      </div>
    </div>
  )
}

function PolicyCheckCard({ check }: { check: PolicyCheck }) {
  const cls = check.ok === null ? 'bg-surface1 text-overlay1' : check.ok ? 'bg-green/15 text-green' : 'bg-red/15 text-red'
  const label = check.ok === null ? 'not run yet' : check.ok ? 'all cases pass' : 'a case fails'
  const fmt = (k: string, v: number) => (k === 'unsupported_autonomy' ? String(v) : `${Math.round(v * 100)}%`)
  return (
    <div className="rounded-xl border border-surface1 bg-surface0/50 px-4 py-3">
      <div className="flex items-baseline justify-between gap-3">
        <span className="text-sm text-text">Nightly policy check</span>
        <span className={`rounded-full px-2 py-0.5 text-xs ${cls}`}>{label}</span>
      </div>
      <p className="mt-1 text-xs text-overlay0">
        {check.ran_at
          ? `Replays hand-labelled cases through today's rules. Last run ${new Date(check.ran_at).toLocaleString()}.`
          : 'Runs every night after the nightly reflection. Nothing has run yet.'}
      </p>
      {check.ran_at && (
        <ul className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-subtext1">
          {CHECK_LABELS.filter(([k]) => k in check.summary).map(([k, name]) => (
            <li key={k}>{name}: <span className="text-text tabular-nums">{fmt(k, check.summary[k])}</span>
              {check.deltas[k] && <span className={check.deltas[k] === 'worse' ? 'text-red' : 'text-green'}> ({check.deltas[k]})</span>}
            </li>
          ))}
        </ul>
      )}
      {check.failures.map(f => <p key={f} className="mt-1 text-xs text-red">{f}</p>)}
    </div>
  )
}
