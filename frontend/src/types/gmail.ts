export interface GmailUserSlot {
  email: string
  authenticated: boolean
  history_id: string | null
}

export interface GmailStatus {
  enabled: boolean
  account: string
  agent_email: string
  authenticated: boolean
  history_id: string | null
  user: GmailUserSlot
  redirect_uri: string
  ui_mode: string
}

export interface GmailMessages {
  q: string
  messages: { id: string; threadId: string }[]
  resultSizeEstimate: number
}

export type MailCategory = 'mayday' | 'business' | 'personal' | 'other'

export interface Mailbox {
  id: string
  category: MailCategory
  label: string
  color: string
  email: string
  oauth_client: string
  enabled: boolean
  status: 'ok' | 'needs_reconnect' | 'not_connected'
  authenticated: boolean
  can_send: boolean
  scope: string
  auto_labels?: boolean
}

/** A mail correspondent; person_id links it to a known person (pl:<planner id> / kg:<node id>). */
export interface MailClient { hash: string; name: string; company: string; mailboxes: string[]; n_in: number; n_out: number; last_contact: string; person_id: string | null; person_name: string | null; link_by: string | null }
export interface StyleProfile { greetings: Record<string, number>; signoffs: Record<string, number>; avg_words: number; n: number; notes: string; summary: string }
export interface BackfillState { status: 'idle' | 'started' | 'running' | 'done' | 'error'; done?: number; total?: number; error?: string }

export type MailClass = 'needs_reply' | 'waiting_on_them' | 'fyi' | 'lead' | 'money' | 'ignore'

export interface MailThread {
  account: string
  thread_id: string
  who: string
  title: string | null
  cls: MailClass
  priority: number
  reason: string
  confidence: number
  check_flag: number
  by: string
  last_dir: 'in' | 'out'
  last_ts: string
  owed: '' | 'you' | 'them'
  snoozed_until: string | null
  mailbox_label: string
  mailbox_color: string
}
