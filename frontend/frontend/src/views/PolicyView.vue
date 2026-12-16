<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { fetchPolicy, openPolicyPdf } from '@/api/policies'
import { coverageName, amountLabel } from '@/constants/coverages'
import { maskIdCard } from '@/utils/mask'

const route = useRoute()
const router = useRouter()
const orderId = String(route.params.orderId)
const data = ref(null)
const loading = ref(true)
const error = ref('')

onMounted(async () => {
  try {
    data.value = await fetchPolicy(orderId)
  } catch {
    error.value = '保单不存在，可能尚未完成支付'
  } finally {
    loading.value = false
  }
})

const downloadPdf = () => openPolicyPdf(orderId)
const fmtDate = (iso) => (iso ? String(iso).slice(0, 10) : '—')
// B 保单 detail_json：insurer 是 {id,name}，保费在 premium.total，保期在 period.start_at/end_at
const insurerName = computed(() => data.value?.insurer?.name || data.value?.insurer || '—')
const totalPremium = computed(() => data.value?.premium?.total ?? data.value?.total ?? '—')
const startAt = computed(() => data.value?.period?.start_at ?? data.value?.start_at)
const endAt = computed(() => data.value?.period?.end_at ?? data.value?.end_at)
const doPrint = () => window.print()
</script>

<template>
  <div class="policy-page">
    <div class="toolbar no-print">
      <el-button size="small" @click="router.back()">← 返回</el-button>
      <span class="doc-title">电子保单</span>
      <div class="right">
        <el-button size="small" @click="doPrint">打印</el-button>
        <el-button size="small" type="primary" @click="downloadPdf">
          下载 PDF
        </el-button>
      </div>
    </div>

    <div v-if="loading" class="center no-print"><el-icon class="is-loading"><Loading /></el-icon></div>
    <el-empty v-else-if="error" :description="error" class="no-print" />

    <article v-else class="paper">
      <header class="doc-hd">
        <div>
          <h1>机动车保险单</h1>
          <p class="sub">{{ insurerName }}</p>
        </div>
        <div class="pno">
          <span>保单号</span>
          <b>{{ data.policy_no }}</b>
        </div>
      </header>

      <section class="block">
        <h2>投保人与被保险人</h2>
        <div class="grid">
          <div><span>投保人</span>{{ data.holder?.name }}</div>
          <div><span>证件号</span>{{ maskIdCard(data.holder?.id_number) }}</div>
          <div><span>被保险人</span>{{ data.insured?.name }}</div>
          <div><span>与被保人关系</span>{{ data.insured?.relation || '本人' }}</div>
        </div>
      </section>

      <section class="block">
        <h2>保险车辆</h2>
        <div class="grid">
          <div><span>车牌号</span>{{ data.vehicle?.plate }}</div>
          <div><span>品牌型号</span>{{ data.vehicle?.model }}</div>
          <div><span>车架号</span>{{ data.vehicle?.vin }}</div>
          <div><span>使用性质</span>{{ data.vehicle?.use_nature }}</div>
          <div><span>注册日期</span>{{ fmtDate(data.vehicle?.register_date) }}</div>
          <div><span>座位数</span>{{ data.vehicle?.seat_count }}</div>
        </div>
      </section>

      <section class="block">
        <h2>险种明细</h2>
        <table class="tbl">
          <thead>
            <tr><th>险种</th><th class="r">保额</th><th class="r">保费(元)</th></tr>
          </thead>
          <tbody>
            <tr v-for="i in data.items" :key="i.code">
              <td>{{ i.coverage || coverageName(i.code) }}</td>
              <td class="r">{{ i.amount ? amountLabel(i.amount) : '—' }}</td>
              <td class="r">{{ i.premium }}</td>
            </tr>
          </tbody>
          <tfoot>
            <tr>
              <td colspan="2">保费合计</td>
              <td class="r strong">¥{{ totalPremium }}</td>
            </tr>
          </tfoot>
        </table>
      </section>

      <section class="block">
        <h2>保险期间</h2>
        <div class="grid">
          <div><span>起保时间</span>{{ fmtDate(startAt) }}</div>
          <div><span>止保时间</span>{{ fmtDate(endAt) }}</div>
          <div><span>出单时间</span>{{ fmtDate(data.issued_at) }}</div>
          <div><span>订单号</span>{{ data.order_id }}</div>
        </div>
      </section>

      <section v-if="(data.special_terms && data.special_terms.length) || (data.clauses && data.clauses.length)"
               class="block">
        <h2>后续维护条款</h2>
        <div class="clauses">
          <p v-for="(t, i) in data.special_terms || []" :key="'sp' + i"><b>特别约定</b>：{{ t }}</p>
          <p v-for="(t, i) in data.clauses || []" :key="'cl' + i">· {{ t }}</p>
        </div>
      </section>

      <footer class="doc-ft">
        本保单为教学演示系统生成，不具真实保险效力。
      </footer>
    </article>
  </div>
