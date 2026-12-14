import { useState } from 'react'
import { Check, X } from 'lucide-react'
import { useSurface } from '../../hooks/useSurface'

/** L1 ambient chips: small, silent, never a popup. Click a chip to accept it, x to dismiss.
 *  Renders nothing when there is nothing to show. */
export function ChipsBar({ className = '' }: { className?: string }) {
  const { items, act } = useSurface('chips')
  const [problem, setProblem] = useState<string | null>(null)
  if (items.length === 0 && !problem) return null

  const run = async (fn: () => Promise<string | null>) => setProblem(await fn())

  return (
    <div className={className} role="region" aria-label="Mayday noticed">
      <ul className="flex flex-wrap gap-1.5">
        {items.map(it => (
          <li key={it.id} className="group flex items-center rounded-full border border-surface1 bg-surface0/70 text-xs text-subtext1">
            <button onClick={() => void run(() => act(it, 'accepted'))} title={it.why ?? undefined}
              className="flex items-center gap-1.5 pl-3 pr-2 py-1.5 hover:text-text">
              <Check className="h-3 w-3 text-green" />
              <span className="max-w-[28rem] truncate">{it.text}</span>
            </button>
            <button onClick={() => void run(() => act(it, 'dismissed'))} aria-label={`Dismiss: ${it.text}`}
              className="pr-2.5 pl-1 py-1.5 text-overlay0 hover:text-text">
              <X className="h-3 w-3" />
            </button>
          </li>
        ))}
      </ul>
      {problem && <p className="mt-1 text-[11px] text-red">{problem}</p>}
    </div>
  )
}
