/** Interactive components: they talk back to Mayday by sending a message as the user (CardEnv.send). */
import { useState } from 'react'
import { defineComponent } from '@openuidev/react-lang'
import { z } from 'zod/v4'
import { Check, Crown, ExternalLink, Minus, Plus, Send, Star } from 'lucide-react'
import { cn } from '../../lib/utils'
import { SafeImage, SURFACE, safeUrl, useCardEnv } from '../shared'

export const QuickReplies = defineComponent({
  name: 'QuickReplies',
  description: 'Suggested next messages shown as chips; clicking one sends it. Use 2-4 short follow-ups at the end of an answer.',
  props: z.object({ options: z.array(z.string()) }),
  component: ({ props }) => {
    const { send, streaming } = useCardEnv()
    return (
      <div className="flex flex-wrap gap-1.5">
        {props.options.slice(0, 5).map((o, i) => (
          <button key={i} type="button" disabled={streaming} onClick={() => send(o)}
                  className="rounded-full border border-green/25 bg-green/[0.06] px-3 py-1 text-xs text-green transition-colors hover:bg-green/15 disabled:opacity-40">
            {o}
          </button>
        ))}
      </div>
    )
  },
})

const Field = z.object({
  name: z.string(),
  label: z.string(),
  type: z.enum(['text', 'number', 'date', 'select']).optional(),
  options: z.array(z.string()).optional(),
  placeholder: z.string().optional(),
})

export const Form = defineComponent({
  name: 'Form',
  description: 'Ask the user for details you need (dates, budget, preferences). Fields: name, label, type (text|number|date|select), options for select. Submitting sends all answers to you in one message.',
  props: z.object({ title: z.string(), fields: z.array(Field), submitLabel: z.string().optional() }),
  component: ({ props }) => {
    const { send, streaming } = useCardEnv()
    const [values, setValues] = useState<Record<string, string>>({})
    const [sent, setSent] = useState(false)
    const submit = () => {
      const parts = props.fields.map(f => `${f.label}: ${values[f.name]?.trim() || '(not given)'}`)
      send(`${props.title}\n${parts.join('\n')}`)
      setSent(true)
    }
    const input = 'w-full rounded-xl border border-white/[0.08] bg-black/40 px-3 py-1.5 text-sm text-text outline-none focus:border-green/50 disabled:opacity-50'
    return (
      <form className={cn(SURFACE, 'space-y-3 p-4')} onSubmit={e => { e.preventDefault(); if (!sent) submit() }}>
        <p className="text-sm font-medium text-text">{props.title}</p>
        <div className="grid gap-3 sm:grid-cols-2">
          {props.fields.map(f => (
            <label key={f.name} className="space-y-1 text-[11px] text-subtext0">
              <span>{f.label}</span>
              {f.type === 'select' && f.options?.length ? (
                <select className={input} disabled={sent || streaming} value={values[f.name] ?? ''}
                        onChange={e => setValues(v => ({ ...v, [f.name]: e.target.value }))}>
                  <option value="">Choose…</option>
                  {f.options.map(o => <option key={o} value={o}>{o}</option>)}
                </select>
              ) : (
                <input className={input} type={f.type === 'number' ? 'number' : f.type === 'date' ? 'date' : 'text'}
                       placeholder={f.placeholder} disabled={sent || streaming} value={values[f.name] ?? ''}
                       onChange={e => setValues(v => ({ ...v, [f.name]: e.target.value }))} />
              )}
            </label>
          ))}
        </div>
        <button type="submit" disabled={sent || streaming}
                className="flex items-center gap-1.5 rounded-full bg-green px-4 py-1.5 text-xs font-medium text-crust hover:opacity-90 disabled:opacity-50">
          {sent ? <><Check className="h-3.5 w-3.5" /> Sent</> : <><Send className="h-3.5 w-3.5" /> {props.submitLabel || 'Send'}</>}
        </button>
      </form>
    )
  },
})