</template>

<style scoped>
.clauses p {
  margin: 0 0 6px;
  font-size: 13px;
  line-height: 1.7;
  color: #33415c;
}
.policy-page {
  min-height: 100vh;
  padding: 20px;
  background: #0a1120;
}
.toolbar {
  max-width: 780px;
  margin: 0 auto 14px;
  display: flex;
  align-items: center;
  gap: 12px;
  color: #cfdcf7;
}
.doc-title {
  flex: 1;
  font-size: 15px;
  letter-spacing: 2px;
}
.center {
  display: grid;
  place-items: center;
  height: 40vh;
  color: #8ab4ff;
}
.paper {
  max-width: 780px;
  margin: 0 auto;
  padding: 36px 40px;
  border-radius: 6px;
  background: #fff;
  color: #1c2333;
  box-shadow: 0 20px 60px rgba(0, 0, 0, 0.45);
  font-size: 13px;
  line-height: 1.8;
}
.doc-hd {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  padding-bottom: 16px;
  border-bottom: 2px solid #1c2333;
}
.doc-hd h1 {
  margin: 0;
  font-size: 22px;
  letter-spacing: 3px;
}
.sub {
  margin: 4px 0 0;
  color: #5a6479;
}
.pno {
  text-align: right;
}
.pno span {
  display: block;
  font-size: 12px;
  color: #5a6479;
}
.pno b {
  font-family: ui-monospace, Consolas, monospace;
  letter-spacing: 1px;
}
.block {
  margin-top: 22px;
}
.block h2 {
  font-size: 13px;
  letter-spacing: 2px;
  color: #1c2333;
  padding-left: 8px;
  border-left: 3px solid #2f5fe0;
  margin: 0 0 10px;
}
.grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 6px 24px;
}
.grid div {
  display: flex;
  gap: 10px;
}
.grid span {
  width: 96px;
  flex-shrink: 0;
  color: #5a6479;
}
.tbl {
  width: 100%;
  border-collapse: collapse;
}
.tbl th,
.tbl td {
  padding: 7px 8px;
  border: 1px solid #d7dbe3;
}
.tbl th {
  background: #f2f5fa;
  font-weight: 500;
  text-align: left;
}
.tbl .r {
  text-align: right;
}
.tbl tfoot td {
  background: #f8fafd;
}
.strong {
  font-weight: 700;
  color: #b3342c;
}
.doc-ft {
  margin-top: 28px;
  padding-top: 12px;
  border-top: 1px dashed #c3c9d4;
  font-size: 12px;
  color: #7a8398;
  text-align: center;
}
@media print {
  .no-print {
    display: none !important;
  }
  .policy-page {
    padding: 0;
    background: #fff;
  }
  .paper {
    box-shadow: none;
    max-width: none;
    padding: 0;
  }
}
</style>
