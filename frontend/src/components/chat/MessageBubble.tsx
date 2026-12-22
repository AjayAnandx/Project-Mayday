import { useState } from 'react'
import { motion } from 'motion/react'
import { Check, ChevronDown, Copy, Wrench } from 'lucide-react'
import type { ChatMessage } from '../../hooks/useChat'
import { cn } from '../../lib/utils'
import { MarkdownRenderer } from './MarkdownRenderer'
import { ChatOpenUIBlock } from '../../openui/ChatOpenUIBlock'
import { hasOpenUI, splitOpenUI } from '../../openui/split'

/**
 * An assistant reply. In the web chat every reply is an OpenUI program the model designed for
 * that answer; plain markdown (older messages, or a model that ignored the format) renders as
 * styled prose, which is what the OpenUI `Text` component renders too.
 */
function AssistantContent({ content, streaming }: { content: string; streaming: boolean }) {
  const segments = splitOpenUI(content, streaming)
  if (segments.length === 1 && segments[0].kind === 'md') return <MarkdownRenderer content={content} />
  return (
    <div className="space-y-3">
      {segments.map((s, i) => s.kind === 'md'
        ? <div key={i}><MarkdownRenderer content={s.text} /></div>
        : <ChatOpenUIBlock key={i} ui={{ lang: s.lang }} streaming={!s.complete} expandable={false} />)}
    </div>
  )
}

/** Readable text of a reply for the copy button (an OpenUI program copies as its strings, not code). */
function copyText(content: string): string {
  if (!hasOpenUI(content)) return content
  const strings = [...content.matchAll(/"((?:[^"\\]|\\.)*)"/g)]
    .map(m => { try { return JSON.parse(`"${m[1]}"`) as string } catch { return m[1] } })
    .filter(s => s.length > 2 && !/^(https?:|\/|[a-z_]+$)/.test(s))
  return strings.join('\n')
}

/** Small gradient "M" mark used as Mayday's avatar. */
export function MaydayAvatar({ size = 'md', pulse = false }: { size?: 'sm' | 'md'; pulse?: boolean }) {
  return (
    <span
      aria-hidden
      className={cn(
        'shrink-0 rounded-[10px] bg-gradient-to-br from-[#4ade80] to-[#15803d] flex items-center justify-center text-black font-bold shadow-[0_0_14px_rgba(34,197,94,0.3)]',
        size === 'sm' ? 'w-6 h-6 text-[10px] rounded-lg' : 'w-8 h-8 text-xs',
        pulse && 'animate-pulse',
      )}
    >
      M
    </span>
  )
}

const TOOL_FAMILIES: [prefix: string, label: string][] = [
  ['plan_', 'Planner'], ['gmail_', 'Gmail'], ['maps_', 'Maps'], ['music_', 'Music'], ['video_', 'Video'],
  ['cc_', 'Claude Code'], ['git_', 'Git'], ['sandbox_', 'Sandbox'], ['playwright_', 'Browser'],
  ['research', 'Research'], ['web_search', 'Web search'], ['web_fetch', 'Web'], ['recall', 'Memory'],
  ['remember', 'Memory'], ['forget', 'Memory'], ['delete_entity', 'Memory'], ['add_project', 'Projects'],
  ['create_project', 'Projects'], ['list_project', 'Projects'], ['update_task', 'Projects'],
]

/** "plan_add" → "Planner · add", "web_search_exa" → "Web search". */
export function prettyToolName(name = '') {
  const fam = TOOL_FAMILIES.find(([p]) => name.startsWith(p))
  if (fam) {
    const rest = name.slice(fam[0].length).replace(/^_/, '').replace(/_?exa$/, '').replace(/_/g, ' ').trim()
    return rest ? `${fam[1]} · ${rest}` : fam[1]
  }
  const s = name.replace(/_/g, ' ')
  return s.charAt(0).toUpperCase() + s.slice(1)
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <button
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text)
          setCopied(true)
          setTimeout(() => setCopied(false), 1500)
        } catch { /* clipboard blocked */ }
      }}
      aria-label={copied ? 'Copied' : 'Copy message'}
      className="flex items-center gap-1 rounded-md px-1.5 py-1 text-[11px] text-overlay1 hover:text-text hover:bg-white/5"
    >
      {copied ? <Check className="h-3 w-3 text-green" /> : <Copy className="h-3 w-3" />}
      {copied ? 'Copied' : 'Copy'}
    </button>
  )
}

