<script setup>
import { computed, onBeforeUnmount, ref } from 'vue'
import ChatCard from '@/components/chat/ChatCard.vue'
import { countdown } from '@/utils/money'
import { coverageName, amountLabel } from '@/constants/coverages'
import { useChatStore } from '@/stores/chat'

const props = defineProps({
  data: { type: Object, required: true },
})
const chat = useChatStore()
const submitted = ref(false)
const left = ref(countdown(props.data.valid_until))
const timer = setInterval(() => {
  left.value = countdown(props.data.valid_until)
}, 1000)
onBeforeUnmount(() => clearInterval(timer))

const expired = computed(() => left.value.expired || props.data.__expired)
const locked = computed(() => submitted.value || props.data.__stale || expired.value)

function confirm() {
  chat.sendAction('confirm_quote', { quote_id: props.data.quote_id })
  submitted.value = true
}
function refresh() {
  chat.sendAction('request_quote')
}
</script>

<template>
  <ChatCard title="正式报价单" icon="🧾" :tone="locked ? 'default' : 'success'">
    <template #extra>
      <el-tag v-if="expired" size="small" type="danger" effect="plain">已过期</el-tag>
      <el-tag v-else size="small" type="success" effect="plain">{{ left.text }}</el-tag>
    </template>

    <table class="tbl">
      <thead>
        <tr>
          <th>险种</th>
          <th class="r">保额</th>
          <th class="r">保费(元)</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="i in data.items" :key="i.code">
          <td>{{ i.coverage || coverageName(i.code) }}</td>
          <td class="r">{{ i.amount ? amountLabel(i.amount) : '—' }}</td>
          <td class="r pr">{{ i.premium }}</td>
        </tr>
      </tbody>
    </table>

    <div class="foot-line">
      <span>{{ data.insurer?.name || data.insurer }}</span>
      <span>合计 <strong>¥{{ data.total }}</strong></span>
    </div>
    <p v-if="!expired" class="tip">报价有效期 24 小时，过期后需重新报价（9.3）。</p>
    <p v-else class="tip err">报价已失效，请重新报价后再确认。</p>

    <template #footer>
      <el-button v-if="expired" size="small" type="warning" @click="refresh">重新报价</el-button>
      <el-button size="small" type="primary" :disabled="locked" @click="confirm">确认报价</el-button>
    </template>
  </ChatCard>
</template>

<style scoped>
.tbl {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.tbl th {
  text-align: left;
  font-weight: 400;
  color: rgba(170, 192, 228, 0.7);
  padding: 4px 0;
  border-bottom: 1px solid rgba(255, 255, 255, 0.1);
}
.tbl td {
  padding: 7px 0;
  border-bottom: 1px dashed rgba(255, 255, 255, 0.07);
  color: #e3ebfb;
}
.r {
  text-align: right;
}
.pr {
  color: #ffd479;
}
.foot-line {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin-top: 10px;
  font-size: 13px;
  color: rgba(190, 208, 240, 0.85);
}
.foot-line strong {
  font-size: 18px;
  color: #ffd479;
  margin-left: 4px;
}
.tip {
  margin: 6px 0 0;
  font-size: 12px;
  color: rgba(200, 216, 244, 0.9);
}
.tip.err {
  color: #ff9c9c;
}
</style>
