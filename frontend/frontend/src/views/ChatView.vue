<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessageBox } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { useSessionStore, STAGES, stageName } from '@/stores/session'
import { useChatStore } from '@/stores/chat'
import { WS_STATUS } from '@/ws/wsClient'
import SessionList from '@/components/SessionList.vue'
import MessageList from '@/components/chat/MessageList.vue'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const sessions = useSessionStore()
const chat = useChatStore()

const roleNames = { user: '用户', agent: '业务员', operator: '客服' }

const sessionId = computed(() => {
  const id = route.params.sessionId
  // 后端 session_id 为字符串（如 88a28c17fc23），不能转 Number（会变 NaN）
  return id == null || id === '' ? null : String(id)
})

const statusText = {
  [WS_STATUS.IDLE]: '未连接',
  [WS_STATUS.CONNECTING]: '连接中',
  [WS_STATUS.OPEN]: '已连接',
  [WS_STATUS.RECONNECTING]: '重连中',
  [WS_STATUS.CLOSED]: '已断开',
}
const statusTagType = computed(() => {
  if (chat.wsStatus === WS_STATUS.OPEN) return 'success'
  if (chat.wsStatus === WS_STATUS.RECONNECTING || chat.wsStatus === WS_STATUS.CONNECTING)
    return 'warning'
  return 'info'
})

// 支付页回跳：携带 paid=orderId，WS 就绪后补发 confirm_payment_done
const pendingPaid = ref(null)
watch(
  () => route.query.paid,
  (v) => (pendingPaid.value = v ? String(v) : null),
  { immediate: true },
)
watch(
  () => chat.wsStatus,
  (s) => {
    if (s === WS_STATUS.OPEN && pendingPaid.value) {
      chat.sendAction('confirm_payment_done', { order_id: pendingPaid.value })
      pendingPaid.value = null
      router.replace({ path: route.path })
    }
  },
)

// 第二车牌开新会话：后端 session_redirect → 自动切到新会话
watch(
  () => chat.redirectSession,
  (id) => {
    if (!id) return
    chat.redirectSession = null
    if (String(id) !== String(sessionId.value)) router.push(`/chat/${id}`)
  },
)

watch(
  sessionId,
  (id) => {
    if (id == null) {
      chat.detach()
      return
    }
    sessions.setCurrent(id)
    chat.attach(id, auth.token)
  },
  { immediate: true },
)

// 人工接管状态：5 秒一次确认客服是否在线（进来=已接管，离开=暂时离开）
let presenceTimer = null
function stopPresenceTimer() {
  if (presenceTimer) clearInterval(presenceTimer)
  presenceTimer = null
}
watch(
  () => chat.paused,
  (p) => {
    stopPresenceTimer()
    if (!p) return
    chat.refreshHandoff()
    presenceTimer = setInterval(() => chat.refreshHandoff(), 5000)
  },
  { immediate: true },
)

const pausedText = computed(() => {
  const h = chat.handoff
  if (h.online) return `🎧 客服已接管（${h.operator || '人工客服'}）：消息直达客服，状态 5 秒自动刷新`
  return '⏳ 客服暂时离开：消息会保留，客服回来即可看到（状态 5 秒自动刷新）'
})

function onQuick(text) {
  if (!canSend.value) return
  chat.sendText(text)
}

onBeforeUnmount(() => {
  stopPresenceTimer()
  chat.detach()
})

sessions.fetchList().catch(() => {})

const draft = ref('')
const isOp = computed(() => auth.role === 'operator')
const canSend = computed(
  () => sessionId.value != null && chat.wsStatus === WS_STATUS.OPEN && !isOp.value,
)

function onSend() {
  const text = draft.value.trim()
  if (!text || !canSend.value) return
  chat.sendText(text)
  draft.value = ''
}

function onNew() {
  sessions
    .create()
    .then((id) => router.push(`/chat/${id}`))
    .catch(() => {})
}

async function onLogout() {
  const ok = await ElMessageBox.confirm('确定退出登录？', '提示', { type: 'warning' }).catch(
    () => false,
  )
  if (!ok) return
  auth.logout()
  router.replace('/login')
}

const currentStage = computed(
  () => chat.stage || sessions.current?.stage || 0,
)
const stepActive = computed(() => Math.max(0, currentStage.value - 1))
</script>