/** A run of consecutive tool calls: one quiet "Used N tools" row; cards the tools returned show below it. */
export function ToolActivity({ tools, compact = false }: { tools: ChatMessage[]; compact?: boolean }) {
  const media = tools.filter(t => t.image_url)
  const cards = tools.filter(t => t.ui?.lang)
  const [open, setOpen] = useState(false)
  // An approval card alone needs no "used a tool" header.
  if (tools.length === 1 && tools[0].tool_name === 'approval' && tools[0].ui) {
    return (
      <div className={cn(compact ? 'pl-0' : 'pl-11')}><ChatOpenUIBlock ui={tools[0].ui} expandable={false} /></div>
    )
  }
  const names = [...new Set(tools.map(t => prettyToolName(t.tool_name).split(' · ')[0]))]

  return (
    <motion.div initial={{ opacity: 0, y: 4 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.2 }}
                className={cn('space-y-2', compact ? 'pl-0' : 'pl-11')}>
      <div>
        <button onClick={() => setOpen(o => !o)} aria-expanded={open}
                className="flex items-center gap-1.5 rounded-lg px-1.5 py-1 -ml-1.5 text-left text-xs text-overlay1 hover:bg-white/[0.03] hover:text-subtext0">
          <Wrench className="h-3 w-3 text-green/70" />
          {tools.length === 1
            ? <span className="truncate max-w-[60ch]">{prettyToolName(tools[0].tool_name)}</span>
            : <span>Used {tools.length} tools · {names.slice(0, 4).join(', ')}{names.length > 4 ? '…' : ''}</span>}
          <ChevronDown className={cn('h-3 w-3 shrink-0 transition-transform', open && 'rotate-180')} />
        </button>
        {open && (
          <ol className="mt-1 space-y-2 rounded-xl border border-white/[0.05] bg-white/[0.015] px-3 py-2">
            {tools.map(t => (
              <li key={t.id} className="text-[11px]">
                <p className="font-medium text-green/90">{prettyToolName(t.tool_name)}</p>
                <pre className="mt-0.5 whitespace-pre-wrap break-words font-mono text-[10.5px] leading-relaxed text-overlay2 max-h-40 overflow-y-auto">{t.content}</pre>
              </li>
            ))}
          </ol>
        )}
      </div>
      {cards.map(t => <ChatOpenUIBlock key={`ui-${t.id}`} ui={t.ui!} />)}
      {media.map(t => (
        <img key={`m-${t.id}`} src={t.image_url} alt={`Result of ${prettyToolName(t.tool_name)}`}
             className="max-h-72 w-full object-contain rounded-2xl border border-white/[0.06] bg-black/40" />
      ))}
    </motion.div>
  )
}

interface MessageBubbleProps {
  message: ChatMessage
  /** tighter layout for side panels (voice transcript) */
  compact?: boolean
}

export function MessageBubble({ message, compact = false }: MessageBubbleProps) {
  if (message.role === 'tool') return <ToolActivity tools={[message]} compact={compact} />
  if (message.role === 'assistant' && !message.content) return null

  if (message.role === 'user') {
    return (
      <motion.div initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.2 }}
                  className="flex justify-end">
        <div className={cn(
          'rounded-2xl rounded-br-md bg-white/[0.07] border border-white/[0.06] text-text whitespace-pre-wrap break-words',
          compact ? 'max-w-[90%] px-3 py-2 text-xs' : 'max-w-[80%] px-4 py-2.5 text-sm',
        )}>
          {message.content}
        </div>
      </motion.div>
    )
  }

  if (message.content.startsWith('Error:')) {
    return (
      <div className="flex gap-3" role="alert">
        {!compact && <MaydayAvatar />}
        <div className={cn('min-w-0 flex-1 rounded-2xl border border-red/25 bg-red/[0.06] text-red/90',
          compact ? 'px-3 py-2 text-xs' : 'px-4 py-3 text-sm')}>
          <p className="font-medium text-red">Something went wrong</p>
          <p className="mt-1 text-subtext0 break-words">{message.content.replace(/^Error:\s*/, '')}</p>
        </div>
      </div>
    )
  }

  const streaming = !!message.streaming
  return (
    <motion.div initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.25 }}
                className="group flex gap-3">
      {!compact && <MaydayAvatar pulse={streaming} />}
      <div className="min-w-0 flex-1">
        <div className={cn('text-text', compact ? 'text-xs' : 'text-sm pt-1')}>
          <AssistantContent content={message.content} streaming={streaming} />
        </div>
        {!compact && !streaming && (
          <div className="mt-1 -ml-1.5 opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity">
            <CopyButton text={copyText(message.content)} />
          </div>
        )}
      </div>
    </motion.div>
  )
}
