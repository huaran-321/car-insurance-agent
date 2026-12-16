<script setup>
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const route = useRoute()
const auth = useAuthStore()

const formRef = ref()
const loading = ref(false)
const formError = ref('')

const form = reactive({
  username: '',
  password: '',
  role: 'user',
  agent_id: '',
})

const rules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
  // 工号可选：后端以账号绑定的 agent_id 为准（agent01 → A001）
}

async function onSubmit() {
  formError.value = ''
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return
  loading.value = true
  try {
    await auth.login({
      username: form.username,
      password: form.password,
      role: form.role,
      agent_id: form.role === 'agent' ? form.agent_id : undefined,
    })
    ElMessage.success('登录成功')
    router.replace(route.query.redirect || '/')
  } catch (err) {
    // 40001 参数错误等静默码：卡片/表单内联提示（9.1）
    if (err.code === 40001 || err.code === 42201) formError.value = err.message
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-page">
    <!-- 跑车视频背景：清晰全屏 -->
    <video
      class="bg-video"
      src="/car.mp4"
      autoplay
      muted
      loop
      playsinline
      preload="auto"
    ></video>
    <!-- 渐变遮罩：压暗保证文字可读 -->
    <div class="bg-mask"></div>

    <div class="login-card">
      <div class="brand">
        <div class="brand-icon">🚗</div>
        <h1>车险出单智能体</h1>
        <p>AI 驱动 · 七阶段全流程出单</p>
      </div>

      <el-form
        ref="formRef"
        :model="form"
        :rules="rules"
        label-position="top"
        size="large"
        @submit.prevent="onSubmit"
      >
        <el-form-item label="用户名" prop="username">
          <el-input v-model="form.username" placeholder="user01 / agent01 / op01" clearable>
            <template #prefix><el-icon><User /></el-icon></template>
          </el-input>
        </el-form-item>

        <el-form-item label="密码" prop="password">
          <el-input v-model="form.password" type="password" placeholder="请输入密码" show-password @keyup.enter="onSubmit">
            <template #prefix><el-icon><Lock /></el-icon></template>
          </el-input>
        </el-form-item>

        <el-form-item label="登录角色">
          <el-radio-group v-model="form.role" class="role-group">
            <el-radio-button value="user">用户</el-radio-button>
            <el-radio-button value="agent">业务员</el-radio-button>
            <el-radio-button value="operator">客服</el-radio-button>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-if="form.role === 'agent'" label="工号" prop="agent_id">
          <el-input v-model="form.agent_id" placeholder="如 AGT-1001" clearable>
            <template #prefix><el-icon><Postcard /></el-icon></template>
          </el-input>
        </el-form-item>

        <el-alert v-if="formError" :title="formError" type="error" :closable="false" show-icon class="form-error" />

        <el-button type="primary" class="submit-btn" :loading="loading" @click="onSubmit">
          登 录
        </el-button>
      </el-form>
    </div>
  </div>
</template>

<style scoped>
.login-page {
  position: relative;
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
  background: #060b16;
}

.bg-video {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.bg-mask {
  position: absolute;
  inset: 0;
  background: linear-gradient(
    180deg,
    rgba(4, 8, 18, 0.42) 0%,
    rgba(4, 8, 18, 0.16) 42%,
    rgba(4, 8, 18, 0.52) 100%
  );
}

/* ---------- 深色玻璃拟态卡片 ---------- */
.login-card {
  position: relative;
  width: 420px;
  padding: 40px 44px 36px;
  border-radius: 24px;
  background: linear-gradient(160deg, rgba(30, 45, 78, 0.26) 0%, rgba(10, 17, 32, 0.18) 100%);
  backdrop-filter: blur(32px) saturate(180%) brightness(1.08);
  -webkit-backdrop-filter: blur(32px) saturate(180%) brightness(1.08);
  box-shadow:
    0 32px 80px rgba(0, 0, 0, 0.5),
    0 8px 24px rgba(0, 0, 0, 0.32),
    0 0 120px rgba(77, 141, 255, 0.14),
    inset 0 1px 0 rgba(255, 255, 255, 0.22),
    inset 0 -1px 0 rgba(255, 255, 255, 0.05);

  /* Element Plus 变量局部覆盖：透明输入框 + 亮色文字 */
  --el-text-color-regular: #dfe8ff;
  --el-text-color-primary: #eef4ff;
  --el-text-color-placeholder: rgba(223, 232, 255, 0.62);
  --el-fill-color-blank: transparent;
  --el-border-color: rgba(255, 255, 255, 0.22);
  --el-border-color-hover: rgba(255, 255, 255, 0.4);
  --el-color-primary: #4d8dff;
}

/* 顶部高光弧 + 斜向反光，模拟玻璃受光 */
.login-card::before {
  content: '';
  position: absolute;
  inset: 0;
  border-radius: inherit;
  background:
    radial-gradient(120% 55% at 50% -8%, rgba(255, 255, 255, 0.14), transparent 60%),
    linear-gradient(135deg, rgba(255, 255, 255, 0.07) 0%, transparent 34%);
  pointer-events: none;
}

/* 渐变亮边（上亮下暗，玻璃切面感） */
.login-card::after {
  content: '';
  position: absolute;
  inset: 0;
  border-radius: inherit;
  padding: 1px;
  background: linear-gradient(
    150deg,
    rgba(255, 255, 255, 0.4) 0%,
    rgba(255, 255, 255, 0.08) 28%,
    transparent 55%,
    rgba(120, 160, 255, 0.22) 100%
  );
  -webkit-mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
  -webkit-mask-composite: xor;
  mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
  mask-composite: exclude;
  pointer-events: none;
}

.brand {
  text-align: center;
  margin-bottom: 26px;
}
.brand-icon {
  font-size: 40px;
  line-height: 1;
  margin-bottom: 10px;
}
.brand h1 {
  margin: 0;
  font-size: 24px;
  letter-spacing: 2px;
  background: linear-gradient(180deg, #ffffff 20%, #b9cdf5 100%);
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
  filter: drop-shadow(0 2px 10px rgba(0, 0, 0, 0.45));
}
.brand p {
  margin: 8px 0 0;
  font-size: 13px;
  color: rgba(180, 200, 235, 0.8);
  letter-spacing: 1px;
}

.role-group {
  width: 100%;
  display: flex;
}
.role-group :deep(.el-radio-button) {
  flex: 1;
}
.role-group :deep(.el-radio-button__inner) {
  width: 100%;
  background: rgba(255, 255, 255, 0.03);
  border-color: rgba(255, 255, 255, 0.12);
  color: #c9d7f2;
  box-shadow: none !important;
  transition: background 0.2s, color 0.2s, box-shadow 0.2s;
}
.role-group :deep(.el-radio-button__inner:hover) {
  background: rgba(255, 255, 255, 0.1);
  color: #eaf1ff;
}
.role-group :deep(.el-radio-button__original-radio:checked + .el-radio-button__inner) {
  background: linear-gradient(180deg, rgba(94, 150, 255, 0.95), rgba(61, 116, 235, 0.92));
  border-color: rgba(140, 175, 255, 0.55);
  color: #fff;
  box-shadow:
    0 6px 18px rgba(64, 118, 255, 0.4),
    inset 0 1px 0 rgba(255, 255, 255, 0.4) !important;
}

.form-error {
  margin-bottom: 14px;
}

.submit-btn {
  width: 100%;
  height: 46px;
  letter-spacing: 8px;
  font-weight: 600;
  margin-top: 6px;
  border-radius: 12px;
  background: linear-gradient(135deg, #5b8cff 0%, #3f6fe8 100%);
  border: 1px solid rgba(255, 255, 255, 0.28);
  box-shadow:
    0 12px 32px rgba(64, 118, 255, 0.45),
    inset 0 1px 0 rgba(255, 255, 255, 0.45);
  transition: transform 0.18s, box-shadow 0.18s, filter 0.18s;
}
.submit-btn:hover {
  transform: translateY(-1px);
  filter: brightness(1.08);
  box-shadow:
    0 16px 40px rgba(64, 118, 255, 0.55),
    inset 0 1px 0 rgba(255, 255, 255, 0.5);
}
.submit-btn:active {
  transform: translateY(0);
}

:deep(.el-form-item__label) {
  color: rgba(190, 208, 240, 0.9);
}
:deep(.el-input__wrapper) {
  background: rgba(255, 255, 255, 0.035);
  border-radius: 12px;
  box-shadow:
    inset 0 0 0 1px rgba(255, 255, 255, 0.13),
    inset 0 1px 0 rgba(255, 255, 255, 0.06);
  transition: box-shadow 0.2s, background 0.2s;
}
:deep(.el-input__wrapper:hover) {
  background: rgba(255, 255, 255, 0.085);
  box-shadow:
    inset 0 0 0 1px rgba(255, 255, 255, 0.24),
    inset 0 1px 0 rgba(255, 255, 255, 0.08);
}
:deep(.el-input__wrapper.is-focus),
:deep(.el-input__wrapper:focus-within) {
  background: rgba(255, 255, 255, 0.1);
  box-shadow:
    inset 0 0 0 1px rgba(109, 161, 255, 0.9),
    0 0 0 3px rgba(77, 141, 255, 0.18);
}
:deep(.el-input__inner) {
  color: #eef4ff;
}
</style>
