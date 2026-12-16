<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { fetchAdminSessions, fetchTimeline, fetchAdminStats } from '@/api/admin'
import { STAGES } from '@/stores/session'
import { useAuthStore } from '@/stores/auth'
import { WS_BASE } from '@/config/base'

const router = useRouter()
const route = useRoute()
const auth = useAuthStore()

const stats = ref(null)
const sessions = ref([])
const total = ref(0)
const page = ref(1)
const size = 10
const loading = ref(false)
const tab = ref(route.query.tab === 'archived' ? 'archived' : 'active') // active | archived，刷新后保持

const drawer = reactive({ open: false, session: null, items: [], filter: '', loading: false })
const lastTimelineId = ref(0)

let pollTimer = null
let ws = null
let closed = false
let reconnectTimer = null
let refreshAt = 0

const stageText = (key) => STAGES.find((s) => s.key === key)?.name || key || '—'
const stageIdx = (key) => STAGES.find((s) => s.key === key)?.stage || 0

const distribution = computed(() => {
  const dist = stats.value?.stage_distribution || {}
  const rows = STAGES.map((s) => ({ key: s.key, name: s.name, count: dist[s.key] || 0 }))
  const max = Math.max(1, ...rows.map((r) => r.count))
  return rows.map((r) => ({ ...r, pct: Math.round((r.count / max) * 100) }))
})

const eventIcon = (type = '') => {
  if (type.startsWith('llm')) return '🧠'
  if (type.startsWith('tool')) return '🛠'
  if (type.startsWith('ocr')) return '👁'
  if (type.startsWith('stage')) return '🚦'
  if (type.startsWith('handoff')) return '🙋'
  if (/quote|underwriting|order|payment|policy|trade/.test(type)) return '💰'
  if (type.startsWith('error')) return '⚠️'
  return '•'
}

const fmt = (ts) => (ts ? new Date(ts).toLocaleString('zh-CN', { hour12: false }) : '—')

async function loadStats() {
  try {
    stats.value = await fetchAdminStats()
  } catch {
    /* http 层已提示 */
  }
}

async function loadSessions() {
  loading.value = true
  try {
    const params = { page: page.value, size }
    if (tab.value === 'archived') params.status = 'archived'
    const data = await fetchAdminSessions(params)
    sessions.value = data?.list ?? data?.items ?? []
    total.value = data?.total ?? sessions.value.length
  } catch {
    /* http 层已提示 */
  } finally {
    loading.value = false
  }
}

async function openTimeline(row) {
  drawer.open = true
  drawer.session = row
  drawer.items = []
  drawer.filter = ''
  lastTimelineId.value = 0
  await loadTimeline()
}

async function loadTimeline() {
  if (!drawer.session) return
  drawer.loading = true
  try {
    const params = { limit: 100 }
    if (drawer.filter) params.type = drawer.filter
    const data = await fetchTimeline(drawer.session.id, params)
    const list = data?.items ?? data?.list ?? (Array.isArray(data) ? data : [])
    // 后端已按 _ts_epoch 合并排序（audit 与 message 两表 id 不同源，前端勿重排）
    drawer.items = list.map((e) => ({ ...e, ts: e.ts || e.created_at }))
    lastTimelineId.value = list.length ? Math.max(...list.map((e) => e.id || 0)) : 0
  } catch {
    /* http 层已提示 */
  } finally {
    drawer.loading = false
  }
}

function switchTab(next) {
  // el-radio-group 的 v-model 已先把 tab 改成 next，这里不能再用 tab===next 早退，
  // 否则切到"已归档"时不会重新拉数据，列表仍停在活跃会话上。
  tab.value = next
  page.value = 1
  sessions.value = []
  loadSessions()
  // 把页签写进 URL：F5 / 分享链接后仍停在当前页签，而不是回落到活跃会话
  router.replace({ query: { ...route.query, tab: next } })
}

