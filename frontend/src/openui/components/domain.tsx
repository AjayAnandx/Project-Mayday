/** Domain cards for Mayday's own data: weather, places, planner items, people, email, music. */
import { defineComponent } from '@openuidev/react-lang'
import { z } from 'zod/v4'
import {
  Calendar, CheckCircle2, Circle, Clock, Cloud, CloudDrizzle, CloudLightning, CloudRain, CloudSnow, CloudSun,
  ExternalLink, Mail, MapPin, Moon, Phone, Play, Star, Sun, Wind,
} from 'lucide-react'
import { cn } from '../../lib/utils'
import { Chip, SafeImage, SURFACE, safeUrl, useCardEnv } from '../shared'

function weatherIcon(condition: string) {
  const c = condition.toLowerCase()
  if (/thunder|storm|lightning/.test(c)) return CloudLightning
  if (/snow|sleet|ice/.test(c)) return CloudSnow
  if (/drizzle|shower/.test(c)) return CloudDrizzle
  if (/rain/.test(c)) return CloudRain
  if (/wind|breez|gust/.test(c)) return Wind
  if (/partly|few clouds|sun.*cloud|cloud.*sun/.test(c)) return CloudSun
  if (/cloud|overcast|mist|fog|haze/.test(c)) return Cloud
  if (/night|clear sky.*night/.test(c)) return Moon
  return Sun
}

const Forecast = z.object({ day: z.string(), condition: z.string(), high: z.string(), low: z.string().optional() })

export const Weather = defineComponent({
  name: 'Weather',
  description: 'Weather card from a weather tool result: location, temperature, condition, high/low, detail chips (humidity, wind…), optional forecast days.',
  props: z.object({
    location: z.string(), temp: z.string(), condition: z.string(),
    high: z.string().optional(), low: z.string().optional(),
    details: z.array(z.string()).optional(), forecast: z.array(Forecast).optional(),
  }),
  component: ({ props }) => {
    const Icon = weatherIcon(props.condition)
    return (
      <div className={cn(SURFACE, 'overflow-hidden bg-gradient-to-br from-sky-500/[0.10] via-transparent to-transparent p-4')}>
        <div className="flex items-start justify-between gap-4">
          <div>
            <p className="flex items-center gap-1 text-xs text-subtext0"><MapPin className="h-3 w-3" />{props.location}</p>
            <p className="mt-1 text-4xl font-light tracking-tight text-text tabular-nums">{props.temp}</p>
            <p className="text-sm text-subtext1">{props.condition}</p>
            {(props.high || props.low) && <p className="mt-0.5 text-[11px] text-overlay1">{props.high && `H ${props.high}`}{props.high && props.low && ' · '}{props.low && `L ${props.low}`}</p>}
          </div>
          <Icon className="h-14 w-14 text-yellow/90" strokeWidth={1.3} />
        </div>
        {props.details?.length ? <div className="mt-3 flex flex-wrap gap-1.5">{props.details.map((d, i) => <Chip key={i}>{d}</Chip>)}</div> : null}
        {props.forecast?.length ? (
          <div className="mt-3 grid grid-cols-3 gap-1.5 sm:grid-cols-5">
            {props.forecast.slice(0, 7).map((f, i) => {
              const FIcon = weatherIcon(f.condition)
              return (
                <div key={i} className="rounded-xl bg-white/[0.03] px-2 py-2 text-center">
                  <p className="text-[11px] text-subtext0">{f.day}</p>
                  <FIcon className="mx-auto my-1 h-5 w-5 text-subtext1" strokeWidth={1.5} />
                  <p className="text-xs tabular-nums text-text">{f.high}{f.low && <span className="text-overlay1"> / {f.low}</span>}</p>
                </div>
              )
            })}
          </div>
        ) : null}
      </div>
    )
  },
})

