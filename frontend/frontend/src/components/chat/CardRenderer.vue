<script setup>
import { computed } from 'vue'
import FieldCard from '@/components/cards/FieldCard.vue'
import OcrCard from '@/components/cards/OcrCard.vue'
import PlanCard from '@/components/cards/PlanCard.vue'
import QuoteCard from '@/components/cards/QuoteCard.vue'
import UnderwritingCard from '@/components/cards/UnderwritingCard.vue'
import PolicyCard from '@/components/cards/PolicyCard.vue'
import PaymentCard from '@/components/cards/PaymentCard.vue'
import HandoffCard from '@/components/cards/HandoffCard.vue'

const MAP = {
  field: FieldCard,
  ocr: OcrCard,
  plan: PlanCard,
  quote: QuoteCard,
  underwriting: UnderwritingCard,
  policy: PolicyCard,
  payment: PaymentCard,
  handoff: HandoffCard,
}

const props = defineProps({
  type: { type: String, required: true },
  data: { type: Object, required: true },
})
const comp = computed(() => MAP[props.type])
</script>

<template>
  <component :is="comp" v-if="comp" :data="data" />
  <div v-else class="unknown">暂不支持的卡片类型：{{ type }}</div>
</template>

<style scoped>
.unknown {
  padding: 10px 14px;
  border-radius: 10px;
  font-size: 12px;
  color: rgba(190, 208, 240, 0.7);
  background: rgba(255, 255, 255, 0.05);
}
</style>
