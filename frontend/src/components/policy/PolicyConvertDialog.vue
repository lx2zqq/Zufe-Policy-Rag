<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import { convertPolicyToNotice } from '@/api/admin'
import type { ContentConversionResponse, PolicyToNoticeRequest } from '@/api/admin'
import type { NoticeSourcePortal, NoticeType } from '@/api/notices'
import type { PolicyListItem } from '@/api/policies'
import {
  NOTICE_TYPE_LABELS,
  SOURCE_PORTAL_OPTIONS,
  errorMessage,
  sanitizeAdminWarning,
} from '@/utils/display'

type SelectableNoticeType = Exclude<NoticeType, 'guide'>

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    policy: PolicyListItem | null
    relationCount?: number
    chunkCount?: number
  }>(),
  {
    relationCount: 0,
    chunkCount: 0,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  converted: [response: ContentConversionResponse]
}>()

const noticeTypeOptions: Array<{ value: SelectableNoticeType; label: string }> = [
  { value: 'notice', label: NOTICE_TYPE_LABELS.notice },
  { value: 'calendar', label: NOTICE_TYPE_LABELS.calendar },
]
const portalOptions = SOURCE_PORTAL_OPTIONS

const saving = ref(false)
const formError = ref('')

const form = reactive<{
  notice_type: SelectableNoticeType
  source_portal: NoticeSourcePortal
  source_url: string
  is_pinned: boolean
  keep_forever: boolean
}>({
  notice_type: 'notice',
  source_portal: 'open',
  source_url: '',
  is_pinned: false,
  keep_forever: true,
})

const needsSourceUrl = computed(() => {
  const target = props.policy
  return Boolean(target && !target.source_url && !target.attachment_url)
})

watch(
  () => [props.modelValue, props.policy?.id] as const,
  ([visible]) => {
    if (!visible || !props.policy) {
      return
    }
    form.notice_type = 'notice'
    form.source_portal = props.policy.source_portal
    form.source_url = props.policy.source_url ?? props.policy.attachment_url ?? ''
    form.is_pinned = false
    form.keep_forever = true
    formError.value = ''
  },
)

function closeDialog(): void {
  if (saving.value) {
    return
  }
  emit('update:modelValue', false)
}

async function submitConvert(): Promise<void> {
  const target = props.policy
  if (!target || saving.value) {
    return
  }
  const sourceUrl = form.source_url.trim()
  if (!sourceUrl && !target.source_url && !target.attachment_url) {
    formError.value = '原政策缺少原文链接，请补填来源网址'
    return
  }
  if (sourceUrl && !/^https?:\/\//i.test(sourceUrl)) {
    formError.value = '来源网址需以 http:// 或 https:// 开头'
    return
  }

  const payload: PolicyToNoticeRequest = {
    notice_type: form.notice_type,
    source_portal: form.source_portal,
    is_pinned: form.is_pinned,
    keep_forever: form.keep_forever,
  }
  if (sourceUrl) {
    payload.source_url = sourceUrl
  }

  saving.value = true
  formError.value = ''
  try {
    const response = await convertPolicyToNotice(target.id, payload)
    const checklistNote = response.migrated_checklists.length
      ? `，已同步迁移 ${response.migrated_checklists.length} 项办事清单引用`
      : ''
    ElMessage.success(`已转为通知${checklistNote}`)
    const warnings = (response.warnings ?? [])
      .map(sanitizeAdminWarning)
      .filter(Boolean)
    if (warnings.length) {
      ElMessage.warning(warnings.join('；'))
    }
    emit('update:modelValue', false)
    emit('converted', response)
  } catch (error) {
    formError.value = errorMessage(error, '政策转为通知失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="转为通知"
    width="min(580px, 94vw)"
    class="admin-dialog"
    append-to-body
    destroy-on-close
    :close-on-click-modal="!saving"
    :close-on-press-escape="!saving"
    :show-close="!saving"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <p v-if="policy" class="convert-lead">
      将《{{ policy.title }}》转为通知后，原政策及其条款记录将被移除。
    </p>

    <div class="convert-form">
      <div class="form-field">
        <span>通知类型</span>
        <el-select v-model="form.notice_type" aria-label="通知类型">
          <el-option
            v-for="option in noticeTypeOptions"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
      </div>

      <div class="form-field">
        <span>来源站点</span>
        <el-select v-model="form.source_portal" aria-label="来源站点">
          <el-option
            v-for="option in portalOptions"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
      </div>

      <label class="form-field is-wide">
        <span>{{ needsSourceUrl ? '来源网址（必填）' : '来源网址' }}</span>
        <el-input
          v-model="form.source_url"
          type="url"
          placeholder="https://..."
        />
      </label>

      <div class="check-row is-wide">
        <el-checkbox v-model="form.keep_forever">
          设为长期有效（不随学年归档，转后保留在本学期列表）
        </el-checkbox>
        <el-checkbox v-model="form.is_pinned">
          列表置顶（排在通知列表最前）
        </el-checkbox>
      </div>
    </div>

    <div v-if="relationCount > 0" class="warning-box">
      <p>
        该政策存在 {{ relationCount }} 条版本关系，转换后相关版本关系将一并移除。
      </p>
    </div>

    <p v-if="formError" class="form-error">{{ formError }}</p>

    <template #footer>
      <div class="dialog-footer">
        <el-button :disabled="saving" @click="closeDialog">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submitConvert">
          确认转换
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.convert-lead {
  margin: 0 0 12px;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.7;
}

.convert-form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.is-wide {
  grid-column: 1 / -1;
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.form-field > span {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.05em;
}

.form-field :deep(.el-select) {
  width: 100%;
}

.form-field :deep(.el-input__wrapper),
.form-field :deep(.el-select__wrapper) {
  min-height: 34px;
  border-radius: var(--radius-sm);
  font-size: 13px;
}

.check-row {
  display: flex;
  flex-direction: column;
  gap: 6px;
  align-items: flex-start;
}

.check-row :deep(.el-checkbox) {
  margin-right: 0;
  height: auto;
  white-space: normal;
}

.warning-box {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 11px;
  margin-top: 12px;
  color: #8a4b08;
  background: var(--amber-faint);
  border: 1px solid rgba(180, 83, 9, 0.16);
  border-radius: 8px;
  font-size: 12.5px;
  line-height: 1.55;
}

.warning-box p {
  margin: 0;
}

.form-error {
  padding: 9px 11px;
  margin: 12px 0 0;
  color: var(--cinnabar);
  background: rgba(184, 59, 42, 0.04);
  border-left: 2px solid var(--cinnabar);
  font-size: 13px;
}

.dialog-footer {
  display: flex;
  justify-content: flex-end;
  gap: 7px;
}

@media (max-width: 620px) {
  .convert-form {
    grid-template-columns: 1fr;
  }
}
</style>
