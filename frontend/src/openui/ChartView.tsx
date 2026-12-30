/** Dependency-free SVG charts in Mayday's palette, with hover tooltips and an entry animation. */
import { useState } from 'react'
import { motion } from 'motion/react'
import { COLORS } from './shared'

export type ChartKind = 'bar' | 'line' | 'pie' | 'area' | 'stacked' | 'donut' | 'scatter'

interface Props {
  kind: ChartKind
  title: string
  labels: string[]
  series: { name: string; values: number[] }[]
  unit?: string
}

export function fmt(n: number, unit?: string) {
  const abs = Math.abs(n)
  const s = abs >= 1e9 ? `${(n / 1e9).toFixed(1)}B` : abs >= 1e6 ? `${(n / 1e6).toFixed(1)}M`
    : abs >= 1e3 ? `${(n / 1e3).toFixed(1)}K` : Number.isInteger(n) ? `${n}` : n.toFixed(2)
  return unit ? `${s} ${unit}` : s
}

const color = (i: number) => COLORS[i % COLORS.length]

function Legend({ items }: { items: string[] }) {
  if (items.length < 2) return null
  return (
    <div className="flex flex-wrap gap-3">
      {items.map((s, i) => (
        <span key={i} className="flex items-center gap-1.5 text-[11px] text-subtext0">
          <span className="h-2 w-2 rounded-full" style={{ background: color(i) }} />{s}
        </span>
      ))}
    </div>
  )
}

