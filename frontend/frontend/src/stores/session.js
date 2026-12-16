import { defineStore } from 'pinia'
import { ElMessage } from 'element-plus'
import { listSessions, createSession, deleteSession, archiveSessions } from '@/api/sessions'
import { storageUid } from './auth'

/** 当前会话记忆按登录账号隔离（同一浏览器换账号不串数据） */
const currentKey = () => `current_session_id_${storageUid()}`

/** 9.7 阶段枚举与名称（进度条、列表徽标共用） */
export const STAGES = [
  { stage: 1, key: 'collect_info', name: '收集信息' },
  { stage: 2, key: 'recommend', name: '智能推荐' },
  { stage: 3, key: 'confirm_identity', name: '确认方案/上传证件' },
  { stage: 4, key: 'quote', name: '报价' },
  { stage: 5, key: 'underwriting', name: '核保' },
  { stage: 6, key: 'payment', name: '支付' },
  { stage: 7, key: 'policy', name: '出单完成' },
]

export function stageName(stage) {
  return STAGES.find((s) => s.stage === toStageNum(stage))?.name ?? '未开始'
}

/** 后端 stage 可能是数字，也可能是 key 字符串（collect_info），统一转 1~7 */
export function toStageNum(stage) {
  if (typeof stage === 'number') return stage
  return STAGES.find((s) => s.key === stage)?.stage ?? 0
}

export const useSessionStore = defineStore('session', {
  state: () => ({
    /** [{id, plate, title, stage, unread}] 契约 3 号接口 */
    list: [],
    loading: false,
    /** 当前会话 id 存 localStorage（按账号隔离），刷新后恢复选中 */
    currentId: localStorage.getItem(currentKey()) || null,
  }),
  getters: {
    current: (s) => s.list.find((it) => it.id === s.currentId) ?? null,
  },
  actions: {
    setCurrent(id) {
      this.currentId = id
      if (id == null) localStorage.removeItem(currentKey())
      else localStorage.setItem(currentKey(), String(id))
      const item = this.list.find((it) => it.id === id)
      if (item) item.unread = 0
    },
    touchPreview(sessionId, text) {
      const item = this.list.find((it) => it.id === sessionId)
      if (item) item.last_message = text
    },
    async fetchList() {
      this.loading = true
      try {
        // 不带 status：后端强制排除 archived/cancelled，且保留 handoff 中的会话
        const data = await listSessions()
        const raw = Array.isArray(data) ? data : (data?.list ?? data?.items ?? [])
        this.list = raw.map((it) => ({
          ...it,
          stage: toStageNum(it.stage),
          unread: it.unread ?? 0,
        }))
        if (this.currentId && !this.list.some((it) => it.id === this.currentId)) {
          this.setCurrent(null)
        }
      } finally {
        this.loading = false
      }
    },
    /** 新建车险会话（4 号接口）→ {session_id, ws_url} */
    async create() {
      const data = await createSession('auto')
      const id = data.id ?? data.session_id
      this.setCurrent(id)
      await this.fetchList().catch(() => {})
      return id
    },
    async remove(id) {
      await deleteSession(id)
      if (this.currentId === id) this.setCurrent(null)
      await this.fetchList()
      ElMessage.success('会话已归档')
    },
    /** 批量归档（多选管理）→ 返回成功归档数 */
    async archiveMany(ids) {
      const data = await archiveSessions(ids)
      if (this.currentId && ids.includes(this.currentId)) this.setCurrent(null)
      await this.fetchList()
      ElMessage.success(`已归档 ${data?.count ?? ids.length} 个会话`)
      return data
    },
    /** WS 事件驱动：stage_changed 更新列表徽标 */
    applyStageChanged(sessionId, stage) {
      const item = this.list.find((it) => it.id === sessionId)
      if (item) item.stage = stage
    },
    /** 非当前会话收到消息时未读 +1 */
    bumpUnread(sessionId) {
      if (sessionId === this.currentId) return
      const item = this.list.find((it) => it.id === sessionId)
      if (item) item.unread = (item.unread ?? 0) + 1
    },
  },
})