export const Place = defineComponent({
  name: 'Place',
  description: 'A place (restaurant, shop, attraction, venue) from a maps/search result: name, address, rating, photo, link, fact chips (open now, price level, distance…).',
  props: z.object({
    name: z.string(), address: z.string().optional(), rating: z.number().optional(),
    image: z.string().optional(), url: z.string().optional(), facts: z.array(z.string()).optional(),
  }),
  component: ({ props }) => {
    const href = safeUrl(props.url) ?? `https://www.google.com/maps/search/${encodeURIComponent(`${props.name} ${props.address ?? ''}`)}`
    return (
      <div className={cn(SURFACE, 'flex overflow-hidden')}>
        {props.image && <SafeImage src={props.image} alt={props.name} className="w-28 shrink-0" />}
        <div className="flex min-w-0 flex-1 flex-col gap-1.5 p-3.5">
          <div className="flex items-start justify-between gap-2">
            <p className="text-sm font-medium text-text">{props.name}</p>
            {props.rating !== undefined && <span className="flex shrink-0 items-center gap-0.5 text-xs text-yellow"><Star className="h-3 w-3 fill-yellow" />{props.rating}</span>}
          </div>
          {props.address && <p className="flex items-start gap-1 text-[11px] text-overlay1"><MapPin className="mt-0.5 h-3 w-3 shrink-0" />{props.address}</p>}
          {props.facts?.length ? <div className="flex flex-wrap gap-1">{props.facts.map((f, i) => <Chip key={i}>{f}</Chip>)}</div> : null}
          <a href={href} target="_blank" rel="noreferrer" className="mt-auto inline-flex w-fit items-center gap-1 text-[11px] text-green hover:underline">Open in Maps <ExternalLink className="h-3 w-3" /></a>
        </div>
      </div>
    )
  },
})

export const EventCard = defineComponent({
  name: 'EventCard',
  description: 'A calendar event from the planner: title, when (date/time text), where, notes.',
  props: z.object({ title: z.string(), when: z.string(), where: z.string().optional(), notes: z.string().optional() }),
  component: ({ props }) => (
    <div className={cn(SURFACE, 'flex gap-3 p-3.5')}>
      <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-blue-500/15 text-blue-300"><Calendar className="h-4 w-4" /></span>
      <div className="min-w-0">
        <p className="text-sm font-medium text-text">{props.title}</p>
        <p className="flex items-center gap-1 text-[11px] text-subtext0"><Clock className="h-3 w-3" />{props.when}</p>
        {props.where && <p className="flex items-center gap-1 text-[11px] text-overlay1"><MapPin className="h-3 w-3" />{props.where}</p>}
        {props.notes && <p className="mt-1 text-xs text-subtext1">{props.notes}</p>}
      </div>
    </div>
  ),
})

const PRIORITY: Record<string, 'red' | 'yellow' | 'blue' | 'neutral'> = { p1: 'red', p2: 'yellow', p3: 'blue', p4: 'neutral' }

export const TaskCard = defineComponent({
  name: 'TaskCard',
  description: 'A planner task: title, due text, priority (p1-p4), done. Has a "Mark done" button that asks you to complete it.',
  props: z.object({ title: z.string(), due: z.string().optional(), priority: z.string().optional(), done: z.boolean().optional() }),
  component: ({ props }) => {
    const { send, streaming } = useCardEnv()
    const p = (props.priority || '').toLowerCase()
    return (
      <div className={cn(SURFACE, 'flex items-center gap-3 px-3.5 py-2.5')}>
        {props.done ? <CheckCircle2 className="h-4 w-4 shrink-0 text-green" /> : <Circle className="h-4 w-4 shrink-0 text-overlay1" />}
        <div className="min-w-0 flex-1">
          <p className={cn('text-sm', props.done ? 'text-overlay1 line-through' : 'text-text')}>{props.title}</p>
          {props.due && <p className="text-[11px] text-overlay1">{props.due}</p>}
        </div>
        {PRIORITY[p] && <Chip tone={PRIORITY[p]}>{p.toUpperCase()}</Chip>}
        {!props.done && (
          <button type="button" disabled={streaming} onClick={() => send(`Mark the task "${props.title}" as done`)}
                  className="rounded-full bg-white/[0.06] px-2.5 py-1 text-[11px] text-subtext1 hover:bg-green/15 hover:text-green disabled:opacity-40">
            Mark done
          </button>
        )}
      </div>
    )
  },
})