<template>
  <div class="workspace">
    <header class="topbar">
      <div class="left">
        <el-button v-if="auth.role === 'operator'" size="small" text @click="router.push('/handoff')">
          ← 人工接管平台
        </el-button>
        <span class="title">车险出单智能体</span>
        <el-tag v-if="sessionId" size="small" effect="dark">{{ stageName(currentStage) }}</el-tag>
        <el-tag v-if="chat.paused" size="small" type="warning" effect="dark">人工接管中</el-tag>
      </div>
      <div class="right">
        <el-tag :type="statusTagType" size="small" effect="dark" class="ws-tag">
          <span class="dot" :class="chat.wsStatus"></span>{{ statusText[chat.wsStatus] }}
        </el-tag>
        <el-tag effect="dark" type="primary">{{ roleNames[auth.role] || auth.role }}</el-tag>
        <span class="name">{{ auth.user?.username }}</span>
        <el-tag v-if="auth.role === 'user' && auth.user?.agent_id" size="small" effect="plain">
          业务员 {{ auth.user.agent_id }}
        </el-tag>
        <el-button size="small" text @click="onLogout">退出</el-button>
      </div>
    </header>

    <div class="main">
      <SessionList />

      <section class="chat">
        <div class="steps">
          <el-steps :active="stepActive" align-center finish-status="success" size="small">
            <el-step v-for="s in STAGES" :key="s.stage" :title="s.name" />
          </el-steps>
        </div>

        <template v-if="sessionId == null">
          <div class="center">
            <el-empty description="选择左侧会话，或新建一个车险出单会话">
              <el-button type="primary" @click="onNew">新建会话</el-button>
            </el-empty>
          </div>
        </template>

        <template v-else>
          <MessageList :messages="chat.messages" :typing="chat.typing" />

          <div v-if="chat.paused && !isOp" class="paused-bar" :class="{ online: chat.handoff.online }">
            {{ pausedText }}
          </div>

          <div v-if="!isOp && !chat.paused && chat.quickReplies.length" class="quick-row">
            <span class="quick-lb">快捷回答：</span>
            <el-button
              v-for="q in chat.quickReplies"
              :key="q"
              size="small"
              round
              :disabled="!canSend"
              @click="onQuick(q)"
            >
              {{ q }}
            </el-button>
            <span class="quick-tip">也可直接打字</span>
          </div>

          <footer v-if="isOp" class="input-bar op-bar">
            <span>👁 客服旁观模式：本页只读，不能代用户发消息；用户消息请在此查看</span>
            <el-button type="primary" @click="router.push('/handoff')">去人工接管平台回复</el-button>
          </footer>
          <footer v-else class="input-bar">
            <el-input
              v-model="draft"
              type="textarea"
              :rows="2"
              resize="none"
              :placeholder="
                chat.paused
                  ? '人工接管中，消息将转给客服'
                  : canSend
                    ? '说说你的需求，如“三者改200万”。Enter 发送，Shift+Enter 换行'
                    : '连接建立后可以发送消息'
              "
              :disabled="sessionId == null"
              @keydown.enter.exact.prevent="onSend"
            />
            <el-button type="primary" :disabled="!canSend || !draft.trim()" @click="onSend">
              发送
            </el-button>
          </footer>
        </template>
      </section>
    </div>
  </div>
</template>

<style scoped>
.workspace {
  height: 100vh;
  display: flex;
  flex-direction: column;
  background:
    radial-gradient(ellipse at 15% 0%, rgba(64, 118, 255, 0.16), transparent 55%),
    radial-gradient(ellipse at 85% 100%, rgba(255, 94, 94, 0.1), transparent 50%),
    linear-gradient(160deg, #060b16 0%, #0c1730 60%, #060b16 100%);
  color: #dfe8ff;
}
.topbar {
  height: 56px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 20px;
  background: rgba(13, 22, 40, 0.55);
  backdrop-filter: blur(16px) saturate(140%);
  -webkit-backdrop-filter: blur(16px) saturate(140%);
  border-bottom: 1px solid rgba(255, 255, 255, 0.12);
}
.left,
.right {
  display: flex;
  align-items: center;
  gap: 10px;
}
.title {
  font-size: 17px;
  font-weight: 600;
  letter-spacing: 2px;
}
.name {
  font-size: 14px;
}
.ws-tag {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  margin-right: 2px;
  background: #909399;
}
.dot.open {
  background: #67c23a;
  box-shadow: 0 0 6px #67c23a;
}
.dot.reconnecting,
.dot.connecting {
  background: #e6a23c;
  animation: blink 1s infinite;
}
@keyframes blink {
  50% {
    opacity: 0.3;
  }
}
.main {
  flex: 1;
  display: flex;
  min-height: 0;
}
.chat {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.steps {
  padding: 14px 24px 6px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.06);
}
.steps :deep(.el-step__title) {
  font-size: 12px;
  color: rgba(214, 228, 250, 0.92);
}
.steps :deep(.el-step__title.is-process) {
  color: #8ab4ff;
  font-weight: 600;
}
.center {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
}
.center :deep(.el-empty__description p) {
  color: rgba(190, 208, 240, 0.7);
}
.paused-bar {
  flex-shrink: 0;
  padding: 9px 20px;
  font-size: 13px;
  font-weight: 500;
  color: #ffd28a;
  background: rgba(230, 162, 60, 0.16);
  border-top: 1px solid rgba(230, 162, 60, 0.35);
}
.paused-bar.online {
  color: #a8f0c0;
  background: rgba(64, 190, 120, 0.14);
  border-top-color: rgba(64, 190, 120, 0.35);
}
.quick-row {
  flex-shrink: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 10px 20px 0;
}
.quick-lb {
  font-size: 12px;
  color: #a9bede;
}
.quick-tip {
  font-size: 12px;
  color: #8ea4c6;
}
.quick-row :deep(.el-button) {
  background: rgba(77, 141, 255, 0.14);
  border-color: rgba(109, 161, 255, 0.45);
  color: #d9e6ff;
}
.quick-row :deep(.el-button:hover) {
  background: rgba(77, 141, 255, 0.28);
  color: #fff;
}
.input-bar {
  flex-shrink: 0;
  display: flex;
  gap: 10px;
  align-items: flex-end;
  padding: 12px 20px 16px;
  border-top: 1px solid rgba(255, 255, 255, 0.08);
  background: rgba(10, 17, 32, 0.4);
}
.op-bar {
  justify-content: space-between;
  align-items: center;
  color: #c3d2ea;
  font-size: 13px;
}

.input-bar :deep(.el-textarea__inner) {
  background: rgba(255, 255, 255, 0.05);
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.14);
  color: #eef4ff;
  border-radius: 10px;
}
.input-bar :deep(.el-textarea__inner:focus) {
  box-shadow:
    inset 0 0 0 1px rgba(109, 161, 255, 0.9),
    0 0 0 3px rgba(77, 141, 255, 0.15);
}
</style>
