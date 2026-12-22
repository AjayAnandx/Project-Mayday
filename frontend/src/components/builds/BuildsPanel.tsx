import { useCallback, useEffect, useState } from 'react'
import { Hammer, Play, Pause, Square, SkipForward, Check, Loader2, CircleAlert, Circle, CircleDot } from 'lucide-react'
import { api } from '../../services/api'
import type { Build, BuildAction, BuildTask } from '../../types/build'
import { cn } from '../../lib/utils'

const STATE_LABEL: Record<Build['state'], string> = {
  awaiting_approval: 'Waiting for your approval',
  running: 'Building',
  paused: 'Paused',
  blocked: 'Needs you',
  done: 'Finished',
  stopped: 'Stopped',
}

function TaskIcon({ status }: { status: BuildTask['status'] }) {
  if (status === 'completed') return <Check className="h-4 w-4 text-green" aria-label="done" />
  if (status === 'in_progress') return <Loader2 className="h-4 w-4 text-green animate-spin" aria-label="working" />
  if (status === 'blocked') return <CircleAlert className="h-4 w-4 text-red" aria-label="blocked" />
  if (status === 'skipped') return <CircleDot className="h-4 w-4 text-overlay0" aria-label="skipped" />
  return <Circle className="h-4 w-4 text-overlay0" aria-label="pending" />
}

function BuildCard({ build, onAction, busy }: { build: Build; onAction: (a: BuildAction) => void; busy: boolean }) {
  const done = build.tasks.filter(t => t.status === 'completed').length
  const btn = 'flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-medium transition-colors disabled:opacity-40'
  return (
    <section className="rounded-2xl border border-white/[0.06] bg-surface0 p-5">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-base font-semibold text-text truncate">{build.name}</h2>
          <p className={cn('text-xs', build.state === 'blocked' ? 'text-red' : 'text-overlay1')}>
            {STATE_LABEL[build.state]}{build.running ? ' (working now)' : ''} · {done}/{build.tasks.length} tasks · ${build.cost.toFixed(2)}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {build.state === 'awaiting_approval' && (
            <button disabled={busy} onClick={() => onAction('approve')} className={cn(btn, 'bg-green text-crust hover:bg-green/90')}>
              <Play className="h-3.5 w-3.5" /> Approve and build
            </button>
          )}
          {(build.state === 'paused' || build.state === 'blocked' || build.state === 'stopped') && !build.running && (
            <button disabled={busy} onClick={() => onAction('resume')} className={cn(btn, 'bg-green text-crust hover:bg-green/90')}>
              <Play className="h-3.5 w-3.5" /> {build.state === 'blocked' ? 'Retry' : 'Resume'}
            </button>
          )}
          {build.state === 'blocked' && !build.running && (
            <button disabled={busy} onClick={() => onAction('skip')} className={cn(btn, 'bg-surface1 text-text hover:bg-surface2')}>
              <SkipForward className="h-3.5 w-3.5" /> Skip task
            </button>
          )}
          {build.running && (
            <button disabled={busy} onClick={() => onAction('pause')} className={cn(btn, 'bg-surface1 text-text hover:bg-surface2')}>
              <Pause className="h-3.5 w-3.5" /> Pause
            </button>
          )}
          {build.state !== 'done' && build.state !== 'stopped' && (
            <button disabled={busy} onClick={() => onAction('stop')} className={cn(btn, 'bg-surface1 text-red hover:bg-surface2')}>
              <Square className="h-3.5 w-3.5" /> Stop
            </button>
          )}
        </div>
      </header>

      <ol className="mt-4 space-y-2">
        {build.tasks.map(t => (
          <li key={t.n} className="flex gap-3 text-sm">
            <span className="mt-0.5 shrink-0"><TaskIcon status={t.status} /></span>
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-baseline gap-x-2">
                <span className={cn('text-text', t.status === 'skipped' && 'line-through text-overlay1')}>{t.n}. {t.title}</span>
                {t.attempts > 0 && (
                  <span className="text-xs text-overlay0">
                    {t.attempts} attempt{t.attempts > 1 ? 's' : ''}{t.score != null ? ` · score ${t.score.toFixed(0)}/10` : ''} · ${t.cost.toFixed(2)}
                  </span>
                )}
              </div>
              {t.status === 'blocked' && t.problems.length > 0 && (
                <p className="mt-1 text-xs text-red/90 whitespace-pre-wrap break-words">{t.problems.join('\n').slice(0, 600)}</p>
              )}
            </div>
          </li>
        ))}
      </ol>

      {build.report && <p className="mt-4 text-sm text-subtext1 border-t border-white/[0.06] pt-3">{build.report}</p>}
      {build.log.length > 0 && (
        <details className="mt-3">
          <summary className="text-xs text-overlay1 cursor-pointer select-none">Activity</summary>
          <ul className="mt-2 space-y-0.5 text-xs text-overlay1 font-mono">
            {build.log.slice(-15).reverse().map((l, i) => <li key={i} className="break-words">{l}</li>)}
          </ul>
        </details>
      )}
    </section>
  )
}

export function BuildsPanel() {
  const [builds, setBuilds] = useState<Build[] | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState<string | null>(null)

  const load = useCallback(() => {
    api.listBuilds().then(b => { setBuilds(b); setError('') }).catch(e => setError(String(e.message || e)))
  }, [])

  const active = builds?.some(b => b.running) ?? false
  useEffect(() => {
    load()
    const id = setInterval(load, active ? 4000 : 30000)
    return () => clearInterval(id)
  }, [load, active])

  const act = async (b: Build, a: BuildAction) => {
    setBusy(b.project_id)
    try { await api.buildAction(b.project_id, a) } catch (e) { setError(String((e as Error).message || e)) }
    setBusy(null)
    load()
  }

  return (
    <div className="h-full overflow-y-auto">
      <div className="max-w-3xl mx-auto px-4 py-6 space-y-4">
        <div className="flex items-center gap-2">
          <Hammer className="h-5 w-5 text-green" />
          <h1 className="text-lg font-semibold text-text">Builds</h1>
        </div>
        <p className="text-sm text-overlay1">
          Projects Mayday is building with Claude Code. Start one in chat: "build me a …".
        </p>
        {error && <p role="alert" className="text-sm text-red">{error}</p>}
        {builds === null && !error && <p className="text-sm text-overlay1">Loading…</p>}
        {builds?.length === 0 && <p className="text-sm text-overlay1">No builds yet.</p>}
        {builds?.map(b => <BuildCard key={b.project_id} build={b} busy={busy === b.project_id} onAction={a => act(b, a)} />)}
      </div>
    </div>
  )
}
