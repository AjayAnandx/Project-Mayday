import { useEffect, useState } from 'react'

interface Chip { id: string; kind: string; label: string }
interface Why { why?: string | null; chips: Chip[]; summary?: string[]; compartment?: string | null }

/** "Why?" for a suggestion or thought: the reason, what it was based on, and how the gates decided. */
export function WhyPanel({ id, fallback }: { id: string; fallback?: string }) {
  const [data, setData] = useState<Why | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let live = true
    fetch(`/api/brain/why/${id}`)
      .then(r => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
      .then(d => { if (live) setData(d) })
      .catch(() => { if (live) setFailed(true) })
    return () => { live = false }
  }, [id])

  // Offline or an old backend: still show the one-line reason we already have.
  if (failed || !data) {
    return fallback ? <p className="mt-1.5 text-[11px] text-overlay1 italic">{fallback}</p>
      : <p className="mt-1.5 text-[11px] text-overlay0">{failed ? 'No explanation available.' : 'Loading…'}</p>
  }
  return (
    <div className="mt-1.5 space-y-1.5 text-[11px]">
      {data.why && <p className="text-overlay1 italic">{data.why}</p>}
      {data.chips.length > 0 && (
        <div>
          <p className="text-overlay0">Based on</p>
          <ul className="mt-0.5 flex flex-wrap gap-1">
            {data.chips.map(c => (
              <li key={c.id} className="rounded-full bg-surface1 px-2 py-0.5 text-subtext1" title={c.id}>
                <span className="text-overlay0">{c.kind}:</span> {c.label}
              </li>
            ))}
          </ul>
        </div>
      )}
      {data.summary && data.summary.length > 0 && (
        <div>
          <p className="text-overlay0">How it was decided</p>
          <ul className="mt-0.5 list-disc pl-4 text-overlay1">
            {data.summary.map(s => <li key={s}>{s}</li>)}
          </ul>
        </div>
      )}
    </div>
  )
}
