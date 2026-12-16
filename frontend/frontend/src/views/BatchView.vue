<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  downloadBatchTemplate,
  importBatch,
  fetchBatch,
  advanceBatch,
} from '@/api/batch'
import { STAGES } from '@/stores/session'

const router = useRouter()
const batchId = ref(localStorage.getItem('last_batch_id') || '')
const batch = ref(null)
const items = ref([])
const importing = ref(false)
const running = ref('')
let timer = null

const stageText = (key) => STAGES.find((s) => s.key === key)?.name || key || '—'
const stageIndex = (key) => STAGES.find((s) => s.key === key)?.stage || 0
const statusText = { imported: '已导入', active: '进行中', running: '进行中', done: '已完成' }

const summary = computed(() => {
  const done = items.value.filter((i) => i.policy_no).length
  return { total: items.value.length, done }
})

async function load() {
  if (!batchId.value) return
  try {
    const data = await fetchBatch(batchId.value)
    batch.value = data?.batch ?? null
    items.value = data?.items ?? []
  } catch {
    /* http 层已提示 */
  }
}

async function onFile(file) {
  if (!file?.raw) return
  importing.value = true
  try {
    const data = await importBatch(file.raw)
    const id = data?.batch_id ?? data?.batch?.id ?? data?.id
    if (!id) {
      ElMessage.error('导入成功但未返回批次号')
      return
    }
    batchId.value = id
    localStorage.setItem('last_batch_id', id)
    items.value = data?.items ?? []
    if (!items.value.length) await load()
    const bad = data?.row_errors?.length
    ElMessage.success(`导入成功：批次 ${id}，共 ${data?.total ?? items.value.length} 辆`)
    if (bad) ElMessage.warning(`${bad} 行数据无效，已跳过`)
  } catch {
    /* http 层已提示 */
  } finally {
    importing.value = false
  }
}

async function downloadTemplate() {
  try {
    const blob = await downloadBatchTemplate()
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = '批量出单导入模板.xlsx'
    a.click()
    URL.revokeObjectURL(url)
  } catch {
    ElMessage.error('模板下载失败')
  }
}

async function run(kind) {
  if (!batchId.value || running.value) return
  const tips = {
    plan: ['批量确认方案', '将对批次内所有已就绪车辆确认推荐方案，继续？'],
    quote: ['批量报价', '将对批次内所有已就绪车辆发起报价，可能耗时较久，继续？'],
    underwrite: ['批量核保', '将对批次内所有已报价车辆提交核保，继续？'],
  }
  const [title, msg] = tips[kind]
  await ElMessageBox.confirm(msg, title, { type: 'warning' }).catch(() => null)
  running.value = kind
  try {
    // C 域 advance 支持 confirm_plan | quote | underwrite 三种动作
    await advanceBatch(batchId.value, kind === 'plan' ? 'confirm_plan' : kind)
    ElMessage.success(`${title}已提交`)
    await load()
  } catch {
    /* http 层已提示 */
  } finally {
    running.value = ''
  }
}

