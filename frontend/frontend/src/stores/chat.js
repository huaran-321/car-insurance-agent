import { defineStore } from 'pinia'
import { ElMessage } from 'element-plus'
import { ChatSocket, WS_STATUS } from '@/ws/wsClient'
import { fetchHandoffStatus, fetchSessionMessages } from '@/api/sessions'
import { uploadFile } from '@/api/files'
import { useSessionStore, toStageNum } from './session'
import { useAuthStore, storageUid } from './auth'

let socket = null // 非响应式，避免 Proxy 包裹 WebSocket

// 缓存键按登录账号隔离：业务员和用户在同一浏览器切换时不共享对话记忆
const cacheKey = (sid) => `chat_cache_${storageUid()}_${sid}`
const lastIdKey = (sid) => `last_message_id_${storageUid()}_${sid}`

/** 9.1 错误码 → 提示文案（与 http.js 保持一致） */
const CODE_MSGS = {
  40001: '参数有误',
  40101: '登录已过期，请重新登录',
  40301: '当前角色无权操作',
  40401: '资源不存在',
  40901: '状态已变化，请刷新后重试',
  42201: '信息校验未通过',
  42901: '操作过于频繁',
  50001: '服务内部错误',
  50201: '系统繁忙，请稍后再试',
  50301: '服务维护中',
}

let seq = 0
const localId = () => `local-${Date.now()}-${seq++}`

