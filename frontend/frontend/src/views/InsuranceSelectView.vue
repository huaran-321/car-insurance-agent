<script setup>
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessageBox } from 'element-plus'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const router = useRouter()

const roleNames = { user: '用户', agent: '业务员', operator: '客服' }

/** 第 11 节角色权限：业务员/客服的工作台入口 */
const workspaces = computed(() => {
  if (auth.role === 'agent') {
    return [
      { path: '/batch', label: '批量出单' },
      { path: '/admin', label: '运营监控' },
    ]
  }
  if (auth.role === 'operator') {
    return [
      { path: '/handoff', label: '人工接管' },
      { path: '/admin', label: '运营监控' },
    ]
  }
  return []
})

const types = [
  {
    key: 'auto',
    name: '车险',
    icon: '🚗',
    desc: '交强险 / 商业险智能推荐，七阶段全流程 AI 出单',
    enabled: true,
  },
  {
    key: 'property',
    name: '财险',
    icon: '🏢',
    desc: '企业财产、家财险等场景化方案',
    enabled: false,
  },
  {
    key: 'life',
    name: '人寿险',
    icon: '🛡️',
    desc: '定期寿险、年金险智能配置',
    enabled: false,
  },
]

function onPick(t) {
  if (!t.enabled) return
  // 车险 → 进入会话工作区（左侧会话列表 + 右侧聊天窗）
  router.push('/chat')
}

async function onLogout() {
  const okOut = await ElMessageBox.confirm('确定退出登录？', '提示', { type: 'warning' })
    .then(() => true).catch(() => false)
  if (!okOut) return
  auth.logout()
  router.replace('/login')
}
</script>

<template>
  <div class="select-page">
    <header class="topbar">
      <div class="title">车险出单智能体</div>
      <div class="user">
        <el-button
          v-for="w in workspaces"
          :key="w.path"
          size="small"
          text
          @click="router.push(w.path)"
        >
          {{ w.label }}
        </el-button>
        <el-tag effect="dark" type="primary">{{ roleNames[auth.role] || auth.role }}</el-tag>
        <span class="name">{{ auth.user?.username }}</span>
        <el-button size="small" text @click="onLogout">退出</el-button>
      </div>
    </header>

    <main class="content">
      <h2 class="heading">请选择保险类型</h2>
      <p class="sub">AI 智能体将引导您完成从信息收集到出单的全流程</p>

      <div class="cards">
        <div
          v-for="t in types"
          :key="t.key"
          class="card"
          :class="{ disabled: !t.enabled }"
          @click="onPick(t)"
        >
          <div v-if="!t.enabled" class="soon-badge">敬请期待</div>
          <div class="card-icon">{{ t.icon }}</div>
          <div class="card-name">{{ t.name }}</div>
          <div class="card-desc">{{ t.desc }}</div>
          <div v-if="t.enabled" class="card-cta">进入车险出单 <el-icon><ArrowRight /></el-icon></div>
        </div>
      </div>
    </main>
  </div>
</template>

<style scoped>
.select-page {
  min-height: 100vh;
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
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 20px;
  background: rgba(13, 22, 40, 0.55);
  backdrop-filter: blur(16px) saturate(140%);
  -webkit-backdrop-filter: blur(16px) saturate(140%);
  border-bottom: 1px solid rgba(255, 255, 255, 0.12);
}
.title {
  font-size: 17px;
  font-weight: 600;
  letter-spacing: 2px;
}
.user {
  display: flex;
  align-items: center;
  gap: 10px;
}
.user .name {
  font-size: 14px;
}

.content {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 40px 20px;
}
.heading {
  margin: 0;
  font-size: 28px;
  letter-spacing: 3px;
  background: linear-gradient(180deg, #ffffff 20%, #b9cdf5 100%);
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
}
.sub {
  margin: 12px 0 40px;
  font-size: 14px;
  color: rgba(180, 200, 235, 0.75);
  letter-spacing: 1px;
}

.cards {
  display: flex;
  gap: 28px;
  flex-wrap: wrap;
  justify-content: center;
}

.card {
  position: relative;
  width: 280px;
  padding: 36px 28px 28px;
  border-radius: 20px;
  text-align: center;
  cursor: pointer;
  background: linear-gradient(160deg, rgba(30, 45, 78, 0.35) 0%, rgba(10, 17, 32, 0.28) 100%);
  backdrop-filter: blur(24px) saturate(160%);
  -webkit-backdrop-filter: blur(24px) saturate(160%);
  border: 1px solid rgba(255, 255, 255, 0.14);
  box-shadow: 0 20px 50px rgba(0, 0, 0, 0.35);
  transition: transform 0.2s, box-shadow 0.2s, border-color 0.2s;
}
.card:hover {
  transform: translateY(-6px);
  border-color: rgba(140, 175, 255, 0.55);
  box-shadow:
    0 28px 60px rgba(0, 0, 0, 0.45),
    0 0 40px rgba(77, 141, 255, 0.18);
}

.card.disabled {
  cursor: not-allowed;
  filter: grayscale(0.9);
  opacity: 0.55;
}
.card.disabled:hover {
  transform: none;
  border-color: rgba(255, 255, 255, 0.14);
  box-shadow: 0 20px 50px rgba(0, 0, 0, 0.35);
}

.soon-badge {
  position: absolute;
  top: 14px;
  right: 14px;
  padding: 3px 10px;
  font-size: 12px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.12);
  border: 1px solid rgba(255, 255, 255, 0.2);
  color: rgba(223, 232, 255, 0.85);
}

.card-icon {
  font-size: 52px;
  line-height: 1;
}
.card-name {
  margin-top: 16px;
  font-size: 20px;
  font-weight: 600;
  letter-spacing: 2px;
}
.card-desc {
  margin-top: 10px;
  font-size: 13px;
  line-height: 1.7;
  color: rgba(180, 200, 235, 0.75);
  min-height: 44px;
}
.card-cta {
  margin-top: 18px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 13px;
  color: #8ab4ff;
}
</style>
