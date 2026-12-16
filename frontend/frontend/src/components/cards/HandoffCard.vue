<script setup>
import ChatCard from '@/components/chat/ChatCard.vue'

defineProps({
  data: { type: Object, required: true },
})
</script>

<template>
  <ChatCard title="已转人工客服" icon="🎧" tone="warning">
    <template #extra>
      <el-tag v-if="data.queue_position" size="small" type="warning" effect="plain">
        排队第 {{ data.queue_position }} 位
      </el-tag>
    </template>
    <p class="reason">{{ data.reason || '当前问题需要人工协助处理' }}</p>
    <p class="tip">智能体已暂停应答，人工客服接入后会在此会话中直接回复您。</p>
  </ChatCard>
</template>

<style scoped>
.reason {
  margin: 0 0 8px;
  font-size: 13px;
  line-height: 1.7;
  color: #e3ebfb;
}
.tip {
  margin: 0;
  font-size: 12px;
  color: rgba(200, 216, 244, 0.9);
}
</style>
