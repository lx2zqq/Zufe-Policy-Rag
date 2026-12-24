<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import { createProcess, updateProcess } from '@/api/admin'
import type {
  ProcessChecklistCreatePayload,
  ProcessChecklistUpdatePayload,
} from '@/api/admin'
import { listNotices } from '@/api/notices'
import type { NoticeListItem } from '@/api/notices'
import { listPolicies } from '@/api/policies'
import type { PolicyListItem } from '@/api/policies'
import type { ProcessChecklistItem, ProcessStepsMode } from '@/api/processes'
import { errorMessage, isMissingField } from '@/utils/display'

const props = defineProps<{
  modelValue: boolean
  processItem: ProcessChecklistItem | null
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  saved: [item: ProcessChecklistItem, mode: 'create' | 'edit']
}>()

const saving = ref(false)
const formError = ref('')

type StepsModeValue = 'auto' | ProcessStepsMode

const form = reactive<{
  process_name: string
  category: string
  stepsText: string
  stepsMode: StepsModeValue
  materials: string
  location: string
  deadline: string
  basis_clauses: string
  source_doc_ids: number[]
  source_notice_ids: number[]
}>({
  process_name: '',
  category: '',
  stepsText: '',
  stepsMode: 'auto',
  materials: '',
  location: '',
  deadline: '',
  basis_clauses: '',
  source_doc_ids: [],
  source_notice_ids: [],
})

const policyResults = ref<PolicyListItem[]>([])
const noticeResults = ref<NoticeListItem[]>([])
const policyLabels = reactive<Record<number, string>>({})
const noticeLabels = reactive<Record<number, string>>({})
const searchingPolicies = ref(false)
const searchingNotices = ref(false)
let policySearchSeq = 0
let noticeSearchSeq = 0

const isEdit = computed(() => Boolean(props.processItem))

const policyOptions = computed(() => {
  const options = new Map<number, string>()
  for (const policy of policyResults.value) {
    options.set(policy.id, policyOptionLabel(policy))
  }
  for (const docId of form.source_doc_ids) {
    if (!options.has(docId)) {
      options.set(docId, policyLabels[docId] ?? '政策记录')
    }
  }
  return Array.from(options, ([id, label]) => ({ id, label }))
})

const noticeOptions = computed(() => {
  const options = new Map<number, string>()
  for (const notice of noticeResults.value) {
    options.set(notice.id, noticeOptionLabel(notice))
  }
  for (const noticeId of form.source_notice_ids) {
    if (!options.has(noticeId)) {
      options.set(noticeId, noticeLabels[noticeId] ?? '通知记录')
    }
  }
  return Array.from(options, ([id, label]) => ({ id, label }))
})

watch(
  () => [props.modelValue, props.processItem?.id] as const,
  ([visible]) => {
    if (!visible) {
      return
    }
    hydrateForm()
    formError.value = ''
    void searchPolicies('')
    void searchNotices('')
  },
)

function policyOptionLabel(policy: PolicyListItem): string {
  const number = policy.doc_number ? ` · ${policy.doc_number}` : ''
  return `${policy.title}${number}`
}

function noticeOptionLabel(notice: NoticeListItem): string {
  const date = notice.publish_date ? ` · ${notice.publish_date.slice(0, 10)}` : ''
  return `${notice.title}${date}`
}

