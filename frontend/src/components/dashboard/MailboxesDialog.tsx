import { useCallback, useEffect, useState } from 'react'
import { Inbox, PlugZap, Trash2 } from 'lucide-react'
import { api } from '../../services/api'
import type { BackfillState, Mailbox, MailCategory, StyleProfile } from '../../types/gmail'
import { Modal } from '../ui/Modal'
import { Button } from '../ui/Button'

// What each category may do, in plain words (FRD section 5)
const CAN: Record<MailCategory, string> = {
  mayday: 'reads, drafts, sends after your approval',
  business: 'reads, drafts, labels — never sends',
  personal: 'reads only — never sends',
  other: 'reads only — never sends',
}

function statusText(m: Mailbox): string {
  if (m.status === 'needs_reconnect') return 'Sign-in expired'
  if (!m.authenticated) return 'Not connected'
  return 'Connected'
}

/** Phase 3/4 per-mailbox settings: import old mail, auto labels, and the learned writing style (shown, editable). */
function MailboxExtras({ m, onChange }: { m: Mailbox; onChange: () => void }) {
  const [bf, setBf] = useState<BackfillState>({ status: 'idle' })
  const [st, setSt] = useState<StyleProfile | null>(null)
  const [notes, setNotes] = useState('')
  useEffect(() => {
    api.mailboxes.backfillStatus(m.id).then(setBf).catch(() => {})
    api.mailboxes.style(m.id).then(s => { setSt(s); setNotes(s.notes) }).catch(() => {})
  }, [m.id])
  useEffect(() => {
    if (bf.status !== 'running' && bf.status !== 'started') return
    const t = setTimeout(() => api.mailboxes.backfillStatus(m.id).then(setBf).catch(() => {}), 2000)
    return () => clearTimeout(t)
  }, [bf, m.id])
  const writable = m.scope === 'gmail.modify'
  return (
    <div className="mt-2 space-y-1.5 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" disabled={bf.status === 'running' || bf.status === 'started'}
          onClick={() => api.mailboxes.backfill(m.id).then(setBf).catch(() => {})}
          className="rounded-lg bg-white/[0.06] px-2 py-1 text-subtext1 hover:bg-white/[0.1] disabled:opacity-50">
          {bf.status === 'running' ? `Importing ${bf.done ?? 0}/${bf.total ?? '?'}` : bf.status === 'done' ? 'Imported old mail' : 'Import old mail (30d in, 90d sent)'}
        </button>
        {writable && (
          <label className="flex items-center gap-1 text-overlay1">
            <input type="checkbox" checked={!!m.auto_labels}
              onChange={e => api.mailboxes.update(m.id, { auto_labels: e.target.checked }).then(onChange).catch(() => {})} />
            Auto labels (Mayday/…)
          </label>
        )}
      </div>
      {st && (
        <div className="text-overlay1">
          <span>Style: {st.summary}</span>
          <div className="mt-1 flex gap-1.5">
            <input value={notes} onChange={e => setNotes(e.target.value)} maxLength={600} aria-label={`Style notes for ${m.label}`}
              placeholder="Your notes, e.g. no exclamation marks"
              className="flex-1 rounded-lg bg-surface0 border border-surface1 px-2 py-1 text-text" />
            <button type="button" onClick={() => api.mailboxes.setStyleNotes(m.id, notes).then(setSt).catch(() => {})}
              className="rounded-lg bg-white/[0.06] px-2 py-1 text-subtext1 hover:bg-white/[0.1]">Save</button>
          </div>
        </div>
      )}
    </div>
  )
}

