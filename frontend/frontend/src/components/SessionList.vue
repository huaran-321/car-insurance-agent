<script setup>
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessageBox } from 'element-plus'
import { Plus, Delete, Check, Close } from '@element-plus/icons-vue'
import { useSessionStore, stageName } from '@/stores/session'

const store = useSessionStore()
const router = useRouter()

/** 多选管理模式 */
const manage = ref(false)
const checked = ref([])
const allChecked = computed(
  () => store.list.length > 0 && checked.value.length === store.list.length,
)
const indeterminate = computed(() => checked.value.length > 0 && !allChecked.value)

function enterManage() {
  manage.value = true
  checked.value = []
}
function exitManage() {
  manage.value = false
  checked.value = []
}
function toggleCheck(id) {
  const i = checked.value.indexOf(id)
  if (i >= 0) checked.value.splice(i, 1)
  else checked.value.push(id)
}
function toggleAll() {
  checked.value = allChecked.value ? [] : store.list.map((it) => it.id)
}

async function onNew() {
  try {
    const id = await store.create()
    router.push(`/chat/${id}`)
  } catch {
    /* 后端未就绪时 http 拦截器已 toast */
  }
}

function onPick(id) {
  if (manage.value) return toggleCheck(id)
  router.push(`/chat/${id}`)
}

async function onDelete(item) {
  const ok = await ElMessageBox.confirm(
    `归档会话「${item.title || item.plate || '未命名'}」？归档后将不再显示在列表中（数据仍保留在数据库）。`,
    '归档会话',
    { type: 'warning' },
  ).catch(() => false)
  if (!ok) return
  const isCurrent = item.id === store.currentId
  await store.remove(item.id).catch(() => {})
  // 归档的是当前会话时离开路由，触发 WS 断开，避免停留在已归档会话
  if (isCurrent) router.replace('/chat')
}

async function onArchiveChecked() {
  if (!checked.value.length) return
  const ok = await ElMessageBox.confirm(
    `归档选中的 ${checked.value.length} 个会话？归档后将不再显示在列表中（数据仍保留在数据库）。`,
    '批量归档',
    { type: 'warning' },
  ).catch(() => false)
  if (!ok) return
  const hadCurrent = checked.value.includes(store.currentId)
  await store.archiveMany([...checked.value]).catch(() => {})
  exitManage()
  if (hadCurrent) router.replace('/chat')
}

function titleOf(item) {
  return item.title || item.plate || '新会话'
}

/** 侧栏最后一条消息预览：user 消息 content 可能是 JSON({text})，解析后截断 */
function previewOf(item) {
  let t = item.last_message || ''
  if (t.startsWith('{')) {
    try { t = JSON.parse(t)?.text ?? t } catch { /* 保留原文 */ }
  }
  t = t.replace(/\s+/g, ' ').trim()
  if (!t) return ''
  return t.length > 20 ? `${t.slice(0, 20)}…` : t
}
</script>

<template>
  <aside class="session-list">
    <div class="head">
      <span class="label">会话列表</span>
      <div class="head-btns">
        <el-button
          v-if="!manage"
          size="small"
          text
          :disabled="!store.list.length"
          @click="enterManage"
        >
          管理
        </el-button>
        <el-button v-else size="small" text :icon="Close" @click="exitManage">退出</el-button>
        <el-button type="primary" size="small" :icon="Plus" @click="onNew">新建会话</el-button>
      </div>
    </div>

    <div v-loading="store.loading" class="list">
      <el-empty
        v-if="!store.loading && !store.list.length"
        description="暂无会话，点击上方新建"
        :image-size="72"
      />
      <div
        v-for="item in store.list"
        :key="item.id"
        class="item"
        :class="{ active: item.id === store.currentId, checked: checked.includes(item.id) }"
        @click="onPick(item.id)"
      >
        <div class="line1">
          <el-checkbox
            v-if="manage"
            class="pick"
            :model-value="checked.includes(item.id)"
            @click.stop
            @change="toggleCheck(item.id)"
          />
          <el-badge :value="item.unread" :hidden="!item.unread" :max="99" class="badge">
            <span class="plate">🚘 {{ titleOf(item) }}</span>
          </el-badge>
          <el-icon
            v-if="!manage"
            class="del"
            title="归档会话"
            @click.stop="onDelete(item)"
          ><Delete /></el-icon>
        </div>
        <div class="line2">
          <el-tag size="small" effect="plain" type="info">{{ stageName(item.stage) }}</el-tag>
          <span v-if="previewOf(item)" class="preview">{{ previewOf(item) }}</span>
        </div>
      </div>
    </div>

    <footer v-if="manage" class="manage-bar">
      <el-checkbox
        :model-value="allChecked"
        :indeterminate="indeterminate"
        @change="toggleAll"
      >
        全选
      </el-checkbox>
      <span class="count">已选 {{ checked.length }}</span>
      <el-button
        type="danger"
        size="small"
        :icon="Check"
        :disabled="!checked.length"
        @click="onArchiveChecked"
      >
        归档({{ checked.length }})
      </el-button>
    </footer>
  </aside>
</template>

<style scoped>
.session-list {
  width: 280px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  border-right: 1px solid rgba(255, 255, 255, 0.1);
  background: rgba(10, 17, 32, 0.45);
}
.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 16px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
}
.label {
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 1px;
  color: #cfdcf7;
}
.head-btns {
  display: flex;
  align-items: center;
  gap: 4px;
}
.item.checked {
  background: rgba(255, 120, 117, 0.1);
  outline: 1px solid rgba(255, 120, 117, 0.35);
}
.pick {
  margin-right: 8px;
}
.manage-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
  border-top: 1px solid rgba(255, 255, 255, 0.1);
}
.manage-bar .count {
  flex: 1;
  font-size: 12px;
  color: rgba(207, 220, 247, 0.75);
}
.manage-bar :deep(.el-checkbox__label) {
  color: #cfdcf7;
}
.list {
  flex: 1;
  overflow-y: auto;
  padding: 8px;
}
.item {
  padding: 12px 14px;
  border-radius: 12px;
  cursor: pointer;
  transition: background 0.15s;
  margin-bottom: 4px;
}
.item:hover {
  background: rgba(255, 255, 255, 0.06);
}
.item.active {
  background: rgba(77, 141, 255, 0.16);
  outline: 1px solid rgba(109, 161, 255, 0.4);
}
.line1 {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.plate {
  font-size: 14px;
  color: #eaf1ff;
}
.del {
  opacity: 0;
  color: rgba(223, 232, 255, 0.5);
  transition: opacity 0.15s, color 0.15s;
}
.item:hover .del {
  opacity: 1;
}
.del:hover {
  color: #ff7875;
}
.line2 {
  margin-top: 8px;
  display: flex;
  align-items: center;
  gap: 8px;
}
.preview {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: rgba(198, 214, 244, 0.88);
}
:deep(.el-badge__content) {
  border: none;
}
:deep(.el-empty__description p) {
  color: rgba(198, 214, 244, 0.8);
  font-size: 12px;
}
</style>
