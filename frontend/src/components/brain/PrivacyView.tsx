import { useCallback, useEffect, useState } from 'react'
import { ShieldCheck, RefreshCw } from 'lucide-react'

type Compartment = 'work' | 'personal' | 'family' | 'finance' | 'health'
interface QueueItem { kind: string; id: string; text: string }
interface State {
  enabled: boolean; compartments: Compartment[]; paused: Compartment[]
  counts: Record<string, number>; unlabelled: number; queue: QueueItem[]
}

// Plain-language version of the rules (docs/a6-compartments-design.md, section 4)
const WHERE: Record<Compartment, string> = {
  work: 'Can appear anywhere, including the e-mail digest and the cloud model.',
  personal: 'Can appear anywhere, including the e-mail digest and the cloud model.',
  family: 'Can appear anywhere, but is never used for work suggestions.',
  finance: 'Only inside Mayday. The e-mail shows a count, and nothing goes to the cloud model.',
  health: 'Only inside Mayday. The e-mail shows a count, and nothing goes to the cloud model.',
}

async function call(path: string, method: string, body?: unknown): Promise<State> {
  const r = await fetch(`/api/brain/compartments${path}`, {
    method, headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  if (!r.ok) throw new Error(`HTTP ${r.status}`)
  return r.json()
}

export function PrivacyView() {
  const [state, setState] = useState<State | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const run = useCallback(async (path: string, method: string, body?: unknown) => {
    setBusy(true)
    try { setState(await call(path, method, body)); setError(null) }
    catch (e) { setError(e instanceof Error ? e.message : 'Something went wrong') }
    finally { setBusy(false) }
  }, [])

  useEffect(() => { void run('', 'GET') }, [run])

  const togglePause = (c: Compartment) => {
    if (!state) return
    const next = state.paused.includes(c) ? state.paused.filter(x => x !== c) : [...state.paused, c]
    void run('/paused', 'PUT', { paused: next })
  }

  return (
    <div className="h-full overflow-y-auto px-4 sm:px-6 py-4">
      <div className="mx-auto max-w-3xl space-y-4">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-4 w-4 text-green" />
            <h3 className="text-sm font-semibold text-text">Privacy compartments</h3>
          </div>
          <button onClick={() => void run('', 'GET')} aria-label="Refresh"
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs text-overlay0 hover:text-text bg-surface0 hover:bg-surface1 rounded-full transition-colors">
            <RefreshCw className={`h-3.5 w-3.5 ${busy ? 'animate-spin' : ''}`} />
            <span className="hidden sm:inline">Refresh</span>
          </button>
        </div>

        {error && <p className="text-xs text-red">Couldn't reach Mayday ({error}).</p>}

        {state && (
          <>
            <p className={`rounded-xl px-4 py-3 text-xs ${state.enabled ? 'bg-green/10 text-green' : 'bg-yellow/10 text-yellow'}`}>
              {state.enabled
                ? 'Compartments are on: health and finance stay inside Mayday and off the cloud model.'
                : 'Compartments are off, so nothing below is enforced yet. Turn them on with brain.compartments.enabled in config.yaml after reviewing the labels.'}
            </p>

            <ul className="space-y-2">
              {state.compartments.map(c => {
                const paused = state.paused.includes(c)
                return (
                  <li key={c} className="rounded-xl border border-surface1 bg-surface0/50 px-4 py-3">
                    <div className="flex items-center justify-between gap-3">
                      <span className="text-sm text-text capitalize">{c}
                        <span className="ml-2 text-xs text-overlay1 tabular-nums">{state.counts[c] ?? 0} items</span>
                      </span>
                      <label className="flex items-center gap-2 text-xs text-subtext1">
                        <input type="checkbox" checked={paused} disabled={busy} onChange={() => togglePause(c)} />
                        Stop collecting
                      </label>
                    </div>
                    <p className="mt-1 text-xs text-overlay0">{WHERE[c]}</p>
                  </li>
                )
              })}
            </ul>

            <section>
              <h4 className="text-xs font-semibold text-text">Needs a label ({state.queue.length})</h4>
              <p className="text-xs text-overlay1 mb-2">
                Mayday couldn't tell where these belong, so they count as personal for now. Pick one to settle it.
                {state.unlabelled > state.queue.length && ` ${state.unlabelled} items are unlabelled in total.`}
              </p>
              {state.queue.length === 0
                ? <p className="text-xs text-overlay1">Nothing to decide.</p>
                : (
                  <ul className="space-y-2">
                    {state.queue.map(item => (
                      <li key={`${item.kind}-${item.id}`} className="flex items-center justify-between gap-3 rounded-xl border border-surface1 bg-surface0/40 px-3 py-2">
                        <span className="min-w-0 text-sm text-text truncate">
                          <span className="mr-2 text-[10px] uppercase text-overlay0">{item.kind}</span>{item.text}
                        </span>
                        <select aria-label="Choose a compartment" defaultValue="" disabled={busy}
                          onChange={e => e.target.value && void run('/label', 'POST', { kind: item.kind, id: item.id, compartment: e.target.value })}
                          className="rounded-lg bg-surface0 border border-surface1 px-2 py-1 text-xs text-text">
                          <option value="" disabled>Choose…</option>
                          {state.compartments.map(c => <option key={c} value={c}>{c}</option>)}
                        </select>
                      </li>
                    ))}
                  </ul>
                )}
            </section>
          </>
        )}
        {!state && !error && <p className="text-xs text-overlay1">Loading…</p>}
      </div>
    </div>
  )
}
