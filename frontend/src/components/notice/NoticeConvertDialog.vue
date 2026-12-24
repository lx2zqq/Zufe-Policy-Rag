<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import { convertNoticeToPolicy } from '@/api/admin'
import type { ContentConversionResponse, NoticeToPolicyRequest } from '@/api/admin'
import type { NoticeListItem } from '@/api/notices'
import { getPolicyMeta } from '@/api/policies'
import type { PolicySourcePortal, PolicyStatus } from '@/api/policies'
import GradeScopeInput from '@/components/admin/GradeScopeInput.vue'
import {
  POLICY_STATUS_LABELS,
  SOURCE_PORTAL_OPTIONS,
  errorMessage,
  sanitizeAdminWarning,
} from '@/utils/display'

const props = defineProps<{
  modelValue: boolean
  notice: NoticeListItem | null
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  converted: [response: ContentConversionResponse]
}>()

const sourceOptions = SOURCE_PORTAL_OPTIONS
const statusOptions: Array<{ value: PolicyStatus | ''; label: string }> = [
  { value: '', label: '自动判定' },
  { value: 'effective', label: POLICY_STATUS_LABELS.effective },
  { value: 'repealed', label: POLICY_STATUS_LABELS.repealed },
  { value: 'pending_review', label: POLICY_STATUS_LABELS.pending_review },
]

const policyCategories = ref<string[]>([])
const saving = ref(false)
const formError = ref('')

const form = reactive<{
  source_portal: PolicySourcePortal
  category: string
  status: PolicyStatus | ''
  applicable_grades: string[]
}>({
  source_portal: 'jwc',
  category: '',
  status: '',
  applicable_grades: [],
})

const hasContent = computed(() => Boolean(props.notice?.content?.trim()))

watch(
  () => [props.modelValue, props.notice?.id] as const,
  ([visible]) => {
    if (!visible || !props.notice) {
      return
    }
    form.source_portal = props.notice.source_portal
    form.category = ''
    form.status = ''
    form.applicable_grades = []
    formError.value = props.notice.content?.trim()
      ? ''
      : '该通知正文为空，暂不能转为政策'
    void loadCategories()
  },
)

async function loadCategories(): Promise<void> {
  try {
    const meta = await getPolicyMeta()
    policyCategories.value = meta.categories
  } catch {
    // 分类候选加载失败不阻塞转换。
  }
}

function closeDialog(): void {
  if (saving.value) {
    return
  }
  emit('update:modelValue', false)
}

async function submitConvert(): Promise<void> {
  const target = props.notice
  if (!target || saving.value) {
    return
  }
  if (!target.content?.trim()) {
    formError.value = '该通知正文为空，暂不能转为政策'
    return
  }

  const payload: NoticeToPolicyRequest = {
    source_portal: form.source_portal,
  }
  const category = form.category.trim()
  if (category) {
    payload.category = category
  }
  if (form.status) {
    payload.status = form.status
  }
  if (form.applicable_grades.length) {
    payload.applicable_grades = [...form.applicable_grades]
  }

  saving.value = true
  formError.value = ''
  try {
    const response = await convertNoticeToPolicy(target.id, payload)
    const checklistNote = response.migrated_checklists.length
      ? `，已同步迁移 ${response.migrated_checklists.length} 项办事清单引用`
      : ''
    ElMessage.success(`已转为政策${checklistNote}`)
    const warnings = (response.warnings ?? [])
      .map(sanitizeAdminWarning)
      .filter(Boolean)
    if (warnings.length) {
      ElMessage.warning(warnings.join('；'))
    }
    emit('update:modelValue', false)
    emit('converted', response)
  } catch (error) {
    formError.value = errorMessage(error, '通知转为政策失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="转为政策"
    width="min(620px, 94vw)"
    class="admin-dialog"
    append-to-body
    destroy-on-close
    :close-on-click-modal="!saving"
    :close-on-press-escape="!saving"
    :show-close="!saving"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <p v-if="notice" class="convert-lead">
      将「{{ notice.title }}」转为政策后，原通知记录将被移除，且后续同步不会重新拉取该链接。
    </p>

    <div class="convert-form">
      <div class="form-field">
        <span>来源站点</span>
        <el-select v-model="form.source_portal" aria-label="来源站点">
          <el-option
            v-for="option in sourceOptions"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
      </div>

      <div class="form-field">
        <span>效力状态</span>
        <el-select v-model="form.status" placeholder="自动判定" aria-label="效力状态">
          <el-option
            v-for="option in statusOptions"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
      </div>

      <div class="form-field is-wide">
        <span>分类</span>
        <el-select
          v-model="form.category"
          filterable
          allow-create
          default-first-option
          clearable
          placeholder="选择或新建分类"
        >
          <el-option
            v-for="category in policyCategories"
            :key="category"
            :label="category"
            :value="category"
          />
        </el-select>
      </div>

      <div class="form-field is-wide">
        <span>适用年级</span>
        <GradeScopeInput
          v-model="form.applicable_grades"
          placeholder="留空则从正文自动识别"
        />
      </div>
    </div>

    <p v-if="formError" class="form-error">{{ formError }}</p>

    <template #footer>
      <div class="dialog-footer">
        <el-button :disabled="saving" @click="closeDialog">取消</el-button>
        <el-button
          type="primary"
          :loading="saving"
          :disabled="!hasContent"
          @click="submitConvert"
        >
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
