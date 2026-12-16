<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { fetchHandoffQueue, handoffReply, closeHandoff, handoffPresence, handoffLeave } from '@/api/handoff'
import { fetchSessionMessages } from '@/api/sessions'
import { STAGES } from '@/stores/session'
import { useAuthStore } from '@/stores/auth'
import { WS_BASE } from '@/config/base'

const router = useRouter()
const auth = useAuthStore()
const queue = ref([])
const active = ref(null)
const messages = ref([])
const draft = ref('')
const sending = ref(false)
const loadError = ref('')
let timer = null
let adminWs = null
let disposed = false
const wsState = ref('off')
const lastSync = ref('')
const presence = ref('')   // online | offline | ''
const takenBy = ref('')
const scroll = ref(null)
const atBottom = ref(true)
const pendingCount = ref(0)

/** 滚动到底：新消息必须自动进入视野，否则客服会以为“收不到” */
async function scrollBottom(force = false) {
  await nextTick()
  const w = scroll.value?.wrapRef
  if (!w) return
  if (force || atBottom.value) {
    w.scrollTop = w.scrollHeight
    pendingCount.value = 0
  } else {
    pendingCount.value += 1
  }
}
function onScroll() {
  const w = scroll.value?.wrapRef
  if (!w) return
  atBottom.value = w.scrollHeight - w.scrollTop - w.clientHeight < 48
  if (atBottom.value) pendingCount.value = 0
}
watch(() => messages.value.length, (n, o) => {
  if (n > o) scrollBottom()
  else scrollBottom(true)
})

const hoffId = (it) => it.id ?? it.handoff_id ?? it.session_id
const plateOf = (it) => it.plate || it.title || it.session?.plate || it.session_id || '未知车辆'
const stageText = (key) => STAGES.find((s) => s.key === key)?.name || key || '—'

const unread = ref({})   // session_id -> 未读条数（非当前会话）
const seenTs = {}        // session_id -> 上次见过的最后一条用户消息时间

/** 非当前会话有新用户消息时打红点：否则客服会以为“收不到” */
function markUnread(list) {
  for (const it of list) {
    const sid = it.session_id
    const ts = it.last_user_message?.created_at
    if (!sid || !ts) continue
    if (seenTs[sid] && seenTs[sid] !== ts && sid !== active.value?.session_id) {
      unread.value = { ...unread.value, [sid]: (unread.value[sid] || 0) + 1 }
    }
    seenTs[sid] = ts
  }
}

async function loadQueue() {
  try {
    const data = await fetchHandoffQueue()
    const next = data?.list ?? data?.items ?? []
    markUnread(next)
    // 内容没变就不替换数组，避免整列重渲染闪烁
    if (JSON.stringify(next) !== JSON.stringify(queue.value)) queue.value = next
    if (!active.value && queue.value.length) select(queue.value[0])
    if (active.value && !queue.value.some((q) => hoffId(q) === active.value.id)) {
      active.value = null
      messages.value = []
    }
  } catch {
    /* http 层已提示 */
  }
}

// 5 秒心跳：把自己标记为“正在接管”，用户端据此看到「客服已接管」
async function beat() {
  if (!active.value) return
  try {
    const res = await handoffPresence(active.value.id)
    const data = res?.data || res || {}
    presence.value = 'online'
    takenBy.value = data.operator || auth.user?.username || 'op01'
    if (data.status === 'active') active.value = { ...active.value, status: 'active' }
  } catch {
    presence.value = 'offline'
  }
}

// 离开当前会话（切会话 / 关闭接管 / 离开页面）立即撤销接管状态
async function leave() {
  if (!active.value) return
  const id = active.value.id
  presence.value = ''
  takenBy.value = ''
  try { await handoffLeave(id) } catch { /* 忽略 */ }
}

