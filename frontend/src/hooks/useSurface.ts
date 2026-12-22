import { useCallback, useEffect, useRef, useState } from 'react'

export interface SurfaceItem {
  id: string; type: string; text: string; why?: string | null; mode: string
  has_action: boolean; chat_prompt?: string | null; editable: Record<string, string>
  /** reply drafts: the three wordings; mode 'copy' = personal mailbox (no draft possible, copy it yourself) */
  reply?: { variants: Record<string, string>; default: string; mode: 'draft' | 'copy'; link: string; text: string } | null
}

/** Quiet suggestion surfaces: 'chips' (a line of small suggestions) and 'tray' (drafts to approve).
 *  Polls while the tab is visible, sends the "seen" receipt once per item, and acts on an item. */
export function useSurface(kind: 'chips' | 'tray', pollMs = 30000) {
  const [items, setItems] = useState<SurfaceItem[]>([])
  const [error, setError] = useState<string | null>(null)
  const reported = useRef<Set<string>>(new Set())

  const load = useCallback(async () => {
    try {
      const r = await fetch(`/api/brain/${kind}`)
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      const data = await r.json()
      setItems(data[kind] ?? [])
      setError(null)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }, [kind])

  useEffect(() => {
    void load()
    const tick = () => { if (document.visibilityState === 'visible') void load() }
    const timer = window.setInterval(tick, pollMs)
    document.addEventListener('visibilitychange', tick)
    window.addEventListener('brain-surfaces-changed', tick)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', tick)
      window.removeEventListener('brain-surfaces-changed', tick)
    }
  }, [load, pollMs])

  // A receipt that a visible tab really had the item on screen (the backend tells "ignored" from "nobody looked").
  useEffect(() => {
    if (document.visibilityState !== 'visible') return
    for (const it of items) {
      if (reported.current.has(it.id)) continue
      reported.current.add(it.id)
      fetch(`/api/brain/suggestions/${it.id}/seen`, { method: 'POST' }).catch(() => reported.current.delete(it.id))
    }
  }, [items])

  /** outcome: accepted | dismissed. Returns an error message, or null on success. */
  const act = useCallback(async (it: SurfaceItem, outcome: 'accepted' | 'dismissed'): Promise<string | null> => {
    try {
      const r = await fetch(`/api/brain/suggestions/${it.id}/${outcome}`, { method: 'POST' })
      if (!r.ok) return `Couldn't do that (HTTP ${r.status}).`
      const body = await r.json()
      setItems(prev => prev.filter(x => x.id !== it.id))
      if (outcome === 'accepted') {
        if (it.chat_prompt) window.dispatchEvent(new CustomEvent('mayday-chat-send', { detail: it.chat_prompt }))
        // a new-release card: the accepted action resolved the release into a `music` message for the player
        try {
          const music = JSON.parse(body?.result?.action?.undo_payload || '{}')?.music
          if (music) window.dispatchEvent(new CustomEvent('mayday-music', { detail: { type: 'music', ...music } }))
        } catch { /* not a music action */ }
        window.dispatchEvent(new CustomEvent('planner-changed'))
        if (body?.result?.done === false && body.result.error) return String(body.result.error)
      }
      return null
    } catch (e) {
      return e instanceof Error ? e.message : String(e)
    }
  }, [])

  /** Approve a draft after changing it. Returns an error message, or null on success. */
  const edit = useCallback(async (it: SurfaceItem, changes: Record<string, string>): Promise<string | null> => {
    try {
      const r = await fetch(`/api/brain/suggestions/${it.id}/edit`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ changes }),
      })
      if (!r.ok) return `Couldn't save that (HTTP ${r.status}).`
      const body = await r.json()
      setItems(prev => prev.filter(x => x.id !== it.id))
      window.dispatchEvent(new CustomEvent('planner-changed'))
      return body?.result?.done === false && body.result.error ? String(body.result.error) : null
    } catch (e) {
      return e instanceof Error ? e.message : String(e)
    }
  }, [])

  return { items, error, reload: load, act, edit }
}
