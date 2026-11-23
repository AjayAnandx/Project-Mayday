/** Stored chart.json (Chart.js-shaped, written by report_generator) → ChartView props.
 *  Mirrors backend/core/openui_builder.py::chart_args so the Data tab and the chat card match. */
import type { ChartKind } from './ChartView'

export interface ChartJson {
  type?: string
  data?: { labels?: unknown[]; datasets?: { label?: string; data?: unknown[] }[] }
  options?: { plugins?: { title?: { text?: string } } }
}

export function chartViewProps(chart: ChartJson | null | undefined, fallbackTitle = 'Chart') {
  const data = chart?.data ?? {}
  const kindMap: Record<string, ChartKind> = { doughnut: 'donut', pie: 'pie', line: 'line' }
  return {
    kind: kindMap[chart?.type ?? ''] ?? 'bar' as ChartKind,
    title: chart?.options?.plugins?.title?.text || fallbackTitle,
    labels: (data.labels ?? []).map(String),
    series: (data.datasets ?? []).map(d => ({
      name: d.label || 'Value',
      values: (d.data ?? []).map(v => (typeof v === 'number' && Number.isFinite(v) ? v : Number(v) || 0)),
    })),
  }
}