onMounted(() => {
  load()
  timer = setInterval(load, 5000)
})
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <div class="page">
    <header class="topbar">
      <div class="left">
        <el-button text @click="router.push('/')">← 工作台</el-button>
        <span class="title">业务员批量出单</span>
        <el-tag v-if="batchId" size="small" type="primary" effect="plain">批次 {{ batchId }}</el-tag>
      </div>
      <div class="right">
        <el-button size="small" @click="downloadTemplate">下载模板</el-button>
        <el-upload
          :auto-upload="false"
          :show-file-list="false"
          accept=".xlsx,.xls"
          :on-change="onFile"
        >
          <el-button size="small" type="primary" :loading="importing">导入 Excel</el-button>
        </el-upload>
      </div>
    </header>

    <main class="content">
      <div v-if="!batchId" class="hint-card">
        <div class="ic">📄</div>
        <h3>导入车辆清单开始批量出单</h3>
        <p>先下载模板，按「车牌号 / 车主姓名 / 证件号」填写后导入；缺项的行会标记为无效，不影响其他行。</p>
        <div class="cols">
          <span>车牌号*</span><span>车架号</span><span>车主姓名*</span><span>车主证件号*</span>
          <span>手机号</span><span>使用性质</span><span>品牌型号</span><span>方案口语</span>
          <span>意向保司</span><span>期望起保日</span>
        </div>
      </div>

      <template v-else>
        <div class="cards">
          <div class="stat">
            <div class="lb">批次车辆</div>
            <div class="num">{{ summary.total }}</div>
          </div>
          <div class="stat">
            <div class="lb">已出单</div>
            <div class="num ok">{{ summary.done }}</div>
          </div>
          <div class="stat">
            <div class="lb">批次状态</div>
            <div class="num sm">{{ statusText[batch?.status] || batch?.status || '—' }}</div>
          </div>
        </div>

        <div class="actions">
          <el-button :loading="running === 'plan'" :disabled="!!running" @click="run('plan')">
            批量确认方案
          </el-button>
          <el-button :loading="running === 'quote'" :disabled="!!running" @click="run('quote')">
            批量报价
          </el-button>
          <el-button
            type="primary"
            :loading="running === 'underwrite'"
            :disabled="!!running"
            @click="run('underwrite')"
          >
            批量核保
          </el-button>
          <span class="refresh">每 5 秒自动刷新</span>
        </div>

        <el-table :data="items" size="small" class="tbl" row-key="session_id">
          <el-table-column label="车牌" width="110">
            <template #default="{ row }">
              <b>{{ row.plate || '—' }}</b>
            </template>
          </el-table-column>
          <el-table-column label="当前阶段" width="130">
            <template #default="{ row }">
              <el-tag size="small" effect="plain" :type="row.stage === 'policy' ? 'success' : 'primary'">
                {{ stageText(row.stage) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="进度" width="150">
            <template #default="{ row }">
              <el-progress
                :percentage="Math.round((stageIndex(row.stage) / STAGES.length) * 100)"
                :show-text="false"
                :stroke-width="6"
              />
            </template>
          </el-table-column>
          <el-table-column label="报价" width="100">
            <template #default="{ row }">¥{{ row.quote_total || '—' }}</template>
          </el-table-column>
          <el-table-column label="承保保司" min-width="180" show-overflow-tooltip>
            <template #default="{ row }">{{ row.insurer || '—' }}</template>
          </el-table-column>
          <el-table-column label="核保" width="100">
            <template #default="{ row }">
              <el-tag
                v-if="row.uw_status"
                size="small"
                :type="row.uw_status === 'pass' ? 'success' : row.uw_status === 'reject' ? 'danger' : 'warning'"
              >
                {{ row.uw_status }}
              </el-tag>
              <span v-else>—</span>
            </template>
          </el-table-column>
          <el-table-column label="订单/保单" width="170" show-overflow-tooltip>
            <template #default="{ row }">{{ row.policy_no || row.order_id || '—' }}</template>
          </el-table-column>
          <el-table-column label="状态" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">{{ row.status_text || '—' }}</template>
          </el-table-column>
          <el-table-column label="操作" width="110" fixed="right">
            <template #default="{ row }">
              <el-button size="small" text type="primary" @click="router.push(`/chat/${row.session_id}`)">
                进会话
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </template>
    </main>
  </div>
</template>

<style scoped>
.page {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  color: #dfe8ff;
  background:
    radial-gradient(ellipse at 20% 0%, rgba(64, 118, 255, 0.14), transparent 55%),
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
.content {
  flex: 1;
  padding: 20px;
}
.hint-card {
  max-width: 640px;
  margin: 60px auto;
  padding: 40px;
  text-align: center;
  border-radius: 18px;
  background: rgba(18, 28, 48, 0.5);
  border: 1px solid rgba(255, 255, 255, 0.1);
}
.hint-card .ic {
  font-size: 46px;
}
.hint-card h3 {
  margin: 16px 0 8px;
  font-size: 18px;
}
.hint-card p {
  font-size: 13px;
  line-height: 1.8;
  color: rgba(180, 200, 235, 0.7);
}
.cols {
  margin-top: 18px;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  justify-content: center;
}
.cols span {
  padding: 4px 10px;
  font-size: 12px;
  border-radius: 999px;
  background: rgba(77, 141, 255, 0.14);
  border: 1px solid rgba(109, 161, 255, 0.3);
}
.cards {
  display: flex;
  gap: 14px;
  margin-bottom: 16px;
}
.stat {
  flex: 1;
  padding: 14px 18px;
  border-radius: 12px;
  background: rgba(18, 28, 48, 0.55);
  border: 1px solid rgba(255, 255, 255, 0.1);
}
.stat .lb {
  font-size: 12px;
  color: rgba(170, 192, 228, 0.7);
}
.stat .num {
  margin-top: 6px;
  font-size: 28px;
  font-weight: 700;
  color: #9dbcff;
}
.stat .num.ok {
  color: #8ee07a;
}
.stat .num.sm {
  font-size: 20px;
}
.actions {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
}
.refresh {
  margin-left: auto;
  font-size: 12px;
  color: rgba(200, 216, 244, 0.86);
}
.tbl {
  --el-table-bg-color: transparent;
  --el-table-tr-bg-color: transparent;
  --el-table-header-bg-color: rgba(255, 255, 255, 0.04);
  --el-table-border-color: rgba(255, 255, 255, 0.08);
  --el-table-text-color: #dfe8ff;
  --el-table-header-text-color: rgba(180, 200, 235, 0.8);
  border-radius: 12px;
  overflow: hidden;
  border: 1px solid rgba(255, 255, 255, 0.1);
}
</style>
