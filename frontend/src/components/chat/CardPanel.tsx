import { X } from 'lucide-react'
import { ChatOpenUIBlock } from '../../openui/ChatOpenUIBlock'
import type { UiPayload } from '../../types/chat'

/** Side panel showing one OpenUI card at a larger size (opened from a card's expand button). */
export function CardPanel({ ui, title, onClose }: { ui: UiPayload; title: string; onClose: () => void }) {
  return (
    <div className="w-full h-full flex flex-col bg-mantle">
      <div className="flex items-center justify-between px-4 py-2.5 border-b border-white/[0.06] shrink-0">
        <span className="text-sm font-medium text-text truncate">{title}</span>
        <button onClick={onClose} aria-label="Close panel" title="Close"
                className="p-1.5 rounded-lg text-overlay1 hover:bg-white/[0.06] hover:text-text">
          <X size={14} />
        </button>
      </div>
      <div className="flex-1 overflow-y-auto p-4"><ChatOpenUIBlock ui={ui} expandable={false} /></div>
    </div>
  )
}
