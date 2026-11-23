/** Media and content components: images, hero, callouts, steps, timelines, key-values, code, quotes. */
import { useState } from 'react'
import { defineComponent } from '@openuidev/react-lang'
import { z } from 'zod/v4'
import { AlertTriangle, Check, CheckCircle2, Copy, Info, Lightbulb, Quote as QuoteIcon, XCircle } from 'lucide-react'
import { cn } from '../../lib/utils'
import { MarkdownRenderer } from '../../components/chat/MarkdownRenderer'
import { SafeImage, SURFACE } from '../shared'

export const Image = defineComponent({
  name: 'Image',
  description: 'One picture from a tool result (never invent image URLs), with alt text and optional caption.',
  props: z.object({ url: z.string(), alt: z.string().optional(), caption: z.string().optional() }),
  component: ({ props }) => (
    <figure className="space-y-1.5">
      <SafeImage src={props.url} alt={props.alt} className="max-h-80 w-full rounded-2xl" />
      {props.caption && <figcaption className="text-[11px] text-overlay1">{props.caption}</figcaption>}
    </figure>
  ),
})

export const Gallery = defineComponent({
  name: 'Gallery',
  description: 'A grid of 2-6 pictures (URLs from tool results).',
  props: z.object({ urls: z.array(z.string()), caption: z.string().optional() }),
  component: ({ props }) => (
    <figure className="space-y-1.5">
      <div className={cn('grid gap-1.5', props.urls.length > 2 ? 'grid-cols-3' : 'grid-cols-2')}>
        {props.urls.slice(0, 6).map((u, i) => <SafeImage key={i} src={u} className="aspect-[4/3] w-full rounded-xl" />)}
      </div>
      {props.caption && <figcaption className="text-[11px] text-overlay1">{props.caption}</figcaption>}
    </figure>
  ),
})

export const Hero = defineComponent({
  name: 'Hero',
  description: 'Big header for the answer: title, subtitle and an optional background image (URL from a tool result).',
  props: z.object({ title: z.string(), subtitle: z.string().optional(), image: z.string().optional() }),
  component: ({ props }) => (
    <header className={cn(SURFACE, 'relative overflow-hidden')}>
      {props.image && <SafeImage src={props.image} className="absolute inset-0 h-full w-full opacity-40" />}
      <div className={cn('relative p-5', props.image && 'bg-gradient-to-t from-black/90 via-black/50 to-transparent pt-20')}>
        <h2 className="text-lg font-semibold tracking-tight text-text">{props.title}</h2>
        {props.subtitle && <p className="mt-1 text-sm text-subtext0">{props.subtitle}</p>}
      </div>
      {!props.image && <div className="pointer-events-none absolute -right-10 -top-10 h-32 w-32 rounded-full bg-green/10 blur-2xl" />}
    </header>
  ),
})

const CALLOUT = {
  info: { icon: Info, cls: 'border-blue-500/25 bg-blue-500/[0.06] text-blue-300' },
  tip: { icon: Lightbulb, cls: 'border-green/25 bg-green/[0.06] text-green' },
  success: { icon: CheckCircle2, cls: 'border-green/25 bg-green/[0.06] text-green' },
  warning: { icon: AlertTriangle, cls: 'border-yellow/25 bg-yellow/[0.06] text-yellow' },
  error: { icon: XCircle, cls: 'border-red/25 bg-red/[0.06] text-red' },
}

export const Callout = defineComponent({
  name: 'Callout',
  description: 'Highlighted note. kind: info | tip | success | warning | error. Text is markdown.',
  props: z.object({ kind: z.enum(['info', 'tip', 'success', 'warning', 'error']), text: z.string(), title: z.string().optional() }),
  component: ({ props }) => {
    const c = CALLOUT[props.kind] ?? CALLOUT.info
    const Icon = c.icon
    return (
      <div className={cn('flex gap-2.5 rounded-2xl border px-3.5 py-3', c.cls)}>
        <Icon className="mt-0.5 h-4 w-4 shrink-0" />
        <div className="min-w-0 text-sm">
          {props.title && <p className="font-medium">{props.title}</p>}
          <div className="text-subtext1 [&_p]:my-0.5"><MarkdownRenderer content={props.text} /></div>
        </div>
      </div>
    )
  },
})

