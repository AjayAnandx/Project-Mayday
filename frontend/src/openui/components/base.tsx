/**
 * Core components. Argument order is part of the contract with backend/core/openui_builder.py
 * (positional args): only ever APPEND new optional props.
 */
import { defineComponent, useTriggerAction, action } from '@openuidev/react-lang'
import { z } from 'zod/v4'
import { Download as DownloadIcon, ExternalLink, TrendingDown, TrendingUp } from 'lucide-react'
import { cn } from '../../lib/utils'
import { MarkdownRenderer } from '../../components/chat/MarkdownRenderer'
import { ChartView, Sparkline as SparklineView } from '../ChartView'
import { Chip, SafeImage, SURFACE, safeUrl } from '../shared'

const TIER = z.enum(['primary', 'secondary', 'tertiary', 'unknown'])

export const Text = defineComponent({
  name: 'Text',
  description: 'Markdown prose (paragraphs, **bold**, lists, links). Use for explanations and any plain answer.',
  props: z.object({ content: z.string() }),
  component: ({ props }) => <div className="text-sm text-text"><MarkdownRenderer content={props.content} /></div>,
})

export const Metric = defineComponent({
  name: 'Metric',
  description: 'One key number with a label, optional hint and optional trend values for a sparkline.',
  props: z.object({ label: z.string(), value: z.string(), hint: z.string().optional(), trend: z.array(z.number()).optional() }),
  component: ({ props }) => {
    const t = props.trend ?? []
    const up = t.length > 1 ? t[t.length - 1] >= t[0] : undefined
    return (
      <div className={cn(SURFACE, 'px-4 py-3 min-w-[130px] flex-1 bg-white/[0.03]')}>
        <p className="text-[11px] text-subtext0 truncate">{props.label}</p>
        <p className="mt-1 flex items-center gap-1.5 text-2xl font-medium tracking-tight text-text tabular-nums">
          {props.value}
          {up !== undefined && (up ? <TrendingUp className="h-4 w-4 text-green" /> : <TrendingDown className="h-4 w-4 text-red" />)}
        </p>
        {props.hint && <p className="mt-0.5 text-[11px] text-overlay1">{props.hint}</p>}
        {t.length > 1 && <div className="mt-1"><SparklineView values={t} /></div>}
      </div>
    )
  },
})

export const MetricRow = defineComponent({
  name: 'MetricRow',
  description: 'A row of Metric tiles (2-4 key numbers).',
  props: z.object({ items: z.array(Metric.ref) }),
  component: ({ props, renderNode }) => <div className="flex flex-wrap gap-2">{renderNode(props.items)}</div>,
})

const Series = z.object({ name: z.string(), values: z.array(z.number()) })

export const Chart = defineComponent({
  name: 'Chart',
  description: 'A chart. kind: bar (compare categories), line (trend over time), area (trend/volume), stacked (parts of a total per category), pie/donut (share of a whole, one series), scatter (numeric labels = x). Each series has one value per label.',
  props: z.object({
    kind: z.enum(['bar', 'line', 'pie', 'area', 'stacked', 'donut', 'scatter']),
    title: z.string(),
    labels: z.array(z.string()),
    series: z.array(Series),
    unit: z.string().optional(),
  }),
  component: ({ props }) => <ChartView {...props} />,
})

export const Table = defineComponent({
  name: 'Table',
  description: 'A data table: column headers and rows of cell strings (markdown links allowed in cells).',
  props: z.object({ columns: z.array(z.string()), rows: z.array(z.array(z.string())), caption: z.string().optional() }),
  component: ({ props }) => (
    <div className={cn(SURFACE, 'overflow-x-auto')}>
      <table className="w-full text-xs">
        {props.caption && <caption className="px-3 pt-2 text-left text-[11px] text-overlay1">{props.caption}</caption>}
        <thead><tr className="border-b border-white/[0.06]">{props.columns.map((c, i) => <th key={i} className="px-3 py-2 text-left font-medium text-subtext0 whitespace-nowrap">{c}</th>)}</tr></thead>
        <tbody className="divide-y divide-white/[0.05]">
          {props.rows.map((r, i) => (
            <tr key={i} className="hover:bg-white/[0.02]">{r.map((cell, j) => (
              <td key={j} className="px-3 py-1.5 text-subtext1 align-top [&_p]:m-0">
                {/\[[^\]\n]{1,500}\]\([^)\n]{1,2000}\)|\*\*/.test(cell) ? <MarkdownRenderer content={cell} /> : cell}
              </td>
            ))}</tr>
          ))}
        </tbody>
      </table>
    </div>
  ),
})

const SourceItem = z.object({ n: z.number(), title: z.string(), url: z.string(), tier: TIER })

const TIER_STYLE: Record<string, string> = {
  primary: 'bg-green/15 text-green', secondary: 'bg-yellow/15 text-yellow',
  tertiary: 'bg-white/[0.06] text-subtext0', unknown: 'bg-white/[0.04] text-overlay1',
}

export const SourceList = defineComponent({
  name: 'SourceList',
  description: 'Numbered list of cited sources with their tier.',
  props: z.object({ items: z.array(SourceItem) }),
  component: ({ props }) => (
    <ol className="space-y-1">
      {props.items.map(s => (
        <li key={s.n} className="flex items-baseline gap-2 text-xs">
          <span className="w-6 shrink-0 text-right text-overlay1 tabular-nums">[{s.n}]</span>
          <a href={safeUrl(s.url)} target="_blank" rel="noreferrer" className="truncate text-subtext1 hover:text-green">{s.title || s.url}</a>
          <span className={cn('rounded-md px-1.5 py-0.5 text-[10px]', TIER_STYLE[s.tier])}>{s.tier}</span>
        </li>
      ))}
    </ol>
  ),
})

