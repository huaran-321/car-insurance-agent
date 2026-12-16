<script setup>
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { useChatStore } from '@/stores/chat'

const props = defineProps({
  /** 单一证件的 doc_type，如 vehicle_license_front / id_card_back */
  docType: { type: String, default: 'vehicle_license_front' },
  /** 多选项下拉：[{ docType, label }]，用于聊天底部一次性选择证件类型 */
  options: { type: Array, default: () => [] },
  label: { type: String, default: '上传图片' },
})
const chat = useChatStore()
const input = ref(null)
const pendingDocType = ref(props.docType)

function pick(docType) {
  pendingDocType.value = docType
  input.value?.click()
}

async function onChange(e) {
  const files = Array.from(e.target.files || [])
  const docType = pendingDocType.value
  for (const f of files) {
    // 图片 ≤10MB、视频 ≤100MB（契约 9.5）
    const isVideo = /^video\//.test(f.type) || /\.(mp4|mov)$/i.test(f.name)
    const cap = isVideo ? 100 : 10
    if (f.size > cap * 1024 * 1024) {
      ElMessage.error(`${f.name} 超过 ${cap}MB 限制`)
      continue
    }
    await chat.uploadAndSend(f, docType)
  }
  e.target.value = ''
}

const uploading = computed(() => chat.uploading)
/** 验车材料允许视频（脱保验车常要求绕车视频） */
const accept = computed(() =>
  String(props.docType).startsWith('inspection')
    ? 'image/jpeg,image/png,image/webp,video/mp4'
    : 'image/jpeg,image/png,image/webp'
)
</script>

<template>
  <div class="upload">
    <input
      ref="input"
      type="file"
      :accept="accept"
      :multiple="!options.length"
      hidden
      @change="onChange"
    />

    <el-dropdown v-if="options.length" trigger="click" @command="pick">
      <el-button size="small" :loading="uploading">📎 {{ label }}</el-button>
      <template #dropdown>
        <el-dropdown-menu>
          <el-dropdown-item v-for="o in options" :key="o.docType" :command="o.docType">
            {{ o.label }}
          </el-dropdown-item>
        </el-dropdown-menu>
      </template>
    </el-dropdown>

    <el-button v-else size="small" :loading="uploading" @click="pick(docType)">
      📎 {{ label }}
    </el-button>

    <el-progress
      v-if="uploading"
      class="bar"
      :percentage="chat.uploadProgress"
      :stroke-width="4"
      :show-text="false"
    />
  </div>
</template>

<style scoped>
.upload {
  display: flex;
  align-items: center;
  gap: 8px;
}
.bar {
  width: 90px;
}
</style>
