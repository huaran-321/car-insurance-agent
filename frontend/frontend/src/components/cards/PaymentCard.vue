<script setup>
import { useRouter } from 'vue-router'
import ChatCard from '@/components/chat/ChatCard.vue'
import { useChatStore } from '@/stores/chat'

const props = defineProps({
  data: { type: Object, required: true },
})
const router = useRouter()
const chat = useChatStore()

function goPay() {
  router.push({
    name: 'pay',
    params: { orderId: props.data.order_id },
    query: { session: chat.sessionId, token: props.data.pay_token || '' },
  })
}
</script>

<template>
  <ChatCard title="待支付" icon="💳" tone="warning">
    <template #extra>
      <el-tag size="small" type="warning" effect="plain">{{ data.order_id }}</el-tag>
    </template>

    <div class="amount">
      <span class="lb">应付金额</span>
      <span class="num"><i>¥</i>{{ data.amount }}</span>
    </div>
    <p class="tip">订单已锁价，请在报价有效期内完成支付；支付结果会实时同步回本会话。</p>

    <template #footer>
      <el-button type="primary" size="small" @click="goPay">前往支付</el-button>
    </template>
  </ChatCard>
</template>

<style scoped>
.amount {
  display: flex;
  align-items: baseline;
  gap: 12px;
  padding: 4px 0 8px;
}
.lb {
  font-size: 13px;
  color: rgba(190, 208, 240, 0.8);
}
.num {
  font-size: 28px;
  font-weight: 700;
  color: #ffd479;
  letter-spacing: 1px;
}
.num i {
  font-size: 15px;
  font-style: normal;
  margin-right: 3px;
}
.tip {
  margin: 0;
  font-size: 12px;
  color: rgba(200, 216, 244, 0.9);
}
</style>
