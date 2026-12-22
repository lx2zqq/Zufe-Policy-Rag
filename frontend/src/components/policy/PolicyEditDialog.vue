<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { reactive, ref, watch } from 'vue'

import { patchPolicy } from '@/api/admin'
import type { PolicyUpdateRequest } from '@/api/admin'
import type { PolicyListItem, PolicySourcePortal, PolicyStatus } from '@/api/policies'
import { getPolicyMeta } from '@/api/policies'
import GradeScopeInput from '@/components/admin/GradeScopeInput.vue'
import {
  POLICY_STATUS_LABELS,
  SOURCE_PORTAL_OPTIONS,
  errorMessage,
} from '@/utils/display'

const props = defineProps<{
  modelValue: boolean
  policy: PolicyListItem | null
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  updated: [document: PolicyListItem]
}>()

const STUDENT_TYPE_CHOICES = ['all', '本科生', '研究生', '硕士研究生', '博士研究生']
const sourceOptions = SOURCE_PORTAL_OPTIONS
const statusOptions: Array<{ value: PolicyStatus; label: string }> = [
  { value: 'effective', label: POLICY_STATUS_LABELS.effective },
  { value: 'repealed', label: POLICY_STATUS_LABELS.repealed },
  { value: 'pending_review', label: POLICY_STATUS_LABELS.pending_review },
]

const policyCategories = ref<string[]>([])
const saving = ref(false)
const editError = ref('')
let studentTypesPrevious: string[] = []

const form = reactive<{
  title: string
  doc_number: string
  category: string
  source_portal: PolicySourcePortal
  source_url: string
  issue_date: string
  effective_date: string
  status: PolicyStatus
  applicable_grades: string[]
  applicable_student_types: string[]
}>({
  title: '',
  doc_number: '',
  category: '',
  source_portal: 'open',
  source_url: '',
  issue_date: '',
  effective_date: '',
  status: 'effective',
  applicable_grades: [],
  applicable_student_types: [],
})

watch(
  () => [props.modelValue, props.policy?.id] as const,
  ([visible]) => {
    if (!visible || !props.policy) {
      return
    }
    hydrateForm(props.policy)
    editError.value = ''
    void loadCategories()
  },
)

async function loadCategories(): Promise<void> {
  try {
    const meta = await getPolicyMeta()
    policyCategories.value = meta.categories
  } catch {
    // 分类候选加载失败不阻塞编辑。
  }
}

function hydrateForm(policy: PolicyListItem): void {
  form.title = policy.title
  form.doc_number = policy.doc_number ?? ''
  form.category = policy.category ?? ''
  form.source_portal = policy.source_portal
  form.source_url = policy.source_url ?? ''
  form.issue_date = policy.issue_date ?? ''
  form.effective_date = policy.effective_date ?? ''
  form.status = policy.status
  form.applicable_grades = [...policy.applicable_grades]
  form.applicable_student_types = policy.applicable_student_types.includes('all')
    ? ['all']
    : [...policy.applicable_student_types]
  studentTypesPrevious = [...form.applicable_student_types]
}

function normalizeStudentTypes(next: string[]): string[] {
  if (!next.includes('all')) {
    return next
  }
  if (studentTypesPrevious.includes('all') && next.length > 1) {
    return next.filter((item) => item !== 'all')
  }
  return ['all']
}

function handleStudentTypesChange(value: string[]): void {
  const next = normalizeStudentTypes(value)
  studentTypesPrevious = [...next]
  form.applicable_student_types = next
}

function studentTypeLabel(value: string): string {
  return value === 'all' ? '全体学生' : value
}

function sameStringSet(left: string[], right: string[]): boolean {
  if (left.length !== right.length) {
    return false
  }
  const normalizedLeft = [...left].sort()
  const normalizedRight = [...right].sort()
  return normalizedLeft.every((value, index) => value === normalizedRight[index])
}