export const Person = defineComponent({
  name: 'Person',
  description: 'A person/contact: name, role, photo URL, email, phone, notes.',
  props: z.object({
    name: z.string(), role: z.string().optional(), image: z.string().optional(),
    email: z.string().optional(), phone: z.string().optional(), notes: z.string().optional(),
  }),
  component: ({ props }) => (
    <div className={cn(SURFACE, 'flex gap-3 p-3.5')}>
      {props.image
        ? <SafeImage src={props.image} alt={props.name} className="h-11 w-11 shrink-0 rounded-full" />
        : <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-green/40 to-green/10 text-sm font-semibold text-text">
            {props.name.split(/\s+/).map(w => w[0]).slice(0, 2).join('').toUpperCase()}
          </span>}
      <div className="min-w-0 space-y-0.5">
        <p className="text-sm font-medium text-text">{props.name}</p>
        {props.role && <p className="text-[11px] text-subtext0">{props.role}</p>}
        <div className="flex flex-wrap gap-x-3 text-[11px] text-overlay1">
          {props.email && <a href={`mailto:${props.email}`} className="flex items-center gap-1 hover:text-green"><Mail className="h-3 w-3" />{props.email}</a>}
          {props.phone && <span className="flex items-center gap-1"><Phone className="h-3 w-3" />{props.phone}</span>}
        </div>
        {props.notes && <p className="pt-0.5 text-xs text-subtext1">{props.notes}</p>}
      </div>
    </div>
  ),
})

export const EmailPreview = defineComponent({
  name: 'EmailPreview',
  description: 'One email from a Gmail tool result: from, subject, snippet, date, unread.',
  props: z.object({ from: z.string(), subject: z.string(), snippet: z.string().optional(), date: z.string().optional(), unread: z.boolean().optional() }),
  component: ({ props }) => (
    <div className={cn(SURFACE, 'flex gap-3 px-3.5 py-3', props.unread && 'border-green/25')}>
      <Mail className={cn('mt-0.5 h-4 w-4 shrink-0', props.unread ? 'text-green' : 'text-overlay1')} />
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline justify-between gap-2">
          <p className={cn('truncate text-xs', props.unread ? 'font-semibold text-text' : 'text-subtext1')}>{props.from}</p>
          {props.date && <span className="shrink-0 text-[10.5px] text-overlay1">{props.date}</span>}
        </div>
        <p className={cn('truncate text-sm', props.unread ? 'font-medium text-text' : 'text-subtext1')}>{props.subject}</p>
        {props.snippet && <p className="line-clamp-2 text-xs text-overlay1">{props.snippet}</p>}
      </div>
    </div>
  ),
})

export const Track = defineComponent({
  name: 'Track',
  description: 'A song/video: title, artist, cover image URL, duration. Has a Play button that asks you to play it.',
  props: z.object({ title: z.string(), artist: z.string().optional(), image: z.string().optional(), duration: z.string().optional() }),
  component: ({ props }) => {
    const { send, streaming } = useCardEnv()
    return (
      <div className={cn(SURFACE, 'flex items-center gap-3 p-2.5')}>
        <SafeImage src={props.image} alt={props.title} className="h-11 w-11 shrink-0 rounded-lg" placeholder />
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm text-text">{props.title}</p>
          {props.artist && <p className="truncate text-[11px] text-subtext0">{props.artist}</p>}
        </div>
        {props.duration && <span className="text-[11px] tabular-nums text-overlay1">{props.duration}</span>}
        <button type="button" aria-label={`Play ${props.title}`} disabled={streaming}
                onClick={() => send(`Play "${props.title}"${props.artist ? ` by ${props.artist}` : ''}`)}
                className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-green text-crust hover:opacity-90 disabled:opacity-40">
          <Play className="h-3.5 w-3.5 fill-crust" />
        </button>
      </div>
    )
  },
})
