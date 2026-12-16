<script setup>
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { fetchOrderStatus, paymentCallback, cancelOrder } from '@/api/orders'

const route = useRoute()
const router = useRouter()
const orderId = String(route.params.orderId)
const session = route.query.session
const payToken = String(route.query.token || '')   // 支付令牌由会话内"前往支付"链接携带

const amount = ref('')
const status = ref('pending')
const loading = ref('')
const loaded = ref(false)

onMounted(async () => {
  try {
    const d = await fetchOrderStatus(orderId)
    amount.value = d.amount ?? ''
    status.value = d.status ?? 'pending'
  } catch {
    /* 订单不存在时下方按钮仍可点，回调会报 40401 */
  } finally {
    loaded.value = true
  }
})

function back(paid) {
  if (session) {
    router.replace({ path: `/chat/${session}`, query: paid ? { paid: orderId } : {} })
  } else {
    router.replace('/')
  }
}

async function act(kind) {
  loading.value = kind
  try {
    if (kind === 'cancel') {
      // 取消订单走 37 号接口即可，不必再发支付回调
      await cancelOrder(orderId).catch(() => {})
      ElMessage.info('已取消支付')
      back(false)
      return
    }
    if (!payToken) {
      ElMessage.error('缺少支付令牌，请回到会话从支付卡片重新进入收银台')
      return
    }
    // B 端回调状态枚举：success | failed | cancelled | paid
    const d = await paymentCallback({
      order_id: orderId,
      status: kind === 'success' ? 'success' : 'failed',
      token: payToken,
    })
    status.value = d?.status ?? status.value

    if (kind === 'success') {
      ElMessage.success('支付成功')
      back(true)
    } else {
      ElMessage.error('支付失败，请重试')
    }
  } catch {
    /* http 层已提示 */
  } finally {
    loading.value = ''
  }
}
</script>

<template>
  <div class="pay-page">
    <div class="pay-card">
      <div class="brand">
        <span class="logo">🛡️</span>
        <span>模拟收银台</span>
      </div>

      <div v-if="status === 'paid'" class="state paid">该订单已支付完成</div>

      <div class="amount">
        <span class="lb">应付金额</span>
        <div class="num"><i>¥</i>{{ amount || '—' }}</div>
      </div>

      <div class="meta">
        <div><span>订单号</span><b>{{ orderId }}</b></div>
        <div><span>收款方</span><b>车险出单智能体（演示）</b></div>
      </div>

      <div class="actions">
        <el-button
          type="primary"
          size="large"
          :loading="loading === 'success'"
          :disabled="!!loading || status === 'paid'"
          @click="act('success')"
        >
          支付成功
        </el-button>
        <el-button
          size="large"
          :loading="loading === 'fail'"
          :disabled="!!loading || status === 'paid'"
          @click="act('fail')"
        >
          支付失败
        </el-button>
        <el-button
          size="large"
          text
          :loading="loading === 'cancel'"
          :disabled="!!loading || status === 'paid'"
          @click="act('cancel')"
        >
          取消
        </el-button>
      </div>

      <p class="tip">
        这是 A 端渲染的模拟支付页（契约 1 节）；点击后调用 20 号回调接口，
        成功后自动回到会话并触发出单。
      </p>
      <el-button v-if="status === 'paid'" size="small" @click="back(true)">返回会话</el-button>
    </div>
  </div>
</template>

<style scoped>
.pay-page {
  min-height: 100vh;
  display: grid;
  place-items: center;
  padding: 24px;
  background:
    radial-gradient(ellipse at 20% 0%, rgba(64, 118, 255, 0.18), transparent 55%),
    linear-gradient(160deg, #060b16, #0c1730 60%, #060b16);
  color: #dfe8ff;
}
.pay-card {
  width: min(460px, 100%);
  padding: 30px 30px 24px;
  border-radius: 20px;
  background: linear-gradient(165deg, rgba(33, 50, 86, 0.55), rgba(12, 20, 36, 0.6));
  border: 1px solid rgba(255, 255, 255, 0.14);
  box-shadow: 0 26px 60px rgba(0, 0, 0, 0.45);
  backdrop-filter: blur(18px);
  -webkit-backdrop-filter: blur(18px);
  text-align: center;
}
.brand {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  letter-spacing: 2px;
  color: rgba(190, 208, 240, 0.85);
}
.logo {
  font-size: 20px;
}
.amount {
  margin: 26px 0 20px;
}
.amount .lb {
  display: block;
  font-size: 13px;
  color: rgba(170, 192, 228, 0.7);
  margin-bottom: 6px;
}
.num {
  font-size: 42px;
  font-weight: 700;
  color: #ffd479;
  letter-spacing: 1px;
}
.num i {
  font-size: 20px;
  font-style: normal;
  margin-right: 4px;
}
.meta {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 14px 16px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.05);
  border: 1px solid rgba(255, 255, 255, 0.08);
  font-size: 13px;
}
.meta div {
  display: flex;
  justify-content: space-between;
}
.meta span {
  color: rgba(170, 192, 228, 0.7);
}
.meta b {
  font-weight: 500;
  color: #eaf1ff;
  font-family: ui-monospace, Consolas, monospace;
}
.state.paid {
  margin-top: 14px;
  padding: 8px;
  border-radius: 8px;
  font-size: 13px;
  color: #8ee07a;
  background: rgba(103, 194, 58, 0.12);
  border: 1px solid rgba(103, 194, 58, 0.3);
}
.actions {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: 22px 0 14px;
}
.actions .el-button {
  width: 100%;
  margin-left: 0;
}
.tip {
  font-size: 12px;
  line-height: 1.7;
  color: rgba(200, 216, 244, 0.88);
  margin: 10px 0 0;
}
</style>
