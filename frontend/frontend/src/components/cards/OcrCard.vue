<script setup>
import ChatCard from '@/components/chat/ChatCard.vue'

defineProps({
  data: { type: Object, required: true },
})

const keyLabels = {
  plate: '车牌号',
  vin: '车架号',
  model: '品牌型号',
  register_date: '注册日期',
  use_nature: '使用性质',
  seat_count: '座位数',
  purchase_price: '购置价',
  owner: '车主姓名',
  owner_name: '车主姓名',
  engine_no: '发动机号',
  id_no: '身份证号',
  phone: '手机号',
  vehicle_type: '车辆类型',
  authority: '签发机关',
  valid_from: '有效期起',
  valid_until: '有效期止',
  name: '姓名',
  gender: '性别',
  nation: '民族',
  birth: '出生日期',
  address: '住址',
}

function labelOf(k) {
  return keyLabels[k] || k
}
function valueOf(k, v) {
  if (k === 'purchase_price' && v) return `${v} 元`
  return v
}
</script>

<template>
  <ChatCard title="证件识别结果" icon="🔍">
    <template #extra>
      <el-tag size="small" type="success" effect="plain">请核对</el-tag>
    </template>
    <div class="chips">
      <div v-for="(v, k) in data.fields" :key="k" class="chip">
        <span class="k">{{ labelOf(k) }}</span>
        <span class="v">{{ valueOf(k, v) }}</span>
        <span v-if="data.confidence?.[k]" class="c">
          {{ Math.round(data.confidence[k] * 100) }}%
        </span>
      </div>
    </div>
    <p class="tip">识别结果已回填至下方表单，如有错误请直接修改后再提交。</p>
  </ChatCard>
</template>

<style scoped>
.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.chip {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.06);
  border: 1px solid rgba(255, 255, 255, 0.1);
  font-size: 12px;
}
.chip .k {
  color: rgba(170, 192, 228, 0.75);
}
.chip .v {
  color: #eaf1ff;
}
.chip .c {
  color: #67c23a;
  font-size: 11px;
}
.tip {
  margin: 10px 0 0;
  font-size: 12px;
  color: rgba(200, 216, 244, 0.9);
}
</style>
