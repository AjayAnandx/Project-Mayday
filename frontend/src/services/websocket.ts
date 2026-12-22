import type { WsMessage, WsResponse } from '../types/chat'

type WsCallback = (data: WsResponse) => void

export class ChatWebSocket {
  private ws: WebSocket | null = null
  private url: string
  private onMessage: WsCallback
  private onError?: (err: string) => void
  private onOpen?: () => void
  private onClose?: () => void
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null
  private shouldReconnect = true

  constructor(
    url: string,
    callbacks: {
      onMessage: WsCallback
      onError?: (err: string) => void
      onOpen?: () => void
      onClose?: () => void
    },
  ) {
    this.url = url
    this.onMessage = callbacks.onMessage
    this.onError = callbacks.onError
    this.onOpen = callbacks.onOpen
    this.onClose = callbacks.onClose
  }

  connect() {
    if (this.ws?.readyState === WebSocket.OPEN) return
    this.shouldReconnect = true

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const wsUrl = this.url.startsWith('ws') ? this.url : `${protocol}//${window.location.host}${this.url}`
    this.ws = new WebSocket(wsUrl)

    this.ws.onopen = () => this.onOpen?.()
    this.ws.onclose = () => {
      this.onClose?.()
      if (this.shouldReconnect) {
        this.reconnectTimer = setTimeout(() => this.connect(), 3000)
      }
    }
    this.ws.onerror = () => this.onError?.('WebSocket error')
    this.ws.onmessage = (event) => {
      try {
        const data: WsResponse = JSON.parse(event.data)
        this.onMessage(data)
      } catch {
        this.onError?.('Failed to parse message')
      }
    }
  }

  send(msg: WsMessage) {
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(msg))
    }
  }

  /** Ask the server whether a follow-up check-in ("how was your exam?") is due. It answers with an
   *  ordinary assistant message, or nothing. Safe to call often: the server rate-limits itself. */
  sendFollowupOpener() {
    this.send({ type: 'followup_opener' })
  }

  /** The user has been idle a while: ask the server whether a question is due now (prep / how did it go).
   *  Answers like the opener: an ordinary assistant message, or nothing. */
  sendFollowupPoll() {
    this.send({ type: 'followup_poll' })
  }

  sendConfirmPhase(phase: string) {
    this.send({ type: 'confirm_phase', phase })
  }

  sendConfirmSkill(name: string) {
    this.send({ type: 'confirm_skill', name })
  }

  sendDismissSkill() {
    this.send({ type: 'dismiss_skill' })
  }

  sendMusicCommand(payload: { action: string; video_id?: string; videoId?: string; title?: string; artist?: string; thumb?: string; language?: string }) {
    this.send({ type: 'music_command' as any, ...payload } as any)
  }

  disconnect() {
    this.shouldReconnect = false
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer)
    this.ws?.close()
    this.ws = null
  }
}
