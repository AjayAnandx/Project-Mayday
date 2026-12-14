import { useCallback, useEffect, useState } from 'react'
import { BellOff, Inbox } from 'lucide-react'
import { api } from '../../services/api'
import { cn } from '../../lib/utils'
import type { Mailbox, MailThread } from '../../types/gmail'
import { DashCard, CardHeader } from './DashCard'

const CLASS_LABEL: Record<MailThread['cls'], string> = {
  needs_reply: 'Reply', waiting_on_them: 'Waiting', fyi: 'FYI', lead: 'Lead', money: 'Money', ignore: 'Ignore',
}

/** Business-email Phase 2: what you owe and what you are waiting on, filterable by mailbox (FR-U2). */
export function MailTriage({ className }: { className?: string }) {
  const [boxes, setBoxes] = useState<Mailbox[]>([])
  const [box, setBox] = useState<string>('')
  const [rows, setRows] = useState<MailThread[]>([])

  const load = useCallback(() => {
    api.mailboxes.threads({ mailbox: box || undefined })
      .then(r => setRows(r.threads.filter(t => t.owed && !(t.snoozed_until && t.snoozed_until > new Date().toISOString()))))
      .catch(() => setRows([]))
  }, [box])

  useEffect(() => { api.mailboxes.list().then(r => setBoxes(r.accounts)).catch(() => {}) }, [])
  useEffect(load, [load])

  const snooze = (t: MailThread, days: 1 | 3 | null) =>
    api.mailboxes.snooze(t.account, t.thread_id, days).then(load).catch(() => {})

  const you = rows.filter(t => t.owed === 'you').sort((a, b) => a.priority - b.priority)
  const them = rows.filter(t => t.owed === 'them')

  return (
    <DashCard className={className}>
      <CardHeader title="Mail · owed" icon={Inbox} />
      {boxes.length > 1 && (
        <div className="flex flex-wrap gap-1.5 mb-3" role="group" aria-label="Filter by mailbox">
          {[{ id: '', label: 'All', color: '' }, ...boxes].map(b => (
            <button key={b.id} type="button" onClick={() => setBox(b.id)} aria-pressed={box === b.id}
              className={cn('px-2.5 py-1 rounded-full text-[11px] border transition-colors',
                box === b.id ? 'bg-green/15 border-green/40 text-green' : 'border-white/[0.06] text-subtext0 hover:text-text')}>
              {b.color && <span className="inline-block h-1.5 w-1.5 rounded-full mr-1.5 align-middle" style={{ background: b.color }} />}
              {b.label}
            </button>
          ))}
        </div>
      )}
      {you.length === 0 && them.length === 0 ? (
        <p className="text-sm text-subtext0 py-6 text-center">No replies owed.</p>
      ) : (
        <ul className="space-y-1.5 text-sm">
          {[...you, ...them].slice(0, 8).map(t => (
            <li key={`${t.account}:${t.thread_id}`} className="flex items-center gap-2 rounded-xl px-2 py-1.5 hover:bg-white/[0.03]">
              <span className="h-2 w-2 rounded-full shrink-0" style={{ background: t.mailbox_color || '#737373' }}
                title={t.mailbox_label} aria-label={`Mailbox ${t.mailbox_label}`} />
              <span className="text-[10px] uppercase tracking-wide text-overlay2 w-12 shrink-0">
                {t.owed === 'you' ? `P${t.priority}` : 'Chase'}
              </span>
              <span className="truncate flex-1 text-text" title={t.reason}>
                {t.who || 'Someone'}{t.title ? ` — ${t.title}` : ' — private'}
              </span>
              <span className="text-[10px] text-overlay1">{CLASS_LABEL[t.cls]}</span>
              {t.check_flag ? <span className="text-[10px] text-yellow" title="Low confidence: check this">check</span> : null}
              <button type="button" onClick={() => snooze(t, 1)} title="Snooze 1 day" aria-label="Snooze 1 day"
                className="text-overlay1 hover:text-text"><BellOff className="h-3.5 w-3.5" /></button>
            </li>
          ))}
        </ul>
      )}
    </DashCard>
  )
}
