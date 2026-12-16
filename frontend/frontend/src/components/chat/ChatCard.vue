<script setup>
defineProps({
  title: { type: String, default: '' },
  icon: { type: String, default: '📄' },
  tone: { type: String, default: 'default' }, // default / success / warning / danger
})
</script>

<template>
  <div class="chat-card" :class="`tone-${tone}`">
    <div class="hd">
      <span class="ic">{{ icon }}</span>
      <span class="tt">{{ title }}</span>
      <span class="extra"><slot name="extra" /></span>
    </div>
    <div class="bd"><slot /></div>
    <div v-if="$slots.footer" class="ft"><slot name="footer" /></div>
  </div>
</template>

<style scoped>
.chat-card {
  border-radius: 14px;
  overflow: hidden;
  background: linear-gradient(165deg, rgba(33, 50, 86, 0.5), rgba(12, 20, 36, 0.55));
  border: 1px solid rgba(255, 255, 255, 0.13);
  box-shadow: 0 10px 28px rgba(0, 0, 0, 0.28);
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
}
.chat-card.tone-success {
  border-color: rgba(103, 194, 58, 0.45);
}
.chat-card.tone-warning {
  border-color: rgba(230, 162, 60, 0.5);
}
.chat-card.tone-danger {
  border-color: rgba(245, 108, 108, 0.5);
}
.hd {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 16px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
  font-size: 14px;
  font-weight: 600;
  color: #eaf1ff;
}
.ic {
  font-size: 16px;
}
.tt {
  flex: 1;
  letter-spacing: 0.5px;
}
.extra {
  font-weight: 400;
}
.bd {
  padding: 14px 16px;
}
.ft {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  padding: 10px 16px 14px;
}
</style>
