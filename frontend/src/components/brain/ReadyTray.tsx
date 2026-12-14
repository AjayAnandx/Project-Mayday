import { useState } from 'react'
import { useSurface, type SurfaceItem } from '../../hooks/useSurface'
import { WhyPanel } from './WhyPanel'

const FIELD_LABEL: Record<string, string> = { title: 'Title', due_at: 'Due', start_at: 'Starts', end_at: 'Ends', text: 'Reply' }

function Draft({ it, onApprove, onEdit, onDiscard }: {
  it: SurfaceItem
  onApprove: () => Promise<string | null>
  onEdit: (changes: Record<string, string>) => Promise<string | null>
  onDiscard: () => Promise<string | null>
}) {
  const [editing, setEditing] = useState(false)
  const [values, setValues] = useState<Record<string, string>>(it.editable)
  const [why, setWhy] = useState(false)
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)
  const canEdit = Object.keys(it.editable).length > 0
  const reply = it.reply
  const copyMode = reply?.mode === 'copy'
  const [copied, setCopied] = useState(false)
  const fields = Object.keys(it.editable).concat(reply && !('text' in it.editable) ? ['text'] : [])
  const copyText = async () => {
    await navigator.clipboard.writeText(values.text ?? reply?.text ?? '')
    setCopied(true)
  }
  const pick = (v: string) => { setValues(x => ({ ...x, text: reply!.variants[v] })); setEditing(true) }

  const run = async (fn: () => Promise<string | null>) => {
    setBusy(true)
    setProblem(await fn())
    setBusy(false)
  }
  const btn = 'rounded-lg px-2.5 py-1 text-[11px] transition-colors disabled:opacity-50'

  return (
    <li className="rounded-xl border border-surface1 bg-surface0/60 px-3 py-2.5">
      <p className="text-sm text-text">{it.text}</p>
      {reply && !editing && <p className="mt-1.5 whitespace-pre-wrap rounded-lg bg-surface0 px-2.5 py-1.5 text-xs text-subtext1">{reply.text}</p>}
      {reply && Object.keys(reply.variants).length > 1 && (
        <div className="mt-1.5 flex items-center gap-1.5 text-[11px] text-overlay1">
          Other reply:
          {Object.keys(reply.variants).map(v => (
            <button key={v} onClick={() => pick(v)} className="rounded-md bg-white/[0.06] px-1.5 py-0.5 capitalize hover:bg-white/[0.1]">{v}</button>
          ))}
        </div>
      )}
      {editing && (
        <div className="mt-2 grid gap-1.5 sm:grid-cols-2">
          {fields.map(k => (
            <label key={k} className={`text-[11px] text-overlay1 ${k === 'text' ? 'sm:col-span-2' : ''}`}>
              {FIELD_LABEL[k] ?? k}
              {k === 'text'
                ? <textarea rows={4} value={values[k] ?? ''} onChange={e => setValues(v => ({ ...v, [k]: e.target.value }))}
                    className="mt-0.5 w-full rounded-lg bg-surface0 border border-surface1 px-2 py-1 text-xs text-text" />
                : <input value={values[k] ?? ''} onChange={e => setValues(v => ({ ...v, [k]: e.target.value }))}
                    className="mt-0.5 w-full rounded-lg bg-surface0 border border-surface1 px-2 py-1 text-xs text-text" />}
            </label>
          ))}
        </div>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-1.5">
        {copyMode ? (
          <>
            <button onClick={() => void copyText()}
              className={`${btn} bg-green text-black font-semibold hover:bg-green/90`}>{copied ? 'Copied' : 'Copy reply'}</button>
            {reply?.link && <a href={reply.link} target="_blank" rel="noreferrer"
              className={`${btn} bg-white/[0.06] text-subtext1 hover:bg-white/[0.1]`}>Open in Gmail</a>}
            <button disabled={busy} onClick={() => void run(onDiscard)}
              className={`${btn} bg-white/[0.06] text-subtext1 hover:bg-white/[0.1]`}>Done</button>
          </>
        ) : editing ? (
          <>
            <button disabled={busy} onClick={() => void run(() => onEdit(values))}
              className={`${btn} bg-green text-black font-semibold hover:bg-green/90`}>Save and approve</button>
            <button disabled={busy} onClick={() => setEditing(false)}
              className={`${btn} bg-white/[0.06] text-subtext1 hover:bg-white/[0.1]`}>Cancel</button>
          </>
        ) : (
          <>
            <button disabled={busy} onClick={() => void run(onApprove)}
              className={`${btn} bg-green text-black font-semibold hover:bg-green/90`}>Approve</button>
            {canEdit && <button disabled={busy} onClick={() => setEditing(true)}
              className={`${btn} bg-white/[0.06] text-subtext1 hover:bg-white/[0.1]`}>Edit</button>}
            <button disabled={busy} onClick={() => void run(onDiscard)}
              className={`${btn} bg-white/[0.06] text-subtext1 hover:bg-white/[0.1]`}>Discard</button>
          </>
        )}
        <button className={`${btn} text-overlay1 hover:text-text`} onClick={() => setWhy(v => !v)} aria-expanded={why}>Why?</button>
      </div>
      {why && <WhyPanel id={it.id} fallback={it.why ?? undefined} />}
      {problem && <p className="mt-1 text-[11px] text-red">{problem}</p>}
    </li>
  )
}

/** L2 "ready for you": drafts Mayday prepared, each with Approve / Edit / Discard. Renders nothing when empty. */
export function ReadyTray({ className = '' }: { className?: string }) {
  const { items, act, edit } = useSurface('tray')
  if (items.length === 0) return null
  return (
    <section className={className} aria-label="Ready for you">
      <h3 className="mb-2 text-xs font-semibold text-subtext1">Ready for you ({items.length})</h3>
      <ul className="space-y-2">
        {items.map(it => (
          <Draft key={it.id} it={it} onApprove={() => act(it, 'accepted')}
            onEdit={changes => edit(it, changes)} onDiscard={() => act(it, 'dismissed')} />
        ))}
      </ul>
    </section>
  )
}
