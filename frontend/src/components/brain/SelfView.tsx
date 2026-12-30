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

interface Autonomy { group: string; calls: number; ok: number; rate: number | null; level: string; grantable: boolean; granted: boolean }
interface QA { n: number; correct: number; accuracy: number; ts: string }
interface Proposal { text: string; chat_prompt: string; dedupe: string }
interface Rule { id: string; text: string; status: string; rate_before?: number | null; rate_after?: number }
interface FixRun { branch: string; target: string; status: string; reason?: string; started_at: string }
interface Rel { ts: string; who: string; text: string }
interface Review { sections: Record<string, Item[]> }

const post = (u: string, body: unknown) =>
  fetch(u, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
const LEVEL: Record<string, string> = { earned: 'text-green', confirm: 'text-yellow', revoked: 'text-red', normal: 'text-subtext1' }
const SECTION: Record<string, string> = { did: 'What I did', wrong: 'What I got wrong', learned: 'What I learned', propose: 'What I propose' }

// Levels 5-7: proposals, fix branches, self-set rules, autonomy, the relationship, the yearly review, backup.
function GrowthCards() {
  const [auto, setAuto] = useState<Autonomy[]>([])
  const [props, setProps] = useState<Proposal[]>([])
  const [rules, setRules] = useState<Rule[]>([])
  const [runs, setRuns] = useState<FixRun[]>([])
  const [rel, setRel] = useState<Rel[]>([])
  const [review, setReview] = useState<Review | null>(null)
  const [qa, setQa] = useState<Record<string, QA>>({})
  const [pass, setPass] = useState('')
  const [msg, setMsg] = useState('')
  const year = new Date().getFullYear() - 1

  const load = useCallback(async () => {
    const get = (u: string) => fetch(u).then(r => (r.ok ? r.json() : null)).catch(() => null)
    const [a, p, r, f, l, y] = await Promise.all([get('/api/brain/self/autonomy'), get('/api/brain/self/proposals'),
      get('/api/brain/self/prompt-rules'), get('/api/brain/self/fix-runs'), get('/api/brain/self/relationship'),
      get(`/api/brain/self/state-of-us/${year}`)])
    setQa((await get('/api/brain/self/qa-scores')) ?? {})
    setAuto(a ?? []); setProps(p ?? []); setRules(r ?? []); setRuns(f ?? []); setRel(l ?? []); setReview(y)
  }, [year])
  useEffect(() => { void load() }, [load])

  const act = async (p: Promise<Response>, ok: string) => {
    const r = await p
    const j = await r.json().catch(() => ({}))
    setMsg(r.ok ? (j.message ?? ok) : (j.detail ?? `HTTP ${r.status}`)); void load()
  }
  const exportSelf = async () => {
    const r = await post('/api/brain/self/export', { passphrase: pass })
    const j = await r.json()
    if (!r.ok) { setMsg(j.detail ?? 'Export failed'); return }
    const a = document.createElement('a')
    a.href = URL.createObjectURL(new Blob([j.bundle], { type: 'text/plain' }))
    a.download = `mayday-self-${new Date().toISOString().slice(0, 10)}.bundle`; a.click()
    setMsg('Exported. Keep the passphrase: without it the file cannot be opened.')
  }
  const importSelf = async (file: File, replace: boolean) =>
    act(post('/api/brain/self/import', { passphrase: pass, data: (await file.text()).trim(), replace }), 'Imported.')
  const btn = 'px-2 py-0.5 rounded-full bg-surface0 hover:bg-surface1 text-overlay2 hover:text-text'

  return (
    <>
      {msg && <p className="text-xs text-subtext1" role="status">{msg}</p>}
      <Card title="Autonomy I earned">
        {auto.length === 0 ? <p className="text-xs text-overlay1">{EMPTY}</p> : (
          <table className="w-full text-xs"><tbody>
            {auto.map(a => (
              <tr key={a.group}>
                <td className="py-0.5 font-mono text-text">{a.group}</td>
                <td className="text-overlay1">{a.ok}/{a.calls} ok</td>
                <td className={LEVEL[a.level]}>{a.level}</td>
                <td className="text-right space-x-1">
                  {a.granted && <span className="text-green">acts on its own</span>}
                  {a.grantable && !a.granted && <button className={btn} onClick={() => void act(post('/api/brain/self/autonomy/grant',
                    { group: a.group }), 'Granted.')}>Let me act on my own</button>}
                  <button className={btn} onClick={() => void act(post('/api/brain/self/autonomy',
                    { group: a.group, revoke: a.level !== 'revoked' }), 'Saved.')}>
                    {a.level === 'revoked' ? 'Give back' : 'Revoke'}
                  </button>
                </td>
              </tr>
            ))}
          </tbody></table>
        )}
        <p className="mt-2 text-[11px] text-overlay1">Revoked: every tool in that group waits for your tap on an approval card. Only you can give it back, here.</p>
      </Card>

      <Card title="How well I know myself, per model">
        {Object.keys(qa).length === 0 ? <p className="text-xs text-overlay1">Measured weekly from my records.</p> : (
          <table className="w-full text-xs"><tbody>
            {Object.entries(qa).map(([m, q]) => (
              <tr key={m}><td className="py-0.5 font-mono text-text">{m}</td>
                <td className="text-subtext1">{Math.round(q.accuracy * 100)}% ({q.correct}/{q.n})</td>
                <td className="text-overlay1">{new Date(q.ts).toLocaleDateString()}</td></tr>
            ))}
          </tbody></table>
        )}
      </Card>

      <Card title="What I propose to fix">
        {props.length === 0 && runs.length === 0 ? <p className="text-xs text-overlay1">Nothing is failing often enough to propose a fix.</p> : (
          <div className="space-y-2 text-xs">
            {props.map(p => (
              <div key={p.dedupe} className="flex items-start justify-between gap-2">
                <span className="text-text">{p.text}</span>
                <button className={btn} onClick={() => void act(post('/api/brain/self/fix',
                  { target: p.dedupe.startsWith('weak:') ? p.dedupe.slice(5) : p.chat_prompt.split(': ').slice(1).join(': ') }), 'Started.')}>
                  Build fix branch
                </button>
              </div>
            ))}
            {runs.map(r => (
              <div key={r.branch} className="text-overlay1" title={r.reason}>
                <span className="font-mono">{r.branch}</span>: <span className={r.status === 'ready_for_review' ? 'text-green' : ''}>{r.status}</span>
                {r.reason ? ` (${r.reason})` : ''}
              </div>
            ))}
          </div>
        )}
        <p className="mt-2 text-[11px] text-overlay1">Fixes are built on a branch in a separate folder and must pass the full test suite. Before merging, run brain_eval on the branch. You review and merge; I never do.</p>
      </Card>

      <Card title="Rules I set for myself">
        {rules.length === 0 ? <p className="text-xs text-overlay1">No rules proposed yet.</p> : (
          <div className="space-y-1.5 text-xs">
            {rules.map(r => (
              <div key={r.id} className="flex items-start justify-between gap-2">
                <span className="text-text">{r.text} <span className="text-overlay1">({r.status}{r.rate_after !== undefined
                  ? `, ${Math.round((r.rate_before ?? 0) * 100)}% → ${Math.round(r.rate_after * 100)}%` : ''})</span></span>
                {r.status === 'pending' && <span className="flex gap-1 shrink-0">
                  <button className={btn} onClick={() => void act(post(`/api/brain/self/prompt-rules/${r.id}`, { approve: true }), 'Adopted.')}>Adopt</button>
                  <button className={btn} onClick={() => void act(post(`/api/brain/self/prompt-rules/${r.id}`, { approve: false }), 'Rejected.')}>Reject</button>
                </span>}
                {r.status === 'active' && <button className={btn} onClick={() => void act(post(`/api/brain/self/prompt-rules/${r.id}`, { approve: false }), 'Retired.')}>Retire</button>}
              </div>
            ))}
          </div>
        )}
      </Card>

      <Card title="Us over time">
        {rel.length === 0 ? <p className="text-xs text-overlay1">{EMPTY}</p> : (
          <ol className="space-y-1 max-h-60 overflow-y-auto text-xs">
            {[...rel].reverse().slice(0, 150).map((r, i) => (
              <li key={i} className="flex gap-2">
                <span className="w-20 shrink-0 text-overlay1">{new Date(r.ts).toLocaleDateString()}</span>
                <span className={r.who === 'user' ? 'text-[#3b82f6]' : 'text-green'}>{r.who === 'user' ? 'You' : 'Me'}</span>
                <span className="text-text">{r.text}</span>
              </li>
            ))}
          </ol>
        )}
      </Card>

      <Card title={`State of us, ${year}`}>
        {!review ? <p className="text-xs text-overlay1">Written each January from my records.</p> : (
          <div className="space-y-2 text-xs">
            {Object.entries(review.sections).filter(([, v]) => v.length).map(([k, v]) => (
              <div key={k}><div className="font-semibold text-text">{SECTION[k] ?? k}</div>
                {v.map((it, i) => <div key={i} className="text-subtext1" title={`Evidence: ${it.evidence.join(', ')}`}>- {it.text}</div>)}
              </div>
            ))}
          </div>
        )}
      </Card>

      <Card title="Backup my self">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <input type="password" value={pass} onChange={e => setPass(e.target.value)} placeholder="Passphrase (8+ chars)"
            aria-label="Backup passphrase" className="rounded-md bg-surface0 px-2 py-1 text-text placeholder:text-overlay0" />
          <button className={btn} onClick={() => void exportSelf()}>Export</button>
          <label className={`${btn} cursor-pointer`}>Import
            <input type="file" className="sr-only" onChange={e => { const f = e.target.files?.[0]; if (f) void importSelf(f, false) }} />
          </label>
          <label className={`${btn} cursor-pointer`} title="Replaces this Mayday's own self records with the file">Import, replace
            <input type="file" className="sr-only" onChange={e => { const f = e.target.files?.[0]; if (f && confirm('Replace this Mayday\'s self records with the file?')) void importSelf(f, true) }} />
          </label>
        </div>
      </Card>
    </>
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

        <GrowthCards />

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