async function select(it) {
  if (active.value && active.value.id !== hoffId(it)) await leave()
  active.value = { ...it, id: hoffId(it) }
  if (unread.value[it.session_id]) {
    const m = { ...unread.value }
    delete m[it.session_id]
    unread.value = m
  }
  loadError.value = ''
  // 先认领再读消息：待接管的会话在客服认领前不开放全文，顺序反了会 40301
  await beat()
  try {
    const data = await fetchSessionMessages(it.session_id, { limit: 100 })
    const list = Array.isArray(data) ? data : (data?.messages ?? data?.items ?? [])
    const mapped = list
      .map((m) => ({
        id: m.id,
        role: m.role === 'human' || m.role === 'operator'
          ? 'human'
          : (m.role === 'assistant' && (typeof m.meta === 'string' ? (() => { try { return JSON.parse(m.meta || '{}').via } catch { return '' } })() : (m.meta || {}).via) === 'handoff')
            ? 'human'
            : m.role,
        text: m.content,
        ts: m.created_at,
      }))
      .filter((m) => m.text && String(m.text).trim())
    // 只在消息集合真正变化时替换，杜绝轮询刷新闪烁
    const sig = mapped.map((m) => m.id).join(',')
    if (sig !== messages.value.map((m) => m.id).join(',')) messages.value = mapped
    lastSync.value = new Date().toLocaleTimeString()
  } catch (e) {
    loadError.value = e?.code === 40301 ? '该会话尚未被接管，无法查看全文' : '会话记录加载失败'
  }
}

async function send() {
  const text = draft.value.trim()
  if (!text || !active.value) return
  sending.value = true
  try {
    await handoffReply(active.value.id, text)
    messages.value.push({ id: `local-${Date.now()}`, role: 'human', text, ts: new Date().toISOString() })
    draft.value = ''
    beat()
  } catch {
    /* http 层已提示 */
  } finally {
    sending.value = false
  }
}

async function close() {
  if (!active.value) return
  const okClose = await ElMessageBox.confirm('结束接管后会话将归还智能体，确定？', '关闭接管', {
    type: 'warning',
  }).then(() => true).catch(() => false)
  if (!okClose) return
  try {
    await leave()
    await closeHandoff(active.value.id)
    ElMessage.success('已关闭接管')
    active.value = null
    messages.value = []
    loadQueue()
  } catch {
    /* http 层已提示 */
  }
}

const whoLabel = (role) => ({ user: '用户', agent: '智能体', assistant: '智能体', human: '客服（我）' })[role] || role

/** 实时接收：订阅 /ws/admin 审计流，用户消息到达立即刷新队列与当前会话 */
function connectAdminWs() {
  try {
    wsState.value = 'connecting'
    adminWs = new WebSocket(`${WS_BASE.replace(/\/$/, '')}/ws/admin?token=${encodeURIComponent(auth.token)}`)
    adminWs.onopen = () => { wsState.value = 'on' }
    adminWs.onmessage = (e) => {
      let env = null
      try { env = JSON.parse(e.data) } catch { return }
      if (env?.type !== 'audit_event') return
      const ev = env.data || {}
      if (ev.event_type === 'user_message') {
        loadQueue()
        if (active.value && ev.session_id === active.value.session_id) select(active.value)
      } else if (ev.event_type === 'handoff_triggered' || ev.event_type === 'handoff_closed') {
        loadQueue()
      }
    }
    adminWs.onclose = () => {
      wsState.value = 'off'
      if (!disposed) setTimeout(connectAdminWs, 4000) // 断线重连，5s 轮询仍作兜底
    }
  } catch { /* 轮询兜底 */ }
}

onMounted(() => {
  loadQueue()
  // 5s 轮询兜底：即使 /ws/admin 断线（休眠/代理/扩展拦截），面板消息也能刷新
  timer = setInterval(() => {
    loadQueue()
    if (active.value) {
      select(active.value)
      beat()
    }
  }, 5000)
  connectAdminWs()
})
onBeforeUnmount(() => {
  disposed = true
  leave()
  clearInterval(timer)
  try { adminWs?.close() } catch { /* 忽略 */ }
})
</script>

