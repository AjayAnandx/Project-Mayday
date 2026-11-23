/**
 * Mayday's OpenUI component library.
 *
 * Two writers target it:
 *  - the backend builder (backend/core/openui_builder.py) for tool cards — args are POSITIONAL in
 *    the order of each Zod object, so only ever APPEND optional props;
 *  - the model, whose prompt is generated from this file (`npm run openui:prompt` →
 *    backend/core/openui_prompt.md). Component `description`s ARE the model's documentation.
 * Contract test: `python -m pytest backend/test_openui_builder.py`. OpenUI needs Zod 4 (`zod/v4`).
 */
import { useState } from 'react'
import { createLibrary, defineComponent } from '@openuidev/react-lang'
import { z } from 'zod/v4'
import { ChevronDown } from 'lucide-react'
import { cn } from '../lib/utils'
import { SURFACE, guarded } from './shared'
import {
  Actions, Badges, Button, Chart, Download, Item, Items, Metric, MetricRow, Progress, SourceList, Table, Text,
} from './components/base'
import { Callout, Code, Gallery, Hero, Image, KeyValue, Quote, Steps, Timeline } from './components/content'
import { Checklist, Compare, Form, QuickReplies, Rating } from './components/interactive'
import { EmailPreview, EventCard, Person, Place, TaskCard, Track, Weather } from './components/domain'

export { safeUrl } from './shared'

const LEAVES = [
  Text, MetricRow, Chart, Table, SourceList, Download, Actions, Items, Item, Badges, Progress,
  Image, Gallery, Hero, Callout, Steps, Timeline, KeyValue, Code, Quote,
  QuickReplies, Form, Checklist, Rating, Compare,
  Weather, Place, EventCard, TaskCard, Person, EmailPreview, Track,
] as const

const Leaf = z.union(LEAVES.map(c => c.ref) as unknown as [z.ZodType, z.ZodType, ...z.ZodType[]])

export const Card = defineComponent({
  name: 'Card',
  description: 'A titled section grouping related components.',
  props: z.object({ title: z.string(), children: z.array(Leaf), subtitle: z.string().optional() }),
  component: ({ props, renderNode }) => (
    <section className={cn(SURFACE, 'rounded-[20px] p-4 space-y-3')}>
      <header>
        <h3 className="text-sm font-medium text-text">{props.title}</h3>
        {props.subtitle && <p className="text-[11px] text-overlay1">{props.subtitle}</p>}
      </header>
      {renderNode(props.children)}
    </section>
  ),
})

const LeafOrCard = z.union([Card.ref, Leaf])

export const Grid = defineComponent({
  name: 'Grid',
  description: 'Side-by-side columns (2 or 3) of components or Cards, e.g. two Cards next to each other.',
  props: z.object({ columns: z.number(), children: z.array(LeafOrCard) }),
  component: ({ props, renderNode }) => (
    <div className={cn('grid gap-3', props.columns >= 3 ? 'md:grid-cols-3' : 'sm:grid-cols-2')}>{renderNode(props.children)}</div>
  ),
})

const Block = z.union([Card.ref, Grid.ref, Leaf])
const Section = z.object({ label: z.string(), children: z.array(Block) })

export const Tabs = defineComponent({
  name: 'Tabs',
  description: 'Tabbed views of the same topic (e.g. Overview / Details / Prices): each tab has a label and children.',
  props: z.object({ tabs: z.array(Section) }),
  component: ({ props, renderNode }) => {
    const [active, setActive] = useState(0)
    const tab = props.tabs[Math.min(active, props.tabs.length - 1)]
    return (
      <div className="space-y-3">
        <div role="tablist" className="flex gap-1 overflow-x-auto rounded-full bg-white/[0.03] p-1 w-fit max-w-full">
          {props.tabs.map((t, i) => (
            <button key={i} role="tab" type="button" aria-selected={i === active} onClick={() => setActive(i)}
                    className={cn('whitespace-nowrap rounded-full px-3 py-1 text-xs transition-colors',
                      i === active ? 'bg-white/[0.1] text-text' : 'text-subtext0 hover:text-text')}>
              {t.label}
            </button>
          ))}
        </div>
        {tab && <div className="space-y-3">{renderNode(tab.children)}</div>}
      </div>
    )
  },
})

export const Accordion = defineComponent({
  name: 'Accordion',
  description: 'Collapsible sections (FAQ, details the user may not need): each has a label and children.',
  props: z.object({ sections: z.array(Section) }),
  component: ({ props, renderNode }) => {
    const [open, setOpen] = useState<number | null>(0)
    return (
      <div className={cn(SURFACE, 'divide-y divide-white/[0.05]')}>
        {props.sections.map((s, i) => (
          <div key={i}>
            <button type="button" aria-expanded={open === i} onClick={() => setOpen(o => o === i ? null : i)}
                    className="flex w-full items-center justify-between px-3.5 py-2.5 text-left text-sm text-text hover:bg-white/[0.02]">
              {s.label}
              <ChevronDown className={cn('h-4 w-4 text-overlay1 transition-transform', open === i && 'rotate-180')} />
            </button>
            {open === i && <div className="space-y-3 px-3.5 pb-3.5">{renderNode(s.children)}</div>}
          </div>
        ))}
      </div>
    )
  },
})

export const Stack = defineComponent({
  name: 'Stack',
  description: 'Root container: components stacked vertically.',
  props: z.object({ children: z.array(z.union([Tabs.ref, Accordion.ref, Block])) }),
  component: ({ props, renderNode }) => <div className="space-y-3">{renderNode(props.children)}</div>,
})

export const library = createLibrary({
  root: 'Stack',
  // Every component renders inside its own error boundary (see `guarded`): a half-streamed or
  // malformed component shows nothing / a note instead of breaking the whole reply.
  components: [
    Stack, Card, Grid, Tabs, Accordion, Metric, Button,
    ...LEAVES,
  ].map(c => guarded(c)),
})

// Re-exported for callers that referenced the old single-file library.
export { Text, Metric, MetricRow, Chart, Table, SourceList, Download, Button, Actions, Item, Items }
