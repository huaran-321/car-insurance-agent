<script setup>
import { computed } from 'vue'
import MessageBubble from './MessageBubble.vue'

const props = defineProps({
  messages: { type: Array, default: () => [] },
  typing: { type: Boolean, default: false },
})

function hhmm(ts) {
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
}

/** 相邻消息超过 5 分钟插入时间分隔（避免每条都刷时间） */
const items = computed(() => {
  let prev = 0
  return props.messages.map((m) => {
    const t = new Date(m.ts).getTime()
    const showTime = !prev || t - prev > 5 * 60 * 1000
    prev = t
    return { m, showTime, time: hhmm(m.ts) }
  })
})
</script>

<template>
  <div class="msg-scroll">
    <div class="inner">
      <template v-for="it in items" :key="it.m.id">
        <div v-if="it.showTime && it.time" class="time">{{ it.time }}</div>
        <MessageBubble :message="it.m" />
      </template>

      <div v-if="typing" class="typing">
        <span></span><span></span><span></span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.msg-scroll {
  flex: 1;
  overflow-y: auto;
  scroll-behavior: smooth;
}
.inner {
  padding: 18px 0 24px;
}
.time {
  text-align: center;
  font-size: 11px;
  color: rgba(200, 216, 244, 0.82);
  margin: 10px 0 2px;
}
.typing {
  display: flex;
  gap: 4px;
  padding: 8px 26px 0;
}
.typing span {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: rgba(138, 180, 255, 0.8);
  animation: bounce 1.2s infinite ease-in-out;
}
.typing span:nth-child(2) {
  animation-delay: 0.15s;
}
.typing span:nth-child(3) {
  animation-delay: 0.3s;
}
@keyframes bounce {
  0%,
  60%,
  100% {
    transform: translateY(0);
    opacity: 0.4;
  }
  30% {
    transform: translateY(-5px);
    opacity: 1;
  }
}
</style>