function hydrateForm(): void {
  for (const key of Object.keys(policyLabels)) {
    delete policyLabels[Number(key)]
  }
  for (const key of Object.keys(noticeLabels)) {
    delete noticeLabels[Number(key)]
  }
  policyResults.value = []
  noticeResults.value = []

  const item = props.processItem
  if (!item) {
    form.process_name = ''
    form.category = ''
    form.stepsText = ''
    form.stepsMode = 'auto'
    form.materials = ''
    form.location = ''
    form.deadline = ''
    form.basis_clauses = ''
    form.source_doc_ids = []
    form.source_notice_ids = []
    return
  }
  form.process_name = item.process_name
  form.category = item.category ?? ''
  form.stepsText = item.steps.steps
    .filter((step) => !isMissingField(step))
    .join('\n')
  form.stepsMode =
    item.steps.steps_mode === 'ordered' || item.steps.steps_mode === 'category'
      ? item.steps.steps_mode
      : 'auto'
  form.materials = isMissingField(item.steps.materials) ? '' : item.steps.materials
  form.location = isMissingField(item.steps.location) ? '' : item.steps.location
  form.deadline = isMissingField(item.steps.deadline) ? '' : item.steps.deadline
  form.basis_clauses = isMissingField(item.steps.basis_clauses)
    ? ''
    : item.steps.basis_clauses
  form.source_doc_ids = [...item.source_doc_ids]
  form.source_notice_ids = [...item.source_notice_ids]
  for (const link of item.source_docs) {
    policyLabels[link.id] = link.title
  }
  for (const link of item.source_notices) {
    noticeLabels[link.id] = link.title
  }
  for (const docId of form.source_doc_ids) {
    policyLabels[docId] ??= '已失效的政策记录'
  }
  for (const noticeId of form.source_notice_ids) {
    noticeLabels[noticeId] ??= '已失效的通知记录'
  }
}

async function searchPolicies(keyword: string): Promise<void> {
  const seq = ++policySearchSeq
  searchingPolicies.value = true
  try {
    const response = await listPolicies({
      keyword: keyword.trim() || undefined,
      page_size: 50,
    })
    if (seq !== policySearchSeq) {
      return
    }
    policyResults.value = response.items
    for (const policy of response.items) {
      policyLabels[policy.id] = policyOptionLabel(policy)
    }
  } catch {
    if (seq === policySearchSeq) {
      policyResults.value = []
    }
  } finally {
    if (seq === policySearchSeq) {
      searchingPolicies.value = false
    }
  }
}

async function searchNotices(keyword: string): Promise<void> {
  const seq = ++noticeSearchSeq
  searchingNotices.value = true
  try {
    const response = await listNotices({
      keyword: keyword.trim() || undefined,
      page_size: 50,
      exclude_calendar: true,
      only_active: false,
      semester_only: false,
    })
    if (seq !== noticeSearchSeq) {
      return
    }
    noticeResults.value = response.items
    for (const notice of response.items) {
      noticeLabels[notice.id] = noticeOptionLabel(notice)
    }
  } catch {
    if (seq === noticeSearchSeq) {
      noticeResults.value = []
    }
  } finally {
    if (seq === noticeSearchSeq) {
      searchingNotices.value = false
    }
  }
}

function buildPayload(): ProcessChecklistCreatePayload {
  return {
    process_name: form.process_name.trim(),
    category: form.category.trim() || null,
    steps: form.stepsText
      .split('\n')
      .map((step) => step.trim())
      .filter(Boolean),
    steps_mode: form.stepsMode === 'auto' ? null : form.stepsMode,
    materials: form.materials.trim() || null,
    location: form.location.trim() || null,
    deadline: form.deadline.trim() || null,
    basis_clauses: form.basis_clauses.trim() || null,
    source_doc_ids: Array.from(new Set(form.source_doc_ids)),
    source_notice_ids: Array.from(new Set(form.source_notice_ids)),
  }
}

function closeDialog(): void {
  if (saving.value) {
    return
  }
  emit('update:modelValue', false)
}