<template>
  <div class="page">
    <header class="topbar">
      <div class="left">
        <el-button text @click="router.push('/')">← 工作台</el-button>
        <span class="title">人工接管平台</span>
        <el-tag size="small" type="warning" effect="plain">客服视角</el-tag>
      </div>
      <el-tag size="small" effect="plain">待接管 {{ queue.length }}</el-tag>
    </header>

    <div v-if="auth.role !== 'operator'" style="padding:8px 22px;color:#f0a868;background:rgba(240,168,104,.12)">
      当前登录角色是 {{ auth.role || '未知' }}，不是客服。同一浏览器同地址的多个标签共享登录态——请在无痕窗口或另一个浏览器里登录 op01。
    </div>
    <div class="body">
      <aside class="queue">
        <div class="q-head">待接管队列</div>
        <el-scrollbar>
          <div v-if="!queue.length" class="empty">暂无待接管会话</div>
          <div
            v-for="it in queue"
            :key="hoffId(it)"
            class="q-item"
            :class="{ on: active?.id === hoffId(it) }"
            @click="select(it)"
          >
            <div class="row1">
              <span class="plate">{{ plateOf(it) }}</span>
              <span v-if="unread[it.session_id]" class="unread">{{ unread[it.session_id] }} 条新消息</span>
              <el-tag
                size="small"
                :type="it.status === 'active' ? 'success' : 'warning'"
                effect="plain"
              >
                {{ it.status === 'active' ? '接管中' : '待接管' }}
              </el-tag>
            </div>
            <div class="row2">
              <span>{{ it.reason_text || it.last_user_message?.content || it.context_summary || '用户请求人工协助' }}</span>
            </div>
            <div class="row3">
              {{ it.created_at }} · {{ stageText(it.stage) }}
              <span v-if="it.status === 'active'" class="pd" :class="{ on: it.presence?.online }">
                · {{ it.presence?.online ? '客服在线' : '客服暂时离开' }}
              </span>
            </div>
          </div>
        </el-scrollbar>
      </aside>

      <main class="chat">
        <div v-if="!active" class="placeholder">选择左侧会话开始接管</div>
        <template v-else>
          <div class="chat-head">
            <div>
              <span class="plate">{{ plateOf(active) }}</span>
              <span class="sid">会话 {{ active.session_id }}</span>
              <span class="sid">· {{ wsState === 'on' ? '实时已连接' : '实时离线（5s轮询兜底）' }} · 同步 {{ lastSync || '-' }}</span>
              <span v-if="presence === 'online'" class="pres on">值守中{{ takenBy ? ' · ' + takenBy : '' }}</span>
              <span v-else-if="presence === 'offline'" class="pres off">状态同步失败，重试中</span>
            </div>
            <div class="ops">
              <el-button size="small" @click="router.push(`/chat/${active.session_id}`)">查看会话</el-button>
              <el-button size="small" type="danger" plain @click="close">关闭接管</el-button>
            </div>
          </div>

          <el-scrollbar ref="scroll" class="msgs" @scroll="onScroll">
            <div v-if="loadError" class="empty">{{ loadError }}</div>
            <div v-for="m in messages" :key="m.id" class="msg" :class="m.role">
              <div class="who">{{ whoLabel(m.role) }}</div>
              <div class="bubble">{{ m.text }}</div>
            </div>
            <div v-if="!messages.length && !loadError" class="empty">暂无消息</div>
          </el-scrollbar>
          <div v-if="pendingCount" class="jump" @click="scrollBottom(true)">↓ {{ pendingCount }} 条新消息，点击查看</div>

          <div class="composer">
            <el-input
              v-model="draft"
              type="textarea"
              :rows="2"
              resize="none"
              placeholder="以客服身份回复用户，Enter 发送"
              @keydown.enter.exact.prevent="send"
            />
            <el-button type="primary" :loading="sending" :disabled="!draft.trim()" @click="send">
              发送
            </el-button>
          </div>
        </template>
      </main>
    </div>
  </div>
</template>

