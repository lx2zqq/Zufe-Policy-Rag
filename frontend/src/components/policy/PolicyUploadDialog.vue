<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import { uploadPolicy } from '@/api/admin'
import type { PolicyUploadMetadata, PolicyUploadResponse } from '@/api/admin'
import type { PolicyListItem, PolicySourcePortal, PolicyStatus } from '@/api/policies'
import { getPolicyMeta } from '@/api/policies'
import GradeScopeInput from '@/components/admin/GradeScopeInput.vue'
import {
  POLICY_STATUS_LABELS,
  SOURCE_PORTAL_OPTIONS,
  errorMessage,
  sanitizeAdminWarning,
} from '@/utils/display'

const props = defineProps<{
  modelValue: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  uploaded: [document: PolicyListItem]
}>()

const STUDENT_TYPE_CHOICES = ['all', '本科生', '研究生', '硕士研究生', '博士研究生']
const sourceOptions = SOURCE_PORTAL_OPTIONS
const statusOptions: Array<{ value: PolicyStatus | ''; label: string }> = [
  { value: '', label: '自动判定' },
  { value: 'effective', label: POLICY_STATUS_LABELS.effective },
  { value: 'repealed', label: POLICY_STATUS_LABELS.repealed },
  { value: 'pending_review', label: POLICY_STATUS_LABELS.pending_review },
]

const fileInput = ref<HTMLInputElement | null>(null)
const selectedFile = ref<File | null>(null)
const policyCategories = ref<string[]>([])
const uploading = ref(false)
const formError = ref('')
let studentTypesPrevious: string[] = []

const form = reactive<{
  title: string
  doc_number: string
  category: string
  source_portal: PolicySourcePortal
  source_url: string
  issue_date: string
  effective_date: string
  status: PolicyStatus | ''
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
  status: '',
  applicable_grades: [],
  applicable_student_types: [],
})

const selectedFileSize = computed(() => {
  if (!selectedFile.value) {
    return ''
  }
  return `${(selectedFile.value.size / 1024 / 1024).toFixed(2)} MB`
})

watch(
  () => props.modelValue,
  (visible) => {
    if (visible) {
      resetForm()
      void loadCategories()
    }
  },
)

async function loadCategories(): Promise<void> {
  try {
    const meta = await getPolicyMeta()
    policyCategories.value = meta.categories
  } catch {
    // 分类候选加载失败不阻塞上传。
  }
}

function resetForm(): void {
  form.title = ''
  form.doc_number = ''
  form.category = ''
  form.source_portal = 'open'
  form.source_url = ''
  form.issue_date = ''
  form.effective_date = ''
  form.status = ''
  form.applicable_grades = []
  form.applicable_student_types = []
  studentTypesPrevious = []
  selectedFile.value = null
  formError.value = ''
  if (fileInput.value) {
    fileInput.value.value = ''
  }
}

function closeDialog(): void {
  if (uploading.value) {
    return
  }
  emit('update:modelValue', false)
}

