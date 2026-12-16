/**
 * WS 客户端封装（契约 5.2 / 9.4 / 9.6）
 * - 连接：ws://<VITE_WS_BASE>/ws/chat/{session_id}?token=<jwt>（12.5：地址读环境变量，不用 location.host 推断）
 * - 信封统一 {type, ts, session_id, data}
 * - 心跳：30s 发一次 ping；90s 无任何下行消息判死并重连（9.4）
 * - 断线续传：本地记 last_message_id，重连后首帧发 resume（9.6）
 * - 自动重连：指数退避 1s→2s→4s…上限 15s；主动 close() 不重连
 */

import { WS_BASE, rid } from '@/config/base'

const HEARTBEAT_MS = 30_000
const DEAD_MS = 90_000
const BACKOFF_BASE = 1_000
const BACKOFF_MAX = 15_000

export const WS_STATUS = {
  IDLE: 'idle',
  CONNECTING: 'connecting',
  OPEN: 'open',
  RECONNECTING: 'reconnecting',
  CLOSED: 'closed',
}

export class ChatSocket {
  /**
   * @param {object} opts
   * @param {string} opts.sessionId  会话 id
   * @param {string} [opts.token]    JWT（默认读 localStorage）
   * @param {(type:string, data:any, env:object)=>void} [opts.onEvent]  服务端事件回调
   * @param {(status:string)=>void} [opts.onStatus]  连接状态变化回调
   */
  constructor({ sessionId, token, lastMessageId, onEvent, onStatus, onMessageId } = {}) {
    this.sessionId = sessionId
    this.token = token ?? localStorage.getItem('token') ?? ''
    this.onEvent = onEvent ?? (() => {})
    this.onStatus = onStatus ?? (() => {})
    this.onMessageId = onMessageId ?? (() => {})

    this.socket = null
    this.status = WS_STATUS.IDLE
    this.lastMessageId = lastMessageId ?? null // 9.6：已消费的最大消息 id，重连后 resume 用

    this._intentionalClose = false
    this._retry = 0
    this._reconnectTimer = null
    this._heartbeatTimer = null
    this._deadTimer = null
    this._pendingQueue = [] // open 前暂存的待发消息
  }

  connect() {
    if (
      this.socket &&
      (this.socket.readyState === WebSocket.OPEN || this.socket.readyState === WebSocket.CONNECTING)
    ) {
      return
    }
    this._intentionalClose = false
    this._setStatus(this._retry > 0 ? WS_STATUS.RECONNECTING : WS_STATUS.CONNECTING)

    const base = WS_BASE
    const url = `${base}/ws/chat/${encodeURIComponent(this.sessionId)}?token=${encodeURIComponent(this.token)}`
    this.socket = new WebSocket(url)

    this.socket.onopen = () => {
      this._retry = 0
      this._setStatus(WS_STATUS.OPEN)
      // 9.6：重连后首帧发 resume，服务端补发差量消息
      if (this.lastMessageId != null) {
        this._rawSend('resume', { last_message_id: this.lastMessageId })
      }
      this._flushPending()
      this._startHeartbeat()
    }

    this.socket.onmessage = (evt) => {
      let env
      try {
        env = JSON.parse(evt.data)
      } catch {
        return // 非信封格式忽略
      }
      this._touchAlive()
      // 后端用 mid 作为会话内事件序号（断线补发按它增量），兼容 id/message_id 写法
      const id = env.mid ?? env.id ?? env.data?.message_id ?? env.data?.id
      if (Number.isFinite(id)) {
        this.lastMessageId = id
        this.onMessageId(id)
      }
      this.onEvent(env.type, env.data, env)
    }

    this.socket.onclose = () => {
      this._clearTimers()
      this.socket = null
      if (this._intentionalClose) {
        this._setStatus(WS_STATUS.CLOSED)
        return
      }
      this._setStatus(WS_STATUS.RECONNECTING)
      const delay = Math.min(BACKOFF_BASE * 2 ** this._retry, BACKOFF_MAX)
      this._retry += 1
      this._reconnectTimer = setTimeout(() => this.connect(), delay)
    }

    this.socket.onerror = () => {
      // onerror 之后必触发 onclose，重连逻辑统一在 onclose 处理
    }
  }

  /**
   * 发送客户端事件（5.2 客户端→服务端表）
   * @param {string} type  user_message / file_uploaded / form_submit / action / resume / ping
   * @param {object} data
   */
  send(type, data = {}) {
    if (this.socket && this.socket.readyState === WebSocket.OPEN) {
      this._rawSend(type, data)
    } else {
      this._pendingQueue.push({ type, data })
      this.connect() // 顺带拉起连接
    }
  }

  /** action 事件带 request_id 幂等去重（9.3），调用方未提供时自动生成 */
  sendAction(action, payload = {}) {
    this.send('action', { action, payload, request_id: rid() })
  }

  close() {
    this._intentionalClose = true
    this._clearTimers()
    this._pendingQueue = []
    if (this.socket) {
      this.socket.onclose = null
      this.socket.close()
      this.socket = null
    }
    this._setStatus(WS_STATUS.CLOSED)
  }

  // ---------- 内部 ----------

  _rawSend(type, data) {
    this.socket.send(
      JSON.stringify({ type, ts: new Date().toISOString(), session_id: this.sessionId, data }),
    )
  }

  _flushPending() {
    while (this._pendingQueue.length) {
      const { type, data } = this._pendingQueue.shift()
      this._rawSend(type, data)
    }
  }

  _startHeartbeat() {
    this._clearTimers()
    this._heartbeatTimer = setInterval(() => this._rawSend('ping', {}), HEARTBEAT_MS)
    this._touchAlive()
  }

  /** 收到任何下行消息即认为链路存活；90s 无消息判死，主动断开触发重连 */
  _touchAlive() {
    if (this._deadTimer) clearTimeout(this._deadTimer)
    this._deadTimer = setTimeout(() => {
      if (this.socket) this.socket.close()
    }, DEAD_MS)
  }

  _clearTimers() {
    if (this._heartbeatTimer) clearInterval(this._heartbeatTimer)
    if (this._deadTimer) clearTimeout(this._deadTimer)
    if (this._reconnectTimer) clearTimeout(this._reconnectTimer)
    this._heartbeatTimer = this._deadTimer = this._reconnectTimer = null
  }

  _setStatus(s) {
    if (this.status === s) return
    this.status = s
    this.onStatus(s)
  }
}