function connectWs() {
  if (!auth.token) return
  const url = `${WS_BASE}/ws/admin?token=${auth.token}`
  ws = new WebSocket(url)
  ws.onmessage = (ev) => {
    let env
    try {
      env = JSON.parse(ev.data)
    } catch {
      return
    }
    if (env.type === 'stat_update') {
      stats.value = env.data
      return
    }
    if (env.type === 'audit_event') {
      const e = env.data?.event ?? env.data
      if (drawer.open && drawer.session && e?.session_id === drawer.session.id) {
        drawer.items.push({ ...e, ts: e.ts || e.created_at })
      }
      const now = Date.now()
      if (now - refreshAt > 3000) {
        refreshAt = now
        loadSessions()
        loadStats()
      }
    }
  }
  ws.onclose = () => {
    if (!closed) reconnectTimer = setTimeout(connectWs, 3000)
  }
}

onMounted(() => {
  loadStats()
  loadSessions()
  connectWs()
  pollTimer = setInterval(loadSessions, 10000)
})

onBeforeUnmount(() => {
  closed = true
  clearInterval(pollTimer)
  clearTimeout(reconnectTimer)
  ws?.close()
})

const roleName = { agent: '业务员（仅自己名下）', operator: '客服（全量）' }[auth.role] || auth.role
</script>

