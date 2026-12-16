<script setup>
import { computed } from 'vue'
import CardRenderer from './CardRenderer.vue'
import { useAuthStore } from '@/stores/auth'

const props = defineProps({
  message: { type: Object, required: true },
})
const auth = useAuthStore()

const isUser = computed(() => props.message.role === 'user')
const isHuman = computed(() => props.message.role === 'human')
const isSystem = computed(() => props.message.role === 'system')
const isCard = computed(() => props.message.kind === 'card')

/** 客服视角左右翻转：客服自己(human)在右、用户在左；普通用户视角不变 */
const operatorView = computed(() => auth.role === 'operator')
const mine = computed(() => (operatorView.value ? isHuman.value : isUser.value))
const avatarText = computed(() => {
  if (operatorView.value) return isUser.value ? '👤' : '🤖'
  return isHuman.value ? '🎧' : '🤖'
})
const whoText = computed(() => {
  if (isHuman.value) return operatorView.value ? '我（人工客服）' : '人工客服'
  if (operatorView.value && isUser.value) return '用户'
  return ''
})

const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }
/** 轻量渲染：转义 HTML 后再支持 **加粗** / `代码` / 换行，避免气泡里露出原始星号 */
const html = computed(() => {
  const raw = String(props.message.text ?? '')
  if (isCard.value || props.message.kind === 'file') return raw
  const safe = raw.replace(/[&<>"']/g, (c) => ESC[c])
  return safe
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\n/g, '<br>')
})
</script>

<template>
  <!-- 系统提示 -->
  <div v-if="isSystem" class="sys" :class="{ err: message.error }">
    <span>{{ message.text }}</span>
  </div>

  <!-- 卡片：占整行左对齐，避免气泡挤压表格 -->
  <div v-else-if="isCard" class="row left card-row">
    <div class="avatar">🤖</div>
    <CardRenderer :type="message.cardType" :data="message.data" class="card-wrap" />
  </div>

  <!-- 文本气泡（客服视角：用户在左、客服在右） -->
  <div v-else class="row" :class="mine ? 'right' : 'left'">
    <div v-if="!mine" class="avatar" :class="{ human: isHuman }">{{ avatarText }}</div>
    <div class="col">
      <div v-if="whoText" class="who">{{ whoText }}</div>
      <div class="bubble" :class="[mine ? 'mine' : 'theirs', { file: message.kind === 'file' }]">
        <template v-if="message.kind === 'file'">📎 {{ message.text }}</template>
        <template v-else>
          <span v-html="html" /><span v-if="message.streaming" class="caret">▍</span>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.row {
  display: flex;
  gap: 10px;
  padding: 6px 22px;
}
.row.left {
  justify-content: flex-start;
}
.row.right {
  justify-content: flex-end;
}
.card-row {
  align-items: flex-start;
}
.card-wrap {
  max-width: 560px;
  width: 100%;
}
.avatar {
  width: 34px;
  height: 34px;
  flex-shrink: 0;
  border-radius: 10px;
  display: grid;
  place-items: center;
  font-size: 17px;
  background: rgba(77, 141, 255, 0.18);
  border: 1px solid rgba(109, 161, 255, 0.35);
}
.avatar.human {
  background: rgba(230, 162, 60, 0.18);
  border-color: rgba(230, 162, 60, 0.4);
}
.col {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-width: min(560px, 72%);
}
.who {
  font-size: 11px;
  color: rgba(230, 180, 96, 0.9);
}
.bubble {
  padding: 10px 14px;
  border-radius: 14px;
  font-size: 14px;
  line-height: 1.75;
  white-space: pre-wrap;
  word-break: break-word;
}
.bubble.theirs {
  background: rgba(255, 255, 255, 0.09);
  border: 1px solid rgba(255, 255, 255, 0.16);
  color: #ffffff;
  border-top-left-radius: 4px;
}
.bubble.mine {
  background: linear-gradient(135deg, #3f7bff, #2f5fe0);
  color: #fff;
  border-top-right-radius: 4px;
  box-shadow: 0 6px 18px rgba(47, 95, 224, 0.3);
}
.bubble.file {
  font-size: 13px;
  color: #cfe0ff;
  background: rgba(77, 141, 255, 0.14);
  border: 1px dashed rgba(109, 161, 255, 0.4);
}
.bubble :deep(strong) {
  color: #9ec6ff;
  font-weight: 700;
}
.bubble.mine :deep(strong) {
  color: #ffffff;
  text-decoration: underline;
  text-underline-offset: 3px;
}
.bubble :deep(code) {
  padding: 1px 5px;
  border-radius: 5px;
  font-size: 13px;
  background: rgba(255, 255, 255, 0.14);
  color: #cfe0ff;
}
.caret {
  display: inline-block;
  margin-left: 1px;
  animation: blink 0.9s steps(2, start) infinite;
  color: #8ab4ff;
}
@keyframes blink {
  50% {
    opacity: 0;
  }
}
.sys {
  display: flex;
  justify-content: center;
  padding: 8px 22px;
}
.sys span {
  max-width: 76%;
  padding: 5px 12px;
  border-radius: 999px;
  font-size: 13px;
  color: rgba(224, 234, 250, 0.96);
  background: rgba(255, 255, 255, 0.07);
  border: 1px solid rgba(255, 255, 255, 0.08);
  text-align: center;
}
.sys.err span {
  color: #ffb3b3;
  background: rgba(255, 94, 94, 0.12);
  border-color: rgba(255, 94, 94, 0.3);
}
</style>