function Radial({ labels, series, unit, donut }: Props & { donut: boolean }) {
  const values = (series[0]?.values ?? []).map(v => Math.max(0, v))
  const total = values.reduce((a, b) => a + b, 0) || 1
  const [hover, setHover] = useState<number | null>(null)
  let angle = -Math.PI / 2
  const arcs = values.map((v, i) => {
    const a0 = angle
    angle += (v / total) * Math.PI * 2
    const large = angle - a0 > Math.PI ? 1 : 0
    const [x0, y0, x1, y1] = [Math.cos(a0), Math.sin(a0), Math.cos(angle), Math.sin(angle)].map(n => 50 + 40 * n)
    const d = values.length === 1 ? 'M50,10 A40,40 0 1 1 49.99,10 Z' : `M50,50 L${x0},${y0} A40,40 0 ${large} 1 ${x1},${y1} Z`
    return (
      <motion.path key={i} d={d} fill={color(i)} initial={{ opacity: 0 }} animate={{ opacity: hover === null || hover === i ? 1 : 0.35 }}
                   transition={{ duration: 0.35, delay: i * 0.04 }} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)} />
    )
  })
  const shown = hover ?? null
  return (
    <div className="flex flex-wrap items-center gap-5">
      <div className="relative h-40 w-40">
        <svg viewBox="0 0 100 100" className="h-40 w-40" role="img">
          {arcs}
          {donut && <circle cx="50" cy="50" r="24" fill="#0b0b0b" />}
        </svg>
        {donut && (
          <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center text-center">
            <span className="text-sm font-medium text-text tabular-nums">{fmt(shown !== null ? values[shown] : total, unit)}</span>
            <span className="max-w-[70px] truncate text-[10px] text-overlay1">{shown !== null ? labels[shown] : 'Total'}</span>
          </div>
        )}
      </div>
      <ul className="space-y-1">
        {labels.map((l, i) => (
          <li key={i} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}
              className="flex items-center gap-2 text-xs text-subtext1 cursor-default">
            <span className="h-2 w-2 rounded-full" style={{ background: color(i) }} />
            {l} <span className="text-overlay1 tabular-nums">{((values[i] ?? 0) / total * 100).toFixed(1)}%</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

function Cartesian({ kind, labels, series, unit }: Props) {
  const W = 600, H = 220, L = 52, B = 28, T = 10, R = 10
  const [hover, setHover] = useState<number | null>(null)
  const n = Math.max(1, labels.length)
  const stacked = kind === 'stacked'
  const totals = labels.map((_, i) => series.reduce((a, s) => a + Math.max(0, s.values[i] ?? 0), 0))
  const all = stacked ? totals : series.flatMap(s => s.values)
  const max = Math.max(0, ...all), min = stacked ? 0 : Math.min(0, ...all)
  const span = max - min || 1
  const y = (v: number) => T + (H - T - B) * (1 - (v - min) / span)
  const slot = (W - L - R) / n
  const cx = (i: number) => L + slot * (i + 0.5)
  // scatter: numeric labels become x positions; otherwise fall back to evenly spaced slots
  const xs = labels.map(Number)
  const numericX = kind === 'scatter' && xs.every(Number.isFinite) && n > 1
  const xMin = Math.min(...xs), xSpan = (Math.max(...xs) - xMin) || 1
  const px = (i: number) => numericX ? L + (W - L - R) * ((xs[i] - xMin) / xSpan) : cx(i)
  const ticks = [0, 0.25, 0.5, 0.75, 1].map(f => min + span * f)
  const step = Math.ceil(n / 12)
  const line = (s: Props['series'][number]) => s.values.map((v, i) => `${cx(i)},${y(v)}`).join(' ')

  return (
    <div className="relative" onMouseLeave={() => setHover(null)}>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-auto" role="img">
        {ticks.map((t, i) => (
          <g key={i}>
            <line x1={L} x2={W - R} y1={y(t)} y2={y(t)} stroke="rgba(255,255,255,0.06)" />
            <text x={L - 6} y={y(t) + 3} textAnchor="end" fontSize="10" fill="#737373">{fmt(t, unit && i === 4 ? unit : undefined)}</text>
          </g>
        ))}
        {labels.map((l, i) => i % step === 0 && (
          <text key={i} x={px(i)} y={H - 8} textAnchor="middle" fontSize="10" fill="#737373">
            {l.length > 10 ? `${l.slice(0, 9)}…` : l}
          </text>
        ))}
        {hover !== null && kind !== 'bar' && kind !== 'stacked' && (
          <line x1={px(hover)} x2={px(hover)} y1={T} y2={H - B} stroke="rgba(255,255,255,0.15)" strokeDasharray="3 3" />
        )}

        {kind === 'bar' && series.map((s, si) => {
          const bw = (slot * 0.7) / series.length
          return s.values.map((v, i) => (
            <motion.rect key={`${si}-${i}`} x={L + slot * i + slot * 0.15 + bw * si} width={Math.max(1, bw - 1)} rx="2"
                         fill={color(si)} opacity={hover === null || hover === i ? 1 : 0.45}
                         initial={{ y: y(0), height: 0 }} animate={{ y: Math.min(y(v), y(0)), height: Math.abs(y(v) - y(0)) }}
                         transition={{ duration: 0.45, delay: Math.min(i * 0.02, 0.4) }} />
          ))
        })}

        {stacked && labels.map((_, i) => {
          let acc = 0
          return series.map((s, si) => {
            const v = Math.max(0, s.values[i] ?? 0)
            const top = y(acc + v), bottom = y(acc)
            acc += v
            return (
              <motion.rect key={`${si}-${i}`} x={L + slot * i + slot * 0.18} width={Math.max(1, slot * 0.64)}
                           fill={color(si)} opacity={hover === null || hover === i ? 1 : 0.45}
                           initial={{ y: bottom, height: 0 }} animate={{ y: top, height: bottom - top }}
                           transition={{ duration: 0.45, delay: Math.min(i * 0.02, 0.4) + si * 0.05 }} />
            )
          })
        })}

        {kind === 'area' && series.map((s, si) => (
          <motion.polygon key={`a${si}`} fill={color(si)} fillOpacity={0.14}
                          points={`${cx(0)},${y(Math.max(min, 0))} ${line(s)} ${cx(s.values.length - 1)},${y(Math.max(min, 0))}`}
                          initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: 0.6 }} />
        ))}

        {(kind === 'line' || kind === 'area') && series.map((s, si) => (
          <g key={si}>
            <motion.polyline fill="none" stroke={color(si)} strokeWidth="2" strokeLinejoin="round" points={line(s)}
                             initial={{ pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ duration: 0.8, ease: 'easeOut' }} />
            {s.values.length <= 40 && s.values.map((v, i) => (
              <circle key={i} cx={cx(i)} cy={y(v)} r={hover === i ? 4 : 2.5} fill={color(si)} />
            ))}
          </g>
        ))}

        {kind === 'scatter' && series.map((s, si) => s.values.map((v, i) => (
          <motion.circle key={`${si}-${i}`} cx={px(i)} cy={y(v)} r={hover === i ? 5.5 : 4} fill={color(si)} fillOpacity={0.8}
                         initial={{ scale: 0 }} animate={{ scale: 1 }} transition={{ delay: Math.min(i * 0.01, 0.4) }} />
        )))}

        {/* hover targets: one transparent column per label */}
        {labels.map((_, i) => (
          <rect key={`h${i}`} x={(numericX ? px(i) - 6 : L + slot * i)} y={T} width={numericX ? 12 : slot} height={H - T - B}
                fill="transparent" onMouseEnter={() => setHover(i)} />
        ))}
      </svg>

      {hover !== null && (
        <div className="pointer-events-none absolute top-1 z-10 min-w-[120px] rounded-lg border border-white/[0.08] bg-black/90 px-2.5 py-1.5 text-[11px] shadow-lg"
             style={{ left: `${Math.min(80, Math.max(0, (px(hover) / W) * 100 - 8))}%` }}>
          <p className="mb-0.5 font-medium text-text">{labels[hover]}</p>
          {series.map((s, si) => (
            <p key={si} className="flex items-center gap-1.5 text-subtext1">
              <span className="h-1.5 w-1.5 rounded-full" style={{ background: color(si) }} />
              <span className="truncate">{s.name}</span>
              <span className="ml-auto pl-2 tabular-nums text-text">{fmt(s.values[hover] ?? 0, unit)}</span>
            </p>
          ))}
          {stacked && <p className="mt-0.5 border-t border-white/[0.08] pt-0.5 text-overlay1">Total <span className="float-right tabular-nums text-text">{fmt(totals[hover], unit)}</span></p>}
        </div>
      )}
    </div>
  )
}

export function ChartView(raw: Props) {
  // Model-written (and still-streaming) charts can be partial: missing arrays, non-numbers,
  // series shorter than labels. Normalise once so every renderer below can trust its input.
  const labels = Array.isArray(raw.labels) ? raw.labels.map(String) : []
  const series = (Array.isArray(raw.series) ? raw.series : [])
    .filter(s => s && typeof s === 'object')
    .map(s => ({
      name: String(s.name ?? 'Value'),
      values: labels.map((_, i) => {
        const v = Array.isArray(s.values) ? Number(s.values[i]) : Number.NaN
        return Number.isFinite(v) ? v : 0
      }),
    }))
  if (!labels.length || !series.length) {
    return (
      <figure className="w-full max-w-3xl rounded-2xl border border-white/[0.06] p-3 space-y-2">
        <figcaption className="text-xs font-medium text-subtext1">{raw.title}</figcaption>
        <div className="h-24 animate-pulse rounded-xl bg-white/[0.03]" />
      </figure>
    )
  }
  const props: Props = { ...raw, labels, series }
  const radial = props.kind === 'pie' || props.kind === 'donut'
  return (
    <figure className="w-full max-w-3xl rounded-2xl border border-white/[0.06] p-3 space-y-2">
      <figcaption className="text-xs font-medium text-subtext1">{props.title}</figcaption>
      {radial ? <Radial {...props} donut={props.kind === 'donut'} /> : <Cartesian {...props} />}
      {!radial && <Legend items={props.series.map(s => s.name)} />}
    </figure>
  )
}

/** Tiny inline trend line for a Metric-like tile. */
export function Sparkline({ values, up }: { values: number[]; up?: boolean }) {
  if (values.length < 2) return null
  const max = Math.max(...values), min = Math.min(...values), span = max - min || 1
  const pts = values.map((v, i) => `${(i / (values.length - 1)) * 100},${28 - ((v - min) / span) * 24}`).join(' ')
  const rising = up ?? values[values.length - 1] >= values[0]
  return (
    <svg viewBox="0 0 100 30" preserveAspectRatio="none" className="h-8 w-full">
      <motion.polyline fill="none" stroke={rising ? '#22c55e' : '#ef4444'} strokeWidth="2" points={pts}
                       vectorEffect="non-scaling-stroke" initial={{ pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ duration: 0.7 }} />
    </svg>
  )
}