export const Download = defineComponent({
  name: 'Download',
  description: 'A downloadable file (report, spreadsheet, dataset) from a tool result.',
  props: z.object({ title: z.string(), url: z.string(), format: z.string() }),
  component: ({ props }) => (
    <a href={safeUrl(props.url)} target="_blank" rel="noreferrer"
       className={cn(SURFACE, 'flex items-center gap-3 px-4 py-3 hover:bg-white/[0.04]')}>
      <DownloadIcon className="h-4 w-4 text-green shrink-0" />
      <span className="flex-1 truncate text-sm text-text">{props.title}</span>
      <span className="rounded-md bg-white/[0.06] px-1.5 py-0.5 text-[10px] uppercase text-subtext0">{props.format}</span>
    </a>
  ),
})

export const Button = defineComponent({
  name: 'Button',
  description: 'A button that runs an action (@OpenUrl for links, @ToAssistant for follow-ups).',
  props: z.object({ label: z.string(), action: action(), variant: z.enum(['primary', 'secondary', 'danger']).optional() }),
  component: ({ props }) => {
    const trigger = useTriggerAction()
    const isUrl = (props.action as { type?: string })?.type === 'open_url'
    return (
      <button type="button" onClick={() => trigger(props.label, undefined, props.action as never)}
              className={cn('flex items-center gap-1.5 rounded-full px-4 py-1.5 text-xs font-medium transition-colors',
                props.variant === 'danger' ? 'bg-red/15 text-red hover:bg-red/25'
                  : props.variant === 'secondary' ? 'bg-white/[0.06] text-subtext1 hover:bg-white/[0.1]'
                  : 'bg-green text-crust hover:opacity-90')}>
        {props.label}{isUrl && <ExternalLink className="h-3 w-3" />}
      </button>
    )
  },
})

export const Actions = defineComponent({
  name: 'Actions',
  description: 'A row of Buttons.',
  props: z.object({ buttons: z.array(Button.ref) }),
  component: ({ props, renderNode }) => <div className="flex flex-wrap gap-2">{renderNode(props.buttons)}</div>,
})

export const Item = defineComponent({
  name: 'Item',
  description: 'One option in a list (a stay, product, place, flight, job): title, subtitle, fact chips, price, link, image (photo URL from a tool result).',
  props: z.object({
    title: z.string(),
    subtitle: z.string().optional(),
    facts: z.array(z.string()).optional(),
    price: z.string().optional(),
    url: z.string().optional(),
    image: z.string().optional(),
  }),
  component: ({ props }) => {
    const href = safeUrl(props.url)
    const facts = (props.facts ?? []).filter(Boolean)
    const unknownPrice = props.price && /not (listed|available)|unknown|n\/a/i.test(props.price)
    return (
      <div className={cn(SURFACE, 'flex flex-col overflow-hidden transition-colors hover:border-white/[0.12]')}>
        {props.image && <SafeImage src={props.image} alt={props.title} className="h-36 w-full" />}
        <div className="flex flex-1 flex-col gap-2 p-3.5">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <p className="text-sm font-medium leading-snug text-text">{props.title}</p>
              {props.subtitle && <p className="mt-0.5 text-[11px] text-overlay1">{props.subtitle}</p>}
            </div>
            {props.price && (unknownPrice
              ? <p className="shrink-0 text-[11px] text-overlay1">{props.price}</p>
              : <p className="shrink-0 text-sm font-medium text-green tabular-nums">{props.price}</p>)}
          </div>
          {facts.length > 0 && <div className="flex flex-wrap gap-1.5">{facts.map((f, i) => <Chip key={i}>{f}</Chip>)}</div>}
          {href && (
            <a href={href} target="_blank" rel="noreferrer"
               className="mt-auto inline-flex w-fit items-center gap-1 rounded-full bg-green/15 px-3 py-1 text-[11px] font-medium text-green hover:bg-green/25">
              View <ExternalLink className="h-3 w-3" />
            </a>
          )}
        </div>
      </div>
    )
  },
})

export const Items = defineComponent({
  name: 'Items',
  description: 'A responsive grid of Item cards (use for 2-8 options).',
  props: z.object({ items: z.array(Item.ref) }),
  component: ({ props, renderNode }) => <div className="grid gap-2 sm:grid-cols-2">{renderNode(props.items)}</div>,
})

export const Badges = defineComponent({
  name: 'Badges',
  description: 'A row of small tags. tone: neutral | green | yellow | red | blue.',
  props: z.object({ labels: z.array(z.string()), tone: z.enum(['neutral', 'green', 'yellow', 'red', 'blue']).optional() }),
  component: ({ props }) => <div className="flex flex-wrap gap-1.5">{props.labels.map((l, i) => <Chip key={i} tone={props.tone}>{l}</Chip>)}</div>,
})

export const Progress = defineComponent({
  name: 'Progress',
  description: 'A progress / score bar: label, value and max (default 100).',
  props: z.object({ label: z.string(), value: z.number(), max: z.number().optional() }),
  component: ({ props }) => {
    const max = props.max && props.max > 0 ? props.max : 100
    const pct = Math.max(0, Math.min(100, (props.value / max) * 100))
    return (
      <div className="space-y-1">
        <div className="flex justify-between text-[11px]"><span className="text-subtext1">{props.label}</span><span className="tabular-nums text-overlay1">{props.value}/{max}</span></div>
        <div className="h-1.5 overflow-hidden rounded-full bg-white/[0.06]">
          <div className="h-full rounded-full bg-green transition-[width] duration-700" style={{ width: `${pct}%` }} />
        </div>
      </div>
    )
  },
})
