<script setup>
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import ChatCard from '@/components/chat/ChatCard.vue'
import { openPolicyPdf } from '@/api/policies'

const props = defineProps({
  data: { type: Object, required: true },
})
const router = useRouter()
// PDF 用鉴权头拉取后 blob 打开（不再把 token 拼进 URL）
const downloadPdf = () => props.data.order_id && openPolicyPdf(props.data.order_id)
const summary = computed(() => {
  if (props.data.summary) return props.data.summary
  const items = props.data.items_summary || []
  return (
    items.map((i) => (i.name || '') + (i.premium ? ' ' + i.premium + '元' : '')).join('、') || '—'
  )
})
</script>

<template>
  <ChatCard title="保单已生成" icon="🎉" tone="success">
    <template #extra>
      <el-tag size="small" type="success" effect="plain">已出单</el-tag>
    </template>

    <div class="line">
      <span class="k">保单号</span>
      <span class="v mono">{{ data.policy_no }}</span>
    </div>
    <div class="line">
      <span class="k">保障摘要</span>
      <span class="v">{{ summary }}</span>
    </div>

    <template #footer>
      <el-button size="small" :disabled="!data.order_id" @click="router.push(`/policy/${data.order_id}`)">查看保单明细</el-button>
      <el-button size="small" type="primary" :disabled="!data.order_id" @click="downloadPdf">
        下载 PDF
      </el-button>
    </template>
  </ChatCard>
</template>

<style scoped>
.line {
  display: flex;
  gap: 12px;
  padding: 5px 0;
  font-size: 13px;
}
.k {
  width: 68px;
  flex-shrink: 0;
  color: rgba(170, 192, 228, 0.7);
}
.v {
  color: #eaf1ff;
  line-height: 1.6;
}
.mono {
  font-family: ui-monospace, Consolas, monospace;
  letter-spacing: 0.5px;
}
</style>
