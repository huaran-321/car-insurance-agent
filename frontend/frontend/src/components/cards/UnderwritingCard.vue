<script setup>
import { computed } from 'vue'
import ChatCard from '@/components/chat/ChatCard.vue'
import UploadButton from '@/components/chat/UploadButton.vue'

const props = defineProps({
  data: { type: Object, required: true },
})

const STATUS = {
  pass: { text: '核保通过', icon: '✅', tone: 'success', type: 'success' },
  need_inspection: { text: '需补充验车材料', icon: '📷', tone: 'warning', type: 'warning' },
  need_material: { text: '需补充验车材料', icon: '📷', tone: 'warning', type: 'warning' },
  fail: { text: '核保未通过', icon: '⛔', tone: 'danger', type: 'danger' },
  reject: { text: '核保未通过', icon: '⛔', tone: 'danger', type: 'danger' },
}
const meta = computed(() => STATUS[props.data.status] || STATUS.fail)
// 后端 underwriting_result：文案在 message，材料在 missing:[{key,label}]
const reason = computed(() => props.data.message || props.data.reason || '')
const needMat = computed(() => ['need_inspection', 'need_material'].includes(props.data.status))
// 补材料指引：后端 field_required/underwriting_result 带 guidance（拍摄要求逐条）
const guide = computed(() => {
  const g = props.data.guidance
  if (!g) return []
  return Array.isArray(g) ? g.filter(Boolean) : [String(g)]
})
const mats = computed(() => {
  const a = (props.data.missing || []).map((m) => m?.label || m?.key || String(m))
  if (a.length) return a
  return (props.data.required_materials || []).map((m) => m?.name || m?.label || String(m))
})
</script>

<template>
  <ChatCard :title="meta.text" :icon="meta.icon" :tone="meta.tone">
    <template #extra>
      <el-tag v-if="data.retry" size="small" type="warning" effect="dark">上次材料未通过</el-tag>
      <el-tag v-else-if="data.manual_review" size="small" type="info" effect="plain">转人工复核</el-tag>
    </template>

    <p v-if="reason" class="reason">{{ reason }}</p>

    <template v-if="needMat">
      <div class="mats">
        <span class="lb">需补传：</span>
        <el-tag
          v-for="m in mats"
          :key="m"
          size="small"
          type="warning"
          effect="plain"
        >
          {{ m }}
        </el-tag>
      </div>
      <div v-if="guide.length" class="guide">
        <div class="g-title">拍摄要求（按此补传，系统自动重新核保）</div>
        <ol>
          <li v-for="(g, i) in guide" :key="i">{{ g }}</li>
        </ol>
      </div>
      <p v-else class="tip">补传后系统将自动重新核保，无需重新填写车辆信息。</p>
    </template>

    <template #footer v-if="needMat">
      <UploadButton doc-type="inspection" label="上传验车材料" />
    </template>
  </ChatCard>
</template>

<style scoped>
.reason {
  margin: 0 0 10px;
  font-size: 13px;
  line-height: 1.7;
  color: #e3ebfb;
}
.mats {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.lb {
  font-size: 12px;
  color: rgba(205, 220, 245, 0.92);
}
.guide {
  margin-top: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  background: rgba(77, 141, 255, 0.1);
  border: 1px solid rgba(109, 161, 255, 0.28);
}
.g-title {
  font-size: 12px;
  font-weight: 600;
  color: #cfe0ff;
  margin-bottom: 6px;
}
.guide ol {
  margin: 0;
  padding-left: 18px;
  font-size: 13px;
  line-height: 1.8;
  color: rgba(224, 234, 250, 0.95);
}
.tip {
  margin: 10px 0 0;
  font-size: 12px;
  color: rgba(198, 214, 242, 0.85);
}
</style>