<style scoped>
.page {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  color: #dfe8ff;
  background:
    radial-gradient(ellipse at 15% 0%, rgba(64, 118, 255, 0.14), transparent 55%),
    linear-gradient(160deg, #060b16, #0c1730 60%, #060b16);
}
.topbar {
  height: 56px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 20px;
  background: rgba(13, 22, 40, 0.6);
  border-bottom: 1px solid rgba(255, 255, 255, 0.12);
  backdrop-filter: blur(16px);
}
.left {
  display: flex;
  align-items: center;
  gap: 10px;
}
.title {
  font-size: 16px;
  font-weight: 600;
  letter-spacing: 1px;
}
.body {
  flex: 1;
  min-height: 0;
  display: flex;
  gap: 16px;
  padding: 16px;
}
.queue {
  width: 300px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  border-radius: 14px;
  background: rgba(18, 28, 48, 0.55);
  border: 1px solid rgba(255, 255, 255, 0.1);
}
.q-head {
  padding: 12px 14px;
  font-size: 13px;
  color: rgba(205, 220, 245, 0.95);
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
}
.queue :deep(.el-scrollbar) {
  flex: 1;
}
.q-item {
  padding: 12px 14px;
  cursor: pointer;
  border-bottom: 1px solid rgba(255, 255, 255, 0.06);
}
.q-item:hover,
.q-item.on {
  background: rgba(77, 141, 255, 0.14);
}
.row1 {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.plate {
  font-size: 15px;
  font-weight: 600;
}
.row2 {
  margin-top: 4px;
  font-size: 13px;
  color: rgba(208, 222, 245, 0.92);
}
.row3 {
  margin-top: 4px;
  font-size: 12px;
  color: rgba(190, 208, 238, 0.8);
}
.chat {
  position: relative;
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  border-radius: 14px;
  background: rgba(18, 28, 48, 0.45);
  border: 1px solid rgba(255, 255, 255, 0.1);
}
.placeholder,
.empty {
  padding: 24px;
  text-align: center;
  font-size: 13px;
  color: rgba(198, 214, 242, 0.85);
}
.chat-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
}
.sid {
  margin-left: 10px;
  font-size: 12px;
  color: rgba(198, 214, 242, 0.88);
}
.msgs {
  flex: 1;
  min-height: 0;
  padding: 16px;
  position: relative;
}
.unread {
  margin-left: 8px;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 11px;
  color: #3d1a00;
  background: #ffb703;
}
.jump {
  position: absolute;
  left: 50%;
  bottom: 86px;
  transform: translateX(-50%);
  z-index: 5;
  padding: 5px 14px;
  border-radius: 999px;
  font-size: 12px;
  cursor: pointer;
  color: #0b1f38;
  background: #7ee2a8;
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.35);
}
.msg {
  margin-bottom: 14px;
  max-width: 76%;
}
/* 客服视角：用户消息在左、客服自己(human)在右 */
.msg.human {
  margin-left: auto;
  text-align: right;
}
.who {
  font-size: 12px;
  color: rgba(196, 212, 240, 0.85);
  margin-bottom: 4px;
}
.bubble {
  display: inline-block;
  padding: 9px 13px;
  border-radius: 12px;
  font-size: 14px;
  line-height: 1.6;
  text-align: left;
  white-space: pre-wrap;
  background: rgba(255, 255, 255, 0.06);
  border: 1px solid rgba(255, 255, 255, 0.08);
  color: #f2f7ff;
}
.msg.user .bubble {
  background: rgba(77, 141, 255, 0.22);
  border-color: rgba(109, 161, 255, 0.4);
}
.msg.human .bubble {
  background: rgba(230, 162, 60, 0.16);
  border-color: rgba(230, 162, 60, 0.4);
}
.composer {
  display: flex;
  gap: 10px;
  padding: 12px 16px;
  border-top: 1px solid rgba(255, 255, 255, 0.08);
}
.composer .el-button {
  align-self: flex-end;
}
.pres {
  margin-left: 10px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
}
.pres.on {
  color: #0c2b17;
  background: #7ee2a8;
}
.pres.off {
  color: #ffd9a8;
  background: rgba(255, 94, 94, 0.18);
}
.pd.on {
  color: #7ee2a8;
}
.pd {
  color: #f0b26a;
}
:deep(.el-textarea__inner) {
  background: rgba(255, 255, 255, 0.06);
  color: #eef4ff;
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.12);
}
</style>