function buildPatch(target: PolicyListItem): PolicyUpdateRequest {
  const patch: PolicyUpdateRequest = {}
  const title = form.title.trim()
  const docNumber = form.doc_number.trim()
  const category = form.category.trim()
  const sourceUrl = form.source_url.trim()
  if (title && title !== target.title) {
    patch.title = title
  }
  if ((docNumber || null) !== target.doc_number) {
    patch.doc_number = docNumber || null
  }
  if ((category || null) !== target.category) {
    patch.category = category || null
  }
  if (form.source_portal !== target.source_portal) {
    patch.source_portal = form.source_portal
  }
  if ((sourceUrl || null) !== target.source_url) {
    patch.source_url = sourceUrl || null
  }
  if (form.issue_date !== (target.issue_date ?? '')) {
    patch.issue_date = form.issue_date || null
  }
  if (form.effective_date !== (target.effective_date ?? '')) {
    patch.effective_date = form.effective_date || null
  }
  if (form.status !== target.status) {
    patch.status = form.status
  }
  if (!sameStringSet(form.applicable_grades, target.applicable_grades)) {
    patch.applicable_grades = [...form.applicable_grades]
  }
  if (
    !sameStringSet(form.applicable_student_types, target.applicable_student_types)
  ) {
    patch.applicable_student_types = [...form.applicable_student_types]
  }
  return patch
}

function closeDialog(): void {
  if (saving.value) {
    return
  }
  emit('update:modelValue', false)
}

async function savePolicy(): Promise<void> {
  const target = props.policy
  if (!target || saving.value) {
    return
  }
  if (!form.title.trim()) {
    editError.value = '政策标题不能为空'
    return
  }
  const patch = buildPatch(target)
  if (!Object.keys(patch).length) {
    ElMessage.info('没有需要保存的字段变化')
    return
  }
  saving.value = true
  editError.value = ''
  try {
    const response = await patchPolicy(target.id, patch)
    ElMessage.success('政策信息已更新')
    emit('update:modelValue', false)
    emit('updated', response.document)
  } catch (error) {
    editError.value = errorMessage(error, '政策信息保存失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="编辑政策"
    width="min(700px, 94vw)"
    class="admin-dialog"
    append-to-body
    destroy-on-close
    :close-on-click-modal="!saving"
    :close-on-press-escape="!saving"
    :show-close="!saving"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="edit-form">
      <label class="form-field is-wide">
        <span>政策标题</span>
        <el-input v-model="form.title" maxlength="500" />
      </label>

      <label class="form-field">
        <span>发文文号</span>
        <el-input v-model="form.doc_number" maxlength="100" placeholder="留空表示未标注" />
      </label>

      <div class="form-field">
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
        <el-select v-model="form.status" aria-label="效力状态">
          <el-option
            v-for="option in statusOptions"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
      </div>

      <label class="form-field is-wide">
        <span>官方原文链接</span>
        <el-input v-model="form.source_url" type="url" placeholder="https://..." />
      </label>

      <label class="form-field">
        <span>发文日期</span>
        <el-input v-model="form.issue_date" type="date" />
      </label>

      <label class="form-field">
        <span>生效日期</span>
        <el-input v-model="form.effective_date" type="date" />
      </label>

      <div class="form-field is-wide">
        <span>适用年级</span>
        <GradeScopeInput v-model="form.applicable_grades" />
      </div>

      <div class="form-field is-wide">
        <span>适用学生类别</span>
        <el-select
          v-model="form.applicable_student_types"
          multiple
          filterable
          allow-create
          default-first-option
          placeholder="请选择适用学生类别"
          @change="handleStudentTypesChange"
        >
          <el-option
            v-for="studentType in STUDENT_TYPE_CHOICES"
            :key="studentType"
            :label="studentTypeLabel(studentType)"
            :value="studentType"
          />
        </el-select>
      </div>
    </div>

    <p v-if="editError" class="form-error">{{ editError }}</p>

    <template #footer>
      <div class="dialog-footer">
        <el-button :disabled="saving" @click="closeDialog">取消</el-button>
        <el-button type="primary" :loading="saving" @click="savePolicy">
          保存修改
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.edit-form {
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
  .edit-form {
    grid-template-columns: 1fr;
  }
}
</style>
