<script setup>
import { computed, ref } from 'vue'
import ChatCard from '@/components/chat/ChatCard.vue'
import { coverageName, amountLabel } from '@/constants/coverages'
import { useChatStore } from '@/stores/chat'

const props = defineProps({
  data: { type: Object, required: true },
})
const chat = useChatStore()
const submitted = ref('')

/** 兼容两种 payload：文档单方案 {plan_id,insurer,items,total}；真实后端 {plans:[...],reason} */
const plans = computed(() => {
  if (Array.isArray(props.data.plans) && props.data.plans.length) return props.data.plans
  return [
    {
      plan_id: props.data.plan_id ?? 'default',
      quote_id: props.data.quote_id,
      name: '推荐方案',
      insurer: props.data.insurer,
      items: props.data.items || [],
      total: props.data.total,
      tag: props.data.tag,
    },
  ]
})

const locked = computed(() => !!submitted.value || props.data.__stale)

const insurerName = (p) =>
  typeof p.insurer === 'string' ? p.insurer : p.insurer?.name || p.insurer?.code || ''

const itemName = (i) => i.name || i.coverage || coverageName(i.code)
const tagType = (t) => ({ 推荐: 'success', 省钱: 'warning', 全面: 'info' }[t] || 'info')

function choose(p) {
  submitted.value = p.plan_id
  chat.sendAction('confirm_plan', { plan_id: p.plan_id, quote_id: p.quote_id })
}
</script>

<template>
  <ChatCard title="推荐方案" icon="🧭" :tone="locked ? 'default' : 'default'">
    <template #extra>
      <el-tag size="small" effect="plain">{{ plans.length }} 套可选</el-tag>
    </template>

    <div class="plans">
      <div
        v-for="p in plans"
        :key="p.plan_id"
        class="plan"
        :class="{ chosen: submitted === p.plan_id }"
      >
        <div class="head">
          <span class="nm">{{ p.name || `方案${p.plan_id}` }}</span>
          <el-tag v-if="p.tag" size="small" :type="tagType(p.tag)" effect="dark">{{ p.tag }}</el-tag>
          <span class="ins">{{ insurerName(p) }}</span>
        </div>

        <table class="tbl">
          <tbody>
            <tr v-for="i in p.items" :key="i.code">
              <td>{{ itemName(i) }}</td>
              <td class="r">{{ i.amount ? amountLabel(i.amount) : '—' }}</td>
              <td class="r pr">{{ i.premium }}</td>
            </tr>
          </tbody>
        </table>

        <div class="foot">
          <span class="total">合计 <strong>¥{{ p.total }}</strong></span>
          <el-button
            size="small"
            type="primary"
            :disabled="locked"
            @click="choose(p)"
          >
            {{ submitted === p.plan_id ? '已选择' : '选择此方案' }}
          </el-button>
        </div>
      </div>
    </div>

    <p v-if="data.reason" class="tip">{{ data.reason }}</p>
    <p class="tip">想改险种或保额，直接在输入框告诉智能体，例如“三者改 300 万”。</p>
  </ChatCard>
</template>

<style scoped>
.plans {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.plan {
  padding: 10px 12px;
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.04);
  border: 1px solid rgba(255, 255, 255, 0.08);
}
.plan.chosen {
  border-color: rgba(109, 161, 255, 0.6);
  background: rgba(77, 141, 255, 0.12);
}
.head {
  display: flex;
  align-items: center;
  gap: 8px;
}
.nm {
  font-size: 14px;
  font-weight: 600;
  color: #eaf1ff;
}
.ins {
  flex: 1;
  text-align: right;
  font-size: 12px;
  color: rgba(170, 192, 228, 0.75);
}
.tbl {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
  margin-top: 6px;
}
.tbl td {
  padding: 4px 0;
  color: #dbe6fa;
  border-bottom: 1px dashed rgba(255, 255, 255, 0.06);
}
.r {
  text-align: right;
}
.pr {
  width: 76px;
  color: #ffd479;
}
.foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 8px;
}
.total {
  font-size: 13px;
  color: rgba(190, 208, 240, 0.85);
}
.total strong {
  font-size: 18px;
  color: #ffd479;
  margin-left: 4px;
}
.tip {
  margin: 8px 0 0;
  font-size: 12px;
  color: rgba(200, 216, 244, 0.9);
}
</style>
