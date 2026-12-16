<script setup>
import { computed, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import ChatCard from '@/components/chat/ChatCard.vue'
import UploadButton from '@/components/chat/UploadButton.vue'
import { useChatStore } from '@/stores/chat'

const props = defineProps({
  data: { type: Object, required: true },
})
const chat = useChatStore()
const loading = ref(false)
const done = ref(false)

/** 兼容真实后端字段：字段可能用 key，也可能用 name */
/** 字段键 → 中文标签（后端已带 label，这里再兜一层，避免裸键露出） */
const LABELS = {
  plate_number: '车牌号', plate: '车牌号', vin: '车架号', brand_model: '品牌型号', model: '车型',
  vehicle_type: '车辆类型', engine_no: '发动机号', register_date: '注册登记日期', use_nature: '使用性质',
  seat_count: '核定载客', purchase_price: '购置价', is_new_energy: '是否新能源', total_mass: '总质量',
  energy_type: '能源类型', file_no: '档案编号', owner_name: '车主姓名', id_name: '投保人姓名',
  id_no: '证件号码', phone: '手机号', insured_name: '被保险人姓名', insured_id_no: '被保险人证件号',
  relation: '与车主关系', address: '联系地址', email: '电子邮箱', coverages: '险种组合',
  szx_amount: '三者保额', jqx: '交强险', csx: '车损险', insurer: '承保公司', insurer_id: '承保公司',
  start_date: '起保日期', plan_text: '方案描述', claims: '上年出险次数', ncd: '无赔款优待系数',
  last_year_insurer: '上年承保公司', policy_no: '上年保单号', expired_date: '上年到期日',
}
const fields = (props.data.fields || []).map((f) => {
  const name = f.name ?? f.key
  const label = f.label && f.label !== name ? f.label : (LABELS[name] || name)
  return { ...f, name, label }
})

const form = reactive({})
fields.forEach((f) => {
  form[f.name] = f.value ?? ''
})

const isUpload = props.data.ask_style === 'upload'

/** 补材料指引：后端带 reason（哪项不合格）+ guidance（怎么拍） */
const reason = computed(() => props.data.reason || '')
const guide = computed(() => {
  const g = props.data.guidance
  if (!g) return []
  return Array.isArray(g) ? g.filter(Boolean) : [String(g)]
})
/** 验车材料（car_front_45 / vin_plate 等）走 submit_materials，不走去证照 OCR */
const MATERIAL = /^(inspection|material|car_|vin_|plate|video|photo)/

/** 后端要求 doc_type：行驶证 vehicle_license_front/_back，身份证 id_card_front/_back */
function resolveDocType(f) {
  const raw = String(f.name || '')
  if (MATERIAL.test(raw)) return `inspection_${raw}`
  if (/^(id_card|vehicle_license)_(front|back)$/.test(raw)) return raw
  const base = /id|身份/.test(raw) || /身份证/.test(f.label || '') ? 'id_card' : 'vehicle_license'
  const side = /反|背/.test(`${f.label || ''}${raw}`) ? 'back' : 'front'
  return `${base}_${side}`
}

const titleMap = {
  vehicle_info: '车辆信息确认',
  holder_info: '投保人信息',
  ocr_confirm: '识别结果确认',
}
const title = titleMap[props.data.form_type] || (isUpload ? '请上传证件' : '信息填写')
const disabled = () => done.value || props.data.__stale

function onSubmit() {
  const missing = fields.filter((f) => f.required && !String(form[f.name] ?? '').trim())
  if (missing.length) {
    ElMessage.warning(`请填写：${missing.map((m) => m.label).join('、')}`)
    return
  }
  loading.value = true
  chat.submitForm(props.data.form_type || 'ocr_confirm', { ...form })
  // 只解除按钮 loading；卡片是否禁用由后端新卡把旧卡标记 __stale 决定。
  // 以前无条件 done=true + 1.5s 定时器，后端报错时这张表单会永久点不动
  setTimeout(() => {
    loading.value = false
  }, 1500)
}
</script>

<template>
  <ChatCard :title="title" icon="📝" :tone="disabled() ? 'default' : 'warning'">
    <template #extra>
      <el-tag v-if="disabled()" size="small" type="info" effect="plain">已提交</el-tag>
      <el-tag v-else size="small" type="warning" effect="plain">待补充</el-tag>
    </template>

    <!-- 上传型：后端 ask_style=upload，逐项上传后自动 OCR 并继续 -->
    <div v-if="isUpload" class="uploads">
      <p v-if="reason" class="reason">
        <span v-if="data.retry" class="retry">上次材料未通过：</span>{{ reason }}
      </p>
      <div v-for="f in fields" :key="f.name" class="up-row">
        <span class="lb"><span v-if="f.required" class="req">*</span>{{ f.label }}</span>
        <UploadButton :doc-type="resolveDocType(f)" :label="`上传${f.label}`" />
      </div>
      <div v-if="guide.length" class="guide">
        <div class="g-title">拍摄要求（可逐张上传，齐全后自动重新核保）</div>
        <ol>
          <li v-for="(g, i) in guide" :key="i">{{ g }}</li>
        </ol>
      </div>
      <p class="hint">上传后系统自动识别，无需手动提交。</p>
    </div>

    <template v-else>
      <div class="fields">
        <div v-for="f in fields" :key="f.name" class="row">
          <label class="lb">
            <span v-if="f.required" class="req">*</span>{{ f.label }}
          </label>
          <el-input
            v-model="form[f.name]"
            size="small"
            :disabled="disabled()"
            :placeholder="f.missing ? 'OCR 未识别，请手动填写' : ''"
          />
        </div>
      </div>

      <div class="hint">
        一次最多追问 {{ data.max_ask || 3 }} 项 · 身份证/手机号仅用于实名校验，展示时脱敏
      </div>
    </template>

    <template v-if="!isUpload" #footer>
      <el-button
        type="primary"
        size="small"
        :loading="loading"
        :disabled="disabled()"
        @click="onSubmit"
      >
        提交
      </el-button>
    </template>
  </ChatCard>
</template>

<style scoped>
.fields {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(190px, 1fr));
  gap: 10px 16px;
}
.row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.uploads {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.up-row {
  display: flex;
  align-items: center;
  gap: 10px;
}
.lb {
  flex-shrink: 0;
  width: 84px;
  font-size: 13px;
  color: rgba(200, 215, 245, 0.85);
  text-align: right;
}
.req {
  color: #ff7875;
  margin-right: 2px;
}
.hint {
  margin-top: 12px;
  font-size: 12px;
  color: rgba(198, 214, 242, 0.85);
}
.reason {
  margin: 0 0 8px;
  font-size: 13px;
  line-height: 1.7;
  color: #ffd9a8;
}
.retry {
  font-weight: 600;
  color: #ffb86b;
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
:deep(.el-input__wrapper) {
  background: rgba(255, 255, 255, 0.06);
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.14);
}
:deep(.el-input__inner) {
  color: #eef4ff;
}
</style>