async function submitProcess(): Promise<void> {
  if (saving.value) {
    return
  }
  formError.value = ''
  if (!form.process_name.trim()) {
    formError.value = '流程名称不能为空'
    return
  }
  saving.value = true
  try {
    const payload = buildPayload()
    const saved = props.processItem
      ? await updateProcess(
          props.processItem.id,
          payload as ProcessChecklistUpdatePayload,
        )
      : await createProcess(payload)
    ElMessage.success(props.processItem ? '办事清单已更新' : '办事清单已新增')
    emit('update:modelValue', false)
    emit('saved', saved, props.processItem ? 'edit' : 'create')
  } catch (error) {
    formError.value = errorMessage(error, '办事清单保存失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    :title="isEdit ? '编辑办事清单' : '新建办事清单'"
    width="min(760px, 94vw)"
    class="admin-dialog"
    append-to-body
    destroy-on-close
    :close-on-click-modal="!saving"
    :close-on-press-escape="!saving"
    :show-close="!saving"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="process-form">
      <label class="form-field">
        <span>流程名称</span>
        <el-input v-model="form.process_name" maxlength="200" placeholder="如 缓考申请" />
      </label>

      <label class="form-field">
        <span>分类</span>
        <el-input v-model="form.category" maxlength="100" placeholder="如 教学事务" />
      </label>

      <label class="form-field">
        <span>步骤展示方式</span>
        <el-select v-model="form.stepsMode" aria-label="步骤展示方式">
          <el-option label="自动识别" value="auto" />
          <el-option label="顺序步骤（带阶段标签）" value="ordered" />
          <el-option label="按类别说明（适用对象/情形）" value="category" />
        </el-select>
        <small class="field-hint">
          时间或流程节点按顺序步骤展示；本科生/研究生等并列口径按类别展示。
        </small>
      </label>

      <label class="form-field is-wide">
        <span>办理步骤（每行一步）</span>
        <el-input
          v-model="form.stepsText"
          type="textarea"
          :rows="6"
          resize="none"
          placeholder="第一行填写第一步，第二行填写第二步……"
        />
      </label>

      <label class="form-field">
        <span>申请材料</span>
        <el-input
          v-model="form.materials"
          type="textarea"
          :rows="2"
          resize="none"
          placeholder="未找到可留空"
        />
      </label>

      <label class="form-field">
        <span>办理地点</span>
        <el-input
          v-model="form.location"
          type="textarea"
          :rows="2"
          resize="none"
          placeholder="未找到可留空"
        />
      </label>

      <label class="form-field">
        <span>办理时限</span>
        <el-input
          v-model="form.deadline"
          type="textarea"
          :rows="2"
          resize="none"
          placeholder="未找到可留空"
        />
      </label>

      <label class="form-field">
        <span>依据条款</span>
        <el-input
          v-model="form.basis_clauses"
          type="textarea"
          :rows="2"
          resize="none"
          placeholder="未找到可留空"
        />
      </label>

      <div class="form-field is-wide">
        <span>关联政策</span>
        <el-select
          v-model="form.source_doc_ids"
          multiple
          filterable
          remote
          reserve-keyword
          collapse-tags
          collapse-tags-tooltip
          :remote-method="searchPolicies"
          :loading="searchingPolicies"
          placeholder="搜索并选择关联政策"
          no-data-text="未找到匹配的政策"
          aria-label="关联政策"
        >
          <el-option
            v-for="option in policyOptions"
            :key="option.id"
            :label="option.label"
            :value="option.id"
          />
        </el-select>
        <small class="field-hint">输入政策标题或文号搜索，可多选。</small>
      </div>

      <div class="form-field is-wide">
        <span>关联通知</span>
        <el-select
          v-model="form.source_notice_ids"
          multiple
          filterable
          remote
          reserve-keyword
          collapse-tags
          collapse-tags-tooltip
          :remote-method="searchNotices"
          :loading="searchingNotices"
          placeholder="搜索并选择关联通知"
          no-data-text="未找到匹配的通知"
          aria-label="关联通知"
        >
          <el-option
            v-for="option in noticeOptions"
            :key="option.id"
            :label="option.label"
            :value="option.id"
          />
        </el-select>
        <small class="field-hint">输入通知标题搜索，可多选。</small>
      </div>
    </div>

    <p v-if="formError" class="form-error">{{ formError }}</p>

    <template #footer>
      <div class="dialog-footer">
        <el-button :disabled="saving" @click="closeDialog">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submitProcess">
          保存
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.process-form {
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

.field-hint {
  color: var(--ink-muted);
  font-size: 12px;
  line-height: 1.5;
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
  .process-form {
    grid-template-columns: 1fr;
  }
}
</style>