export const Checklist = defineComponent({
  name: 'Checklist',
  description: 'A to-do / packing / prep list the user can tick off: items with text and done flag.',
  props: z.object({ items: z.array(z.object({ text: z.string(), done: z.boolean().optional() })), title: z.string().optional() }),
  component: ({ props }) => {
    const [done, setDone] = useState<boolean[]>(() => props.items.map(i => !!i.done))
    const count = done.filter(Boolean).length
    return (
      <div className={cn(SURFACE, 'p-3.5')}>
        <div className="mb-2 flex items-center justify-between">
          <p className="text-xs font-medium text-subtext1">{props.title || 'Checklist'}</p>
          <span className="text-[11px] tabular-nums text-overlay1">{count}/{props.items.length}</span>
        </div>
        <ul className="space-y-1">
          {props.items.map((it, i) => (
            <li key={i}>
              <button type="button" onClick={() => setDone(d => d.map((x, j) => j === i ? !x : x))}
                      className="flex w-full items-center gap-2.5 rounded-lg px-1.5 py-1 text-left text-sm hover:bg-white/[0.03]">
                <span className={cn('flex h-4 w-4 shrink-0 items-center justify-center rounded border',
                  done[i] ? 'border-green bg-green text-crust' : 'border-white/20')}>
                  {done[i] && <Check className="h-3 w-3" />}
                </span>
                <span className={cn(done[i] ? 'text-overlay1 line-through' : 'text-subtext1')}>{it.text}</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
    )
  },
})

export const Rating = defineComponent({
  name: 'Rating',
  description: 'A star rating: value, max (default 5), optional label and review count.',
  props: z.object({ value: z.number(), max: z.number().optional(), label: z.string().optional(), count: z.string().optional() }),
  component: ({ props }) => {
    const max = Math.min(10, props.max && props.max > 0 ? props.max : 5)
    return (
      <div className="flex items-center gap-2 text-xs">
        {props.label && <span className="text-subtext0">{props.label}</span>}
        <span className="flex">
          {Array.from({ length: max }, (_, i) => {
            const fill = Math.max(0, Math.min(1, props.value - i))
            return (
              <span key={i} className="relative h-3.5 w-3.5">
                <Star className="absolute h-3.5 w-3.5 text-white/15" />
                <span className="absolute inset-0 overflow-hidden" style={{ width: `${fill * 100}%` }}>
                  <Star className="h-3.5 w-3.5 fill-yellow text-yellow" />
                </span>
              </span>
            )
          })}
        </span>
        <span className="tabular-nums text-text">{props.value}</span>
        {props.count && <span className="text-overlay1">({props.count})</span>}
      </div>
    )
  },
})

const CompareItem = z.object({
  name: z.string(),
  price: z.string().optional(),
  image: z.string().optional(),
  pros: z.array(z.string()).optional(),
  cons: z.array(z.string()).optional(),
  url: z.string().optional(),
})

export const Compare = defineComponent({
  name: 'Compare',
  description: 'Side-by-side comparison of 2-4 choices with pros/cons; best = index of the recommended one.',
  props: z.object({ items: z.array(CompareItem), best: z.number().optional() }),
  component: ({ props }) => (
    <div className={cn('grid gap-2', props.items.length >= 3 ? 'sm:grid-cols-3' : 'sm:grid-cols-2')}>
      {props.items.slice(0, 4).map((it, i) => {
        const best = props.best === i
        const href = safeUrl(it.url)
        return (
          <div key={i} className={cn(SURFACE, 'flex flex-col overflow-hidden', best && 'border-green/40 bg-green/[0.04]')}>
            {it.image && <SafeImage src={it.image} alt={it.name} className="h-28 w-full" />}
            <div className="flex flex-1 flex-col gap-2 p-3.5">
              {best && <span className="flex w-fit items-center gap-1 rounded-full bg-green px-2 py-0.5 text-[10px] font-semibold text-crust"><Crown className="h-3 w-3" /> Best pick</span>}
              <div className="flex items-start justify-between gap-2">
                <p className="text-sm font-medium text-text">{it.name}</p>
                {it.price && <p className="shrink-0 text-sm font-medium text-green tabular-nums">{it.price}</p>}
              </div>
              <ul className="space-y-1 text-xs">
                {(it.pros ?? []).map((p, j) => <li key={`p${j}`} className="flex gap-1.5 text-subtext1"><Plus className="mt-0.5 h-3 w-3 shrink-0 text-green" />{p}</li>)}
                {(it.cons ?? []).map((c, j) => <li key={`c${j}`} className="flex gap-1.5 text-subtext0"><Minus className="mt-0.5 h-3 w-3 shrink-0 text-red" />{c}</li>)}
              </ul>
              {href && <a href={href} target="_blank" rel="noreferrer" className="mt-auto inline-flex w-fit items-center gap-1 text-[11px] text-green hover:underline">Details <ExternalLink className="h-3 w-3" /></a>}
            </div>
          </div>
        )
      })}
    </div>
  ),
})
