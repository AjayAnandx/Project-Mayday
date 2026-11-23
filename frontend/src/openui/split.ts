/**
 * Splits an assistant reply into markdown and OpenUI programs.
 *
 * The web chat asks the model to answer with a bare openui-lang program (`root = Stack([...])`
 * then one statement per line). Models sometimes still fence it (```openui / ```openui-lang) or
 * put a sentence before it, so all three shapes are accepted. Plain markdown stays markdown.
 * No OpenUI imports here, so text-only replies never load the OpenUI chunk.
 */
export type ReplySegment =
  | { kind: 'md'; text: string }
  /** `complete` = the program is fully received (false while it is still streaming in). */
  | { kind: 'ui'; lang: string; complete: boolean }

const FENCE = /```[ \t]*open-?ui[\w-]*[ \t]*\r?\n([\s\S]*?)(?:\r?\n```|$)/gi
const BARE_ROOT = /^[ \t]*root[ \t]*=[ \t]*Stack\(/m

export function hasOpenUI(text: string): boolean {
  return /```[ \t]*open-?ui/i.test(text) || BARE_ROOT.test(text)
}

export function splitOpenUI(text: string, streaming = false): ReplySegment[] {
  if (!hasOpenUI(text)) return [{ kind: 'md', text }]
  const out: ReplySegment[] = []

  if (!/```[ \t]*open-?ui/i.test(text)) {
    // Bare program: everything from the `root = Stack(` line on is the program.
    const m = BARE_ROOT.exec(text)!
    const before = text.slice(0, m.index)
    if (before.trim()) out.push({ kind: 'md', text: before })
    out.push({ kind: 'ui', lang: text.slice(m.index).trim(), complete: !streaming })
    return out
  }

  let last = 0
  for (const m of text.matchAll(FENCE)) {
    const start = m.index ?? 0
    if (start > last) out.push({ kind: 'md', text: text.slice(last, start) })
    // The body is lazy, so a match ending in ``` ended on the closing fence; otherwise the block
    // ran to the end of the text (still streaming, or the model forgot to close it).
    out.push({ kind: 'ui', lang: m[1].trim(), complete: m[0].endsWith('```') || !streaming })
    last = start + m[0].length
  }
  if (last < text.length) out.push({ kind: 'md', text: text.slice(last) })
  return out.filter(s => s.kind === 'ui' || s.text.trim())
}