<template>
  <div class="page">
    <header class="topbar">
      <div class="left">
        <el-button text @click="router.push('/')">← 工作台</el-button>
        <span class="title">运营监控后台</span>
        <el-tag size="small" effect="plain">{{ roleName }}</el-tag>
      </div>
      <div class="right">
        <span v-if="stats?.generated_at" class="ts">更新于 {{ fmt(stats.generated_at) }}</span>
        <el-button size="small" :loading="loading" @click="loadSessions">刷新</el-button>
      </div>
    </header>

    <main class="content">
      <section class="stats">
        <div class="stat">
          <div class="lb">今日会话</div>
          <div class="num">{{ stats?.sessions_today ?? '—' }}</div>
          <div class="sub">活跃 {{ stats?.sessions_active ?? '—' }}</div>
        </div>
        <div class="stat">
          <div class="lb">报价次数</div>
          <div class="num">{{ stats?.events_today?.quote ?? '—' }}</div>
          <div class="sub">刷新 {{ stats?.events_today?.quote_refresh ?? 0 }}</div>
        </div>
        <div class="stat">
          <div class="lb">核保次数</div>
          <div class="num">{{ stats?.events_today?.underwriting ?? '—' }}</div>
        </div>
        <div class="stat">
          <div class="lb">出单数</div>
          <div class="num ok">{{ stats?.events_today?.policy_issued ?? '—' }}</div>
        </div>
        <div class="stat">
          <div class="lb">LLM 调用 / Token</div>
          <div class="num">{{ stats?.llm?.calls ?? '—' }}</div>
          <div class="sub">{{ (stats?.llm?.total_tokens ?? 0).toLocaleString() }} tokens</div>
        </div>
        <div class="stat">
          <div class="lb">估算费用</div>
          <div class="num sm">¥{{ stats?.llm?.estimated_cost ?? 0 }}</div>
        </div>
        <div class="stat">
          <div class="lb">OCR 次数</div>
          <div class="num">{{ stats?.ocr?.total ?? 0 }}</div>
          <div class="sub">
            成功率 {{ stats?.ocr?.success_rate != null ? Math.round(stats.ocr.success_rate * 100) + '%' : '—' }}
          </div>
        </div>
      </section>

      <section class="dist">
        <div class="sec-title">阶段分布</div>
        <div class="bars">
          <div v-for="r in distribution" :key="r.key" class="bar-row">
            <span class="bn">{{ r.name }}</span>
            <div class="track"><div class="fill" :style="{ width: r.pct + '%' }" /></div>
            <span class="bc">{{ r.count }}</span>
          </div>
        </div>
      </section>

      <section class="list">
        <div class="sec-title">
          <el-radio-group v-model="tab" size="small" @change="switchTab">
            <el-radio-button label="active">活跃会话</el-radio-button>
            <el-radio-button label="archived">查看已归档会话</el-radio-button>
          </el-radio-group>
          <span class="cnt">共 {{ total }} 个</span>
          <span class="tip">{{ tab === 'archived' ? '归档会话不在客服待接管队列中，仅此处可查' : '实时刷新，最新活动排在最前' }}</span>
        </div>
        <el-table
          v-loading="loading"
          :data="sessions"
          size="small"
          class="tbl"
          row-key="id"
          @row-click="openTimeline"
        >
          <el-table-column label="会话" width="150">
            <template #default="{ row }">
              <code>{{ row.id }}</code>
              <el-tag v-if="row.status === 'archived'" size="small" type="info" effect="plain" class="arc">已归档</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="车牌" width="110">
            <template #default="{ row }">{{ row.plate || '—' }}</template>
          </el-table-column>
          <el-table-column prop="username" label="用户" width="100" />
          <el-table-column label="阶段" width="130">
            <template #default="{ row }">
              <el-tag size="small" effect="plain" :type="row.stage === 'policy' ? 'success' : 'primary'">
                {{ stageIdx(row.stage) }} · {{ stageText(row.stage) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="消息" width="70">
            <template #default="{ row }">{{ row.msg_count ?? 0 }}</template>
          </el-table-column>
          <el-table-column label="批量" width="70">
            <template #default="{ row }">
              <el-tag v-if="row.is_batch" size="small" type="warning" effect="plain">批量</el-tag>
              <span v-else>—</span>
            </template>
          </el-table-column>
          <el-table-column label="最后活动" min-width="170">
            <template #default="{ row }">{{ fmt(row.updated_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="100" fixed="right">
            <template #default="{ row }">
              <el-button
                v-if="row.status === 'archived'"
                size="small"
                text
                type="info"
                @click.stop="openTimeline(row)"
              >
                查看记录
              </el-button>
              <el-button
                v-else
                size="small"
                text
                type="primary"
                @click.stop="router.push(`/chat/${row.id}`)"
              >
                进会话
              </el-button>
            </template>
          </el-table-column>
        </el-table>

        <el-pagination
          v-model:current-page="page"
          class="pager"
          layout="prev, pager, next, total"
          :page-size="size"
          :total="total"
          @current-change="loadSessions"
        />
      </section>
    </main>

    <el-drawer v-model="drawer.open" size="48%" class="drawer" title="会话审计时间线">
      <template #header>
        <div class="d-head">
          <span>会话审计时间线</span>
          <code>{{ drawer.session?.id }}</code>
          <el-select v-model="drawer.filter" size="small" style="width: 140px" @change="loadTimeline">
            <el-option label="全部事件" value="" />
            <el-option label="LLM" value="llm" />
            <el-option label="工具调用" value="tool" />
            <el-option label="OCR" value="ocr" />
            <el-option label="阶段迁移" value="stage" />
            <el-option label="交易" value="trade" />
            <el-option label="转人工" value="handoff" />
          </el-select>
        </div>
      </template>

      <div v-loading="drawer.loading" class="timeline">
        <div v-if="!drawer.items.length" class="empty">暂无审计事件</div>
        <div v-for="e in drawer.items" :key="e.id" class="tl-item">
          <span class="ic">{{ eventIcon(e.event_type) }}</span>
          <div class="tl-main">
            <div class="tl-top">
              <span class="tp">{{ e.event_type }}</span>
              <span class="ac">{{ e.actor }}</span>
              <span class="tt">{{ fmt(e.ts) }}</span>
            </div>
            <div class="tl-sum">{{ e.summary }}</div>
          </div>
        </div>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.page {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  color: #dfe8ff;
  background:
    radial-gradient(ellipse at 80% 0%, rgba(64, 118, 255, 0.14), transparent 55%),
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
.left,
.right {
  display: flex;
  align-items: center;
  gap: 10px;
}
.title {
  font-size: 16px;
  font-weight: 600;
  letter-spacing: 1px;
}
.ts {
  font-size: 12px;
  color: rgba(200, 216, 244, 0.9);
}
.content {
  flex: 1;
  padding: 18px 20px 28px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.stats {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 12px;
}
.stat {
  padding: 14px 16px;
  border-radius: 12px;
  background: rgba(18, 28, 48, 0.55);
  border: 1px solid rgba(255, 255, 255, 0.1);
}
.stat .lb {
  font-size: 12px;
  color: rgba(205, 220, 245, 0.92);
}
.stat .num {
  margin-top: 6px;
  font-size: 26px;
  font-weight: 700;
  color: #9dbcff;
}
.stat .num.ok {
  color: #8ee07a;
}
.stat .num.sm {
  font-size: 20px;
}
.stat .sub {
  margin-top: 2px;
  font-size: 12px;
  color: rgba(196, 212, 240, 0.85);
}
.dist,
.list {
  padding: 14px 16px;
  border-radius: 12px;
  background: rgba(18, 28, 48, 0.45);
  border: 1px solid rgba(255, 255, 255, 0.1);
}
.sec-title {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
  font-size: 13px;
  color: rgba(190, 208, 240, 0.85);
}
.sec-title .cnt {
  font-size: 12px;
  color: rgba(196, 212, 240, 0.85);
}
.tip {
  font-size: 12px;
  color: rgba(180, 200, 235, 0.7);
}
.arc {
  margin-left: 6px;
}
.bars {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 8px 22px;
}
.bar-row {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 12px;
}
.bn {
  width: 110px;
  color: rgba(210, 224, 246, 0.92);
}
.track {
  flex: 1;
  height: 6px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.08);
  overflow: hidden;
}
.fill {
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, #4d8dff, #8ab4ff);
}
.bc {
  width: 26px;
  text-align: right;
  color: #9dbcff;
}
.tbl {
  --el-table-bg-color: transparent;
  --el-table-tr-bg-color: transparent;
  --el-table-header-bg-color: rgba(255, 255, 255, 0.04);
  --el-table-border-color: rgba(255, 255, 255, 0.08);
  --el-table-text-color: #dfe8ff;
  --el-table-header-text-color: rgba(210, 224, 246, 0.92);
  border-radius: 10px;
  overflow: hidden;
}
.tbl :deep(.el-table__row) {
  cursor: pointer;
}
.pager {
  margin-top: 12px;
  justify-content: flex-end;
}
.d-head {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 15px;
  font-weight: 600;
  color: #eaf1ff;
}
.d-head code {
  font-size: 12px;
  color: rgba(205, 220, 245, 0.9);
}
.timeline {
  min-height: 200px;
}
.empty {
  padding: 30px;
  text-align: center;
  font-size: 13px;
  color: rgba(198, 214, 242, 0.85);
}
.tl-item {
  display: flex;
  gap: 10px;
  padding: 10px 2px;
  border-bottom: 1px dashed rgba(255, 255, 255, 0.08);
}
.tl-item .ic {
  font-size: 15px;
  line-height: 1.4;
}
.tl-main {
  flex: 1;
  min-width: 0;
}
.tl-top {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 12px;
}
.tp {
  color: #9dbcff;
  font-family: ui-monospace, Consolas, monospace;
}
.ac {
  color: rgba(214, 228, 248, 0.92);
}
.tt {
  margin-left: auto;
  color: rgba(206, 222, 248, 0.92);
}
.tl-sum {
  margin-top: 3px;
  font-size: 13px;
  line-height: 1.6;
  color: rgba(226, 236, 252, 0.95);
  word-break: break-all;
}
</style>

<!-- 抽屉会被 teleport 到 body，scoped 样式够不到，必须用全局选择器统一深色皮肤 -->
<style>
.el-drawer.drawer {
  background: #0b1424 !important;
  box-shadow: -14px 0 44px rgba(0, 0, 0, 0.6);
}
.el-drawer.drawer .el-drawer__header {
  margin-bottom: 0;
  padding: 14px 20px;
  color: #eaf1ff;
  border-bottom: 1px solid rgba(255, 255, 255, 0.12);
}
.el-drawer.drawer .el-drawer__body {
  padding: 12px 20px 20px;
  color: #dfe8ff;
}
.el-drawer.drawer .el-drawer__close-btn {
  color: #cddcf5;
}
.el-drawer.drawer .el-select__wrapper {
  background: rgba(255, 255, 255, 0.06);
  box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.14) inset;
}
.el-drawer.drawer .el-select__placeholder,
.el-drawer.drawer .el-select__selected-item {
  color: #dfe8ff;
}
</style>
