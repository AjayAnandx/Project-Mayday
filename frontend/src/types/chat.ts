/** Inline OpenUI spec built by backend/core/openui_builder.py. */
export interface UiPayload {
  lang: string
  title?: string
  fallback_text?: string
}

export interface WsMessage {
  type: 'message' | 'new_conversation' | 'load_conversation' | 'confirm_skill' | 'dismiss_skill' | 'music_command' | 'confirm_phase' | 'followup_opener' | 'followup_poll'
  phase?: string
  content?: string
  conversation_id?: string
  name?: string
  context?: string
  action?: string
  video_id?: string
  videoId?: string
  title?: string
  artist?: string
  thumb?: string
  thumbnail?: string
  language?: string
}

export interface MusicWsResponse {
  type: 'music'
  action: string
  track: import('./music').MusicTrack
  queue: import('./music').MusicTrack[]
}

export interface Conversation {
  id: string
  title: string
  created_at: string
  updated_at: string
  messages: { role: string; content: string; timestamp: string }[]
}

export interface WsResponse {
  type: 'token' | 'final' | 'tool_call' | 'done' | 'error' | 'conversation_loaded' | 'skill_suggested' | 'skill_activated' | 'skill_deactivated' | 'music' | 'approval_gate'
  ui?: UiPayload
  phase?: string
  message?: string
  content?: string
  voice_content?: string
  /** A check-in Mayday started on its own (prep / how-did-it-go): `speech` is its plain sentence for voice. */
  proactive?: boolean
  speech?: string
  kind?: string
  /** token: a streamed delta (append to the live message) rather than a whole reply. */
  stream?: boolean
  name?: string
  result?: string
  image_url?: string
  conversation?: Conversation
  action?: string
  track?: import('./music').MusicTrack
  queue?: import('./music').MusicTrack[]
}