export const useChatStore = defineStore('chat', {
  state: () => ({
    sessionId: null,
    messages: [],
    stage: 0,
    wsStatus: WS_STATUS.IDLE,
    typing: false,
    /** 当前正在流式输出的那条消息的本地 id（后端逐字下发 delta，不带消息 id） */
    streamingId: null,
    paused: false,
    uploading: false,
    uploadProgress: 0,
    /** 第二车牌自动开新会话：后端 session_redirect 事件带 new_session_id，ChatView 监听后跳转 */
    redirectSession: null,
    /** 后端随 agent_message 下发的阶段化快捷选项（选择题按钮，仍可自由打字） */
    quickReplies: [],
    /** 人工接管：客服在线状态（5 秒轮询 /api/sessions/{id}/handoff） */
    handoff: { status: '', operator: null, online: false },
    /** 本次挂起只提示一次，避免每条消息都刷「已转人工」 */
    pausedNotified: false,
  }),
  getters: {
    /** 已确认过的报价是否过期（控制顶部提示） */
    lastQuote(state) {
      return [...state.messages].reverse().find((m) => m.cardType === 'quote')?.data ?? null
    },
  },
  actions: {
    // ---------- 连接生命周期 ----------
    attach(sessionId, token) {
      this.detach()
      this.sessionId = sessionId
      this.messages = []
      this.stage = 0
      this.typing = false
      this.streamingId = null
      this.paused = false
      this.quickReplies = []
      this.handoff = { status: '', operator: null, online: false }
      this.pausedNotified = false
      this.restoreCache()

      socket = new ChatSocket({
        sessionId,
        token,
        lastMessageId: Number(localStorage.getItem(lastIdKey(sessionId))) || null,
        onStatus: (s) => (this.wsStatus = s),
        onMessageId: (id) => localStorage.setItem(lastIdKey(sessionId), String(id)),
        onEvent: (type, data, env) => this.handleEvent(type, data, env),
      })
      socket.connect()
      this.loadHistory()
      this.refreshHandoff()
    },
    detach() {
      socket?.close()
      socket = null
      this.wsStatus = WS_STATUS.IDLE
    },
    async loadHistory() {
      const sid = this.sessionId
      try {
        const data = await fetchSessionMessages(sid, { limit: 100 })
        const list = Array.isArray(data) ? data : (data?.messages ?? data?.items ?? [])
        const mapped = list
          .map((m) => {
            if (m.role === 'user') {
              let text = m.content
              try {
                text = JSON.parse(m.content)?.text ?? text
              } catch {
                /* content 已是纯文本 */
              }
              if (!text || !String(text).trim()) return null
              return { id: m.id, role: 'user', kind: 'text', text, ts: m.created_at }
            }
            if (m.role === 'assistant' || m.role === 'agent') {
              // 人工客服回复落库为 assistant（保 LLM 上下文），凭 meta.via=handoff 还原为 human 气泡
              let via = ''
              try {
                const meta = typeof m.meta === 'string' ? JSON.parse(m.meta || '{}') : (m.meta || {})
                via = meta.via || ''
              } catch { /* 无 meta */ }
              const role = via === 'handoff' ? 'human' : 'agent'
              return { id: m.id, role, kind: 'text', text: m.content, ts: m.created_at }
            }
            if (m.role === 'human' || m.role === 'operator') {
              return { id: m.id, role: 'human', kind: 'text', text: m.content, ts: m.created_at }
            }
            return null
          })
          .filter(Boolean)
        // 缓存优先（含卡片），缓存为空时用接口历史
        if (!this.messages.length && mapped.length) {
          this.messages = mapped
          this.scrollToBottom()
        }
      } catch {
        /* 历史拉取失败不阻塞实时流 */
      }
    },

    // ---------- 用户动作 ----------
    sendText(text) {
      const t = text.trim()
      if (!t || !socket) return
      this.push({ id: localId(), role: 'user', kind: 'text', text: t, ts: new Date().toISOString() })
      // 契约 5.2：C→S 用户文本用 content（后端也兼容 text，双保险）
      socket.send('user_message', { content: t, text: t })
      this.quickReplies = []
      this.scrollToBottom()
    },
    submitForm(formType, fields) {
      socket?.send('form_submit', { form_type: formType, fields })
    },
    sendAction(action, payload = {}) {
      socket?.sendAction(action, payload)
    },
    async uploadAndSend(file, docType = 'vehicle_license_front') {
      if (!file) return null
      this.uploading = true
      this.uploadProgress = 0
      try {
        const data = await uploadFile(file, (p) => (this.uploadProgress = p))
        this.push({
          id: localId(),
          role: 'user',
          kind: 'file',
          text: file.name,
          ts: new Date().toISOString(),
        })
        // 后端要求 file_uploaded 必须带 kind + doc_type：
        // 行驶证 vehicle_license_front/_back，身份证 id_card_front/_back
        const kind = docType.startsWith('id_card')
          ? 'id_card'
          : docType.startsWith('inspection')
            ? 'inspection'
            : 'vehicle_license'
        socket?.send('file_uploaded', { file_id: data.file_id, kind, doc_type: docType })
        return data
      } catch {
        return null
      } finally {
        this.uploading = false
      }
    },
    recall() {
      // 9.4：LLM 失败后会话标记可重发，重发最后一条用户消息
      const last = [...this.messages].reverse().find((m) => m.role === 'user' && m.kind === 'text')
      if (last) socket?.send('user_message', { content: last.text, text: last.text })
    },

    /** 拉取人工接管 + 客服在线（ChatView 每 5 秒轮询，决定「已接管/暂时离开」） */
    async refreshHandoff() {
      const sid = this.sessionId
      if (!sid) return
      try {
        const res = await fetchHandoffStatus(sid)
        const data = res?.handoff !== undefined ? res : (res?.data ?? res)
        if (this.sessionId !== sid) return
        const h = data?.handoff
        if (!h) {
          this.handoff = { status: '', operator: null, online: false }
          return
        }
        const p = data?.presence || {}
        this.handoff = { status: h.status, operator: p.operator || h.operator, online: !!p.online }
        // 刷新/直接打开一个已在人工接管中的会话时，也要恢复挂起态（否则输入框可发、看不到接管提示条）
        const suspended = h.status === 'waiting' || h.status === 'active'
        if (suspended && !this.paused) this.paused = true
        else if (!suspended && this.paused) {
          this.paused = false
          this.pausedNotified = false
        }
      } catch {
        /* 轮询失败不打断对话，下个周期再试 */
      }
    },

    // ---------- 服务端事件 reducer（5.2 全量） ----------
    handleEvent(type, data = {}, env = {}) {
      const sessionStore = useSessionStore()
      const sid = this.sessionId

      switch (type) {
        case 'connected':
          // 后端连接成功即下发当前阶段（字符串 key）
          if (data.stage) {
            this.stage = toStageNum(data.stage)
            sessionStore.applyStageChanged(sid, this.stage)
          }
          break

        case 'agent_message': {
          // 真实后端按字下发 {delta, done}，不带消息 id；用本地 streamingId 归并同一条回复
          const delta = data.delta ?? data.text_delta ?? ''
          if (data.done) {
            let m = this.messages.find((x) => x.id === this.streamingId)
            if (!m && data.text) {
              // 断线续传/刷新后 streamingId 已丢失：整条回复兜底补进列表，绝不吞字
              const dup = this.messages.some(
                (x) => x.role === 'agent' && x.kind === 'text' && x.text === data.text,
              )
              if (!dup) {
                m = { id: localId(), role: 'agent', kind: 'text', text: data.text, ts: env.ts, streaming: false }
                this.messages.push(m)
              }
            } else if (m) {
              if (data.text) m.text = data.text
              m.streaming = false
            }
            this.streamingId = null
            this.typing = false
            if (Array.isArray(data.quick_replies)) this.quickReplies = data.quick_replies
          } else {
            this.typing = true
            let m = this.messages.find((x) => x.id === this.streamingId)
            if (!m) {
              m = {
                id: localId(),
                role: 'agent',
                kind: 'text',
                text: '',
                ts: env.ts,
                streaming: true,
              }
              this.messages.push(m)
              this.streamingId = m.id
            }
            m.text += delta
          }
          this.scrollToBottom()
          break
        }

        case 'stage_changed':
          // 真实后端下发 {from, to, trigger}，文档为 {stage, stage_name}
          this.stage = toStageNum(data.stage ?? data.to)
          sessionStore.applyStageChanged(sid, this.stage)
          break

        case 'ocr_result':
          this.upsertCard('ocr', data, () => 'ocr')
          break

        case 'field_required':
          this.upsertCard('field', data, (d) => d.form_type ?? d.ask_style ?? 'field')
          break

        case 'plan_updated':
          this.staleCards('plan')
          // 真实后端一次下发 plans[]，文档为单方案 plan_id
          this.upsertCard('plan', data, (d) => d.plan_id ?? 'plans')
          break

        case 'quote_result':
          this.staleCards('quote')
          this.upsertCard('quote', data, (d) => d.quote_id)
          break

        case 'underwriting_result': {
          this.staleCards('quote')
          // 后端已幂等，前端再兜一层：同一次核保同一结论不重复弹卡
          const sig = `${data.underwriting_id || data.uw_id || ''}:${data.status || ''}`
          const dup = this.messages.some(
            (m) => m.cardType === 'underwriting' && m.data?.__sig === sig,
          )
          if (!dup) this.pushCard('underwriting', { ...data, __sig: sig })
          break
        }

        case 'payment_redirect':
          this.upsertCard('payment', data, (d) => d.order_id)
          break

        case 'order_status':
          this.pushNotice(`订单 ${data.order_id} 状态：${data.status}`)
          break

        case 'policy_issued':
          this.upsertCard('policy', data, (d) => d.order_id)
          break

        case 'handoff_triggered':
          this.pushCard('handoff', data)
          break

        case 'handoff_message':
          this.push({ id: localId(), role: 'human', kind: 'text', text: data.text, ts: env.ts })
          break

        case 'handoff_user_message': {
          // 挂起期间用户消息实时转达：仅客服旁观端渲染（用户自己已本地追加，避免重复）
          const auth = useAuthStore()
          if (auth.role === 'operator' && data.content) {
            this.push({ id: localId(), role: 'user', kind: 'text', text: data.content, ts: env.ts })
          }
          break
        }

        case 'agent_paused':
          this.paused = true
          // 挂起期间每条用户消息后端都会重申 agent_paused：只在首次提示，避免刷屏
          if (!this.pausedNotified) {
            this.pausedNotified = true
            this.pushNotice('已转人工，智能体暂停应答，人工客服正在接入')
          }
          this.refreshHandoff()
          break

        case 'handoff_presence': {
          // 客服进入/离开（或心跳超时）由后端广播，前端即时更新状态条
          this.handoff = {
            status: data.status || this.handoff.status,
            operator: data.operator || null,
            online: !!data.online,
          }
          if (!data.online && this.paused) this.pushNotice('客服暂时离开，消息会保留，客服回来即可看到')
          break
        }

        case 'agent_resumed':
          this.paused = false
          this.pausedNotified = false
          this.handoff = { status: '', operator: null, online: false }
          break

        case 'quote_expired': {
          const card = this.messages.find(
            (m) => m.cardType === 'quote' && m.data.quote_id === data.quote_id,
          )
          if (card) card.data.__expired = true
          this.pushNotice('报价已超过 24 小时有效期，请重新报价')
          break
        }

        case 'session_redirect': // 后端实名事件：第二车牌自动开新会话
        case 'new_session_created': {
          sessionStore.fetchList().catch(() => {})
          const nsid = data.new_session_id || data.session_id || null
          this.pushNotice(`检测到第二辆车 ${data.plate || ''}，已自动开启新会话`)
          if (nsid) this.redirectSession = nsid
          break
        }

        case 'batch_item_status':
          // A4 批量面板订阅（第二批实现）
          break

        case 'error': {
          const msg = data.msg || CODE_MSGS[data.code] || '处理失败'
          this.pushNotice(`⚠️ ${msg}`, true)
          if (data.code !== 42201) ElMessage.error(msg)
          break
        }

        default:
          // 未知事件忽略，避免前端崩溃（契约可增补）
          break
      }
      this.persistCache()
    },

    // ---------- 消息操作 ----------
    push(msg) {
      this.messages.push(msg)
      if (msg && msg.text && (msg.role === 'user' || msg.role === 'agent' || msg.role === 'human')) {
        useSessionStore().touchPreview(this.sessionId, msg.text)
      }
      this.persistCache()
    },
    pushNotice(text, isError = false) {
      this.push({
        id: localId(),
        role: 'system',
        kind: 'notice',
        text,
        error: isError,
        ts: new Date().toISOString(),
      })
    },
    pushCard(cardType, data) {
      this.push({
        id: localId(),
        role: 'agent',
        kind: 'card',
        cardType,
        data: { ...data },
        ts: new Date().toISOString(),
      })
    },
    /** 同 key 卡片原地更新，避免重复堆叠 */
    upsertCard(cardType, data, keyFn) {
      const key = keyFn(data)
      const exist = this.messages.find((m) => m.cardType === cardType && keyFn(m.data) === key)
      if (exist) {
        exist.data = { ...data, ...(exist.data.__expired ? { __expired: true } : {}) }
      } else {
        this.pushCard(cardType, data)
      }
      this.scrollToBottom()
    },
    /** 新版卡片到达时，把旧卡片置为失效（禁止重复提交） */
    staleCards(cardType) {
      this.messages.forEach((m) => {
        if (m.cardType === cardType) m.data = { ...m.data, __stale: true }
      })
    },

    scrollToBottom() {
      requestAnimationFrame(() => {
        const el = document.querySelector('.msg-scroll')
        if (el) el.scrollTop = el.scrollHeight
      })
    },

    // ---------- 缓存（刷新不丢消息；9.6 resume 的本地兜底） ----------
    persistCache() {
      if (!this.sessionId) return
      try {
        const slim = this.messages.slice(-60).map((m) => ({ ...m, streaming: false }))
        sessionStorage.setItem(cacheKey(this.sessionId), JSON.stringify(slim))
      } catch {
        /* 存储超限忽略 */
      }
    },
    restoreCache() {
      try {
        const raw = sessionStorage.getItem(cacheKey(this.sessionId))
        this.messages = raw ? JSON.parse(raw) : []
      } catch {
        this.messages = []
      }
    },
  },
})