export function MailboxesDialog() {
  const [open, setOpen] = useState(false)
  const [rows, setRows] = useState<Mailbox[]>([])
  const [error, setError] = useState('')
  const [form, setForm] = useState({ category: 'business' as MailCategory, label: '', email: '', oauth_client: '' })

  const load = useCallback(() => {
    api.mailboxes.list().then(r => setRows(r.accounts)).catch(e => setError(String(e.message || e)))
  }, [])
  useEffect(() => { if (open) load() }, [open, load])

  const add = async () => {
    setError('')
    try {
      const row = await api.mailboxes.add({ ...form, oauth_client: form.oauth_client.trim() || 'external' })
      setForm(f => ({ ...f, label: '', email: '', oauth_client: '' }))
      load()
      api.mailboxes.connect(row.id)
    } catch (e) { setError(String((e as Error).message || e)) }
  }

  const remove = async (m: Mailbox) => {
    if (!window.confirm(`Remove "${m.label}"? Mayday forgets its sign-in and stops watching it. Your mail in Gmail is not touched.`)) return
    try { await api.mailboxes.remove(m.id); load() } catch (e) { setError(String((e as Error).message || e)) }
  }

  const needs = rows.filter(m => m.status === 'needs_reconnect').length

  return (
    <>
      <button
        onClick={() => setOpen(true)}
        className="flex items-center gap-1.5 px-3 py-1.5 text-xs text-text bg-surface0/50 hover:bg-surface1 border border-surface2 rounded-full transition-colors"
        title="Connect and manage mailboxes"
      >
        <Inbox className="h-3.5 w-3.5 text-green" />
        <span>Mailboxes</span>
        {needs > 0 && <span className="text-red">• {needs} to reconnect</span>}
      </button>

      <Modal open={open} onClose={() => setOpen(false)} title="Mailboxes">
        <ul className="space-y-2 mb-5">
          {rows.map(m => (
            <li key={m.id} className="flex items-start gap-3 p-3 rounded-xl bg-base border border-surface1">
              <span className="mt-1.5 h-2.5 w-2.5 rounded-full shrink-0" style={{ background: m.color }} aria-hidden />
              <div className="min-w-0 flex-1">
                <div className="text-sm text-text font-medium truncate">{m.label}
                  <span className="ml-2 text-xs text-overlay1 font-normal">{m.category}</span></div>
                <div className="text-xs text-subtext0 truncate">{m.email || 'no address yet'}</div>
                <div className="text-xs text-overlay1">{CAN[m.category]}</div>
                <div className={`text-xs ${m.status === 'needs_reconnect' ? 'text-red' : m.authenticated ? 'text-green' : 'text-yellow'}`}>
                  {statusText(m)}</div>
                {m.authenticated && m.status !== 'needs_reconnect' && <MailboxExtras m={m} onChange={load} />}
              </div>
              <div className="flex flex-col gap-1.5 items-end">
                {(!m.authenticated || m.status === 'needs_reconnect') && (
                  <Button size="sm" variant="secondary" onClick={() => api.mailboxes.connect(m.id)}>
                    <PlugZap className="h-3.5 w-3.5 mr-1" />{m.authenticated ? 'Reconnect' : 'Connect'}
                  </Button>
                )}
                {m.category !== 'mayday' && (
                  <button onClick={() => remove(m)} className="p-1 text-overlay1 hover:text-red" aria-label={`Remove ${m.label}`}>
                    <Trash2 className="h-4 w-4" />
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>

        <div className="space-y-2 border-t border-surface1 pt-4">
          <div className="text-sm text-text font-medium">Add a mailbox</div>
          <label className="block text-xs text-subtext0">Kind
            <select value={form.category} onChange={e => setForm({ ...form, category: e.target.value as MailCategory })}
              className="mt-1 w-full bg-base border border-surface2 rounded-lg px-2 py-1.5 text-sm text-text">
              <option value="business">Business (work address)</option>
              <option value="personal">Personal</option>
              <option value="other">Other</option>
            </select>
          </label>
          <div className="text-xs text-overlay1">{CAN[form.category]}</div>
          <label className="block text-xs text-subtext0">Name shown in Mayday
            <input value={form.label} onChange={e => setForm({ ...form, label: e.target.value })} placeholder="e.g. Acme"
              className="mt-1 w-full bg-base border border-surface2 rounded-lg px-2 py-1.5 text-sm text-text" />
          </label>
          <label className="block text-xs text-subtext0">Address (optional, picks the right Google account)
            <input value={form.email} onChange={e => setForm({ ...form, email: e.target.value })} placeholder="you@company.com"
              className="mt-1 w-full bg-base border border-surface2 rounded-lg px-2 py-1.5 text-sm text-text" />
          </label>
          <label className="block text-xs text-subtext0">Google sign-in app (optional)
            <input value={form.oauth_client} onChange={e => setForm({ ...form, oauth_client: e.target.value })}
              placeholder="blank = default; e.g. internal-acme.com"
              className="mt-1 w-full bg-base border border-surface2 rounded-lg px-2 py-1.5 text-sm text-text" />
          </label>
          {error && <div className="text-xs text-red break-words" role="alert">{error}</div>}
          <Button onClick={add} disabled={!form.label.trim()} className="w-full">Add and connect</Button>
        </div>
      </Modal>
    </>
  )
}