export const Steps = defineComponent({
  name: 'Steps',
  description: 'Numbered how-to steps: each has a title and optional markdown detail.',
  props: z.object({ steps: z.array(z.object({ title: z.string(), detail: z.string().optional() })) }),
  component: ({ props }) => (
    <ol className="space-y-0">
      {props.steps.map((s, i) => (
        <li key={i} className="relative flex gap-3 pb-4 last:pb-0">
          {i < props.steps.length - 1 && <span className="absolute left-[11px] top-7 bottom-0 w-px bg-white/[0.08]" />}
          <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-green/15 text-[11px] font-semibold text-green">{i + 1}</span>
          <div className="min-w-0 pt-0.5">
            <p className="text-sm font-medium text-text">{s.title}</p>
            {s.detail && <div className="mt-0.5 text-xs text-subtext0 [&_p]:my-0.5"><MarkdownRenderer content={s.detail} /></div>}
          </div>
        </li>
      ))}
    </ol>
  ),
})

export const Timeline = defineComponent({
  name: 'Timeline',
  description: 'Dated events in order (history, schedule, itinerary): when, title, optional detail.',
  props: z.object({ events: z.array(z.object({ when: z.string(), title: z.string(), detail: z.string().optional() })) }),
  component: ({ props }) => (
    <ol className="space-y-3 border-l border-white/[0.08] pl-4">
      {props.events.map((e, i) => (
        <li key={i} className="relative">
          <span className="absolute -left-[21px] top-1.5 h-2.5 w-2.5 rounded-full border-2 border-crust bg-green" />
          <p className="text-[11px] font-medium uppercase tracking-wide text-green/80">{e.when}</p>
          <p className="text-sm text-text">{e.title}</p>
          {e.detail && <p className="text-xs text-subtext0">{e.detail}</p>}
        </li>
      ))}
    </ol>
  ),
})

export const KeyValue = defineComponent({
  name: 'KeyValue',
  description: 'Label/value facts (specs, details, summary of a thing): rows of [label, value].',
  props: z.object({ rows: z.array(z.array(z.string())), title: z.string().optional() }),
  component: ({ props }) => (
    <div className={cn(SURFACE, 'px-3.5 py-2')}>
      {props.title && <p className="pb-1 text-xs font-medium text-subtext1">{props.title}</p>}
      <dl className="divide-y divide-white/[0.05]">
        {props.rows.map((r, i) => (
          <div key={i} className="flex gap-4 py-1.5 text-xs">
            <dt className="w-1/3 shrink-0 text-overlay1">{r[0]}</dt>
            <dd className="min-w-0 text-subtext1">{r.slice(1).join(' ')}</dd>
          </div>
        ))}
      </dl>
    </div>
  ),
})

export const Code = defineComponent({
  name: 'Code',
  description: 'A code snippet with a copy button: language and code.',
  props: z.object({ language: z.string(), code: z.string() }),
  component: ({ props }) => {
    const [copied, setCopied] = useState(false)
    return (
      <div className="relative">
        <button type="button" aria-label="Copy code"
                onClick={async () => { try { await navigator.clipboard.writeText(props.code); setCopied(true); setTimeout(() => setCopied(false), 1500) } catch { /* blocked */ } }}
                className="absolute right-2 top-2 z-10 rounded-md p-1 text-overlay1 hover:bg-white/[0.06] hover:text-text">
          {copied ? <Check className="h-3.5 w-3.5 text-green" /> : <Copy className="h-3.5 w-3.5" />}
        </button>
        <MarkdownRenderer content={'```' + props.language + '\n' + props.code + '\n```'} />
      </div>
    )
  },
})

export const Quote = defineComponent({
  name: 'Quote',
  description: 'A quotation with optional author/source.',
  props: z.object({ text: z.string(), author: z.string().optional() }),
  component: ({ props }) => (
    <blockquote className="relative rounded-2xl bg-white/[0.02] px-4 py-3 pl-10">
      <QuoteIcon className="absolute left-3 top-3 h-4 w-4 text-green/60" />
      <p className="text-sm italic text-subtext1">{props.text}</p>
      {props.author && <footer className="mt-1 text-[11px] text-overlay1">— {props.author}</footer>}
    </blockquote>
  ),
})