function handleFileChange(event: Event): void {
  const target = event.target as HTMLInputElement
  const file = target.files?.[0] ?? null
  formError.value = ''
  if (!file) {
    selectedFile.value = null
    return
  }
  if (file.size > 20 * 1024 * 1024) {
    formError.value = '上传文件不得超过 20MB'
    selectedFile.value = null
    target.value = ''
    return
  }
  selectedFile.value = file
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

function buildMetadata(): PolicyUploadMetadata {
  const metadata: PolicyUploadMetadata = {
    source_portal: form.source_portal,
  }
  const title = form.title.trim()
  const docNumber = form.doc_number.trim()
  const category = form.category.trim()
  const sourceUrl = form.source_url.trim()
  if (title) {
    metadata.title = title
  }
  if (docNumber) {
    metadata.doc_number = docNumber
  }
  if (category) {
    metadata.category = category
  }
  if (sourceUrl) {
    metadata.source_url = sourceUrl
  }
  if (form.issue_date) {
    metadata.issue_date = form.issue_date
  }
  if (form.effective_date) {
    metadata.effective_date = form.effective_date
  }
  if (form.status) {
    metadata.status = form.status
  }
  if (form.applicable_grades.length) {
    metadata.applicable_grades = [...form.applicable_grades]
  }
  if (form.applicable_student_types.length) {
    metadata.applicable_student_types = [...form.applicable_student_types]
  }
  return metadata
}

async function submitUpload(): Promise<void> {
  if (!selectedFile.value) {
    formError.value = '请先选择 PDF、DOCX、HTML 或 TXT 文件'
    return
  }
  if (uploading.value) {
    return
  }
  uploading.value = true
  formError.value = ''
  try {
    const response: PolicyUploadResponse = await uploadPolicy(
      selectedFile.value,
      buildMetadata(),
    )
    const action = response.created ? '政策已上传并解析入库' : '政策已替换并重新解析'
    ElMessage.success(action)
    const hiddenWarning = response.warnings
      .map(sanitizeAdminWarning)
      .find((warning) => warning.includes('搜索数据'))
    if (hiddenWarning) {
      ElMessage.warning(hiddenWarning)
    } else if (response.warnings.length) {
      ElMessage.warning(response.warnings[0])
    }
    emit('update:modelValue', false)
    emit('uploaded', response.document)
  } catch (error) {
    formError.value = errorMessage(error, '政策上传失败')
  } finally {
    uploading.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="上传政策"
    width="min(720px, 94vw)"
    class="admin-dialog"
    append-to-body
    destroy-on-close
    :close-on-click-modal="!uploading"
    :close-on-press-escape="!uploading"
    :show-close="!uploading"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="upload-form">
      <label class="file-drop is-wide">
        <input
          ref="fileInput"
          type="file"
          accept=".pdf,.docx,.html,.htm,.txt"
          @change="handleFileChange"
        />
        <span class="file-mark" aria-hidden="true">文</span>
        <span class="file-copy">
          <strong>{{ selectedFile ? selectedFile.name : '选择政策原始文件' }}</strong>
          <small>{{ selectedFile ? selectedFileSize : '支持 PDF / DOCX / HTML / TXT，≤ 20MB' }}</small>
        </span>
        <span class="file-action">{{ selectedFile ? '重新选择' : '浏览文件' }}</span>
      </label>

      <label class="form-field is-wide">
        <span>政策标题</span>
        <el-input v-model="form.title" maxlength="500" placeholder="留空则从正文自动提取" />
      </label>

      <label class="form-field">
        <span>发文文号</span>
        <el-input
          v-model="form.doc_number"
          maxlength="100"
          placeholder="如 浙财大〔2025〕6号"
        />
      </label>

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
        <span>效力状态</span>
        <el-select v-model="form.status" placeholder="自动判定">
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
        <GradeScopeInput v-model="form.applicable_grades" placeholder="留空则自动识别" />
      </div>

      <div class="form-field is-wide">
        <span>适用学生类别</span>
        <el-select
          v-model="form.applicable_student_types"
          multiple
          filterable
          allow-create
          default-first-option
          placeholder="留空则默认为本科生"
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

    <p v-if="formError" class="form-error">{{ formError }}</p>

    <template #footer>
      <div class="dialog-footer">
        <el-button :disabled="uploading" @click="closeDialog">取消</el-button>
        <el-button
          type="primary"
          :loading="uploading"
          :disabled="!selectedFile"
          @click="submitUpload"
        >
          上传并解析
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.upload-form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.is-wide {
  grid-column: 1 / -1;
}

.file-drop {
  display: flex;
  gap: 11px;
  align-items: center;
  padding: 13px;
  cursor: pointer;
  background: rgba(15, 23, 42, 0.025);
  border: 1px dashed var(--line-strong);
  border-radius: 10px;
  transition:
    border-color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.file-drop:hover {
  background: rgba(184, 59, 42, 0.03);
  border-color: var(--cinnabar-soft);
}

.file-drop input {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  pointer-events: none;
}

.file-mark {
  display: grid;
  flex: 0 0 auto;
  width: 34px;
  height: 34px;
  color: var(--indigo);
  border: 1px solid rgba(30, 58, 95, 0.22);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 14px;
  place-items: center;
}

.file-copy {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.file-copy strong {
  overflow: hidden;
  font-size: 13px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-copy small {
  color: var(--ink-faint);
  font-size: 12px;
  line-height: 1.6;
}

.file-action {
  flex: 0 0 auto;
  color: var(--indigo);
  font-size: 13px;
  font-weight: 600;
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
  .upload-form {
    grid-template-columns: 1fr;
  }
}
</style>
