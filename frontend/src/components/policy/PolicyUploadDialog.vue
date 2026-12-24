<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import { previewImportFile, previewImportUrl, uploadPolicy } from '@/api/admin'
import type { PolicyUploadMetadata, PolicyUploadResponse } from '@/api/admin'
import type { PolicyListItem, PolicySourcePortal, PolicyStatus } from '@/api/policies'
import { getPolicyMeta } from '@/api/policies'
import GradeScopeInput from '@/components/admin/GradeScopeInput.vue'
import PillTabs from '@/components/common/PillTabs.vue'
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

type UploadMode = 'file' | 'url'

const MODE_OPTIONS: Array<{ value: UploadMode; label: string }> = [
  { value: 'file', label: '上传文件' },
  { value: 'url', label: '网址导入' },
]

const STUDENT_TYPE_CHOICES = ['all', '本科生', '研究生', '硕士研究生', '博士研究生']
const sourceOptions = SOURCE_PORTAL_OPTIONS
const statusOptions: Array<{ value: PolicyStatus | ''; label: string }> = [
  { value: '', label: '自动判定' },
  { value: 'effective', label: POLICY_STATUS_LABELS.effective },
  { value: 'repealed', label: POLICY_STATUS_LABELS.repealed },
  { value: 'pending_review', label: POLICY_STATUS_LABELS.pending_review },
]

const mode = ref<UploadMode>('file')
const fileInput = ref<HTMLInputElement | null>(null)
const selectedFile = ref<File | null>(null)
const importUrl = ref('')
const urlContent = ref('')
const urlAttachmentUrl = ref('')
const importWarnings = ref<string[]>([])
const previewLoading = ref(false)
const policyCategories = ref<string[]>([])
const uploading = ref(false)
const formError = ref('')
let studentTypesPrevious: string[] = []
let previewSeq = 0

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

const busy = computed(() => uploading.value || previewLoading.value)

const canSubmit = computed(() => {
  if (mode.value === 'file') {
    return Boolean(selectedFile.value)
  }
  return Boolean(urlContent.value.trim())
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
  previewSeq += 1
  mode.value = 'file'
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
  importUrl.value = ''
  urlContent.value = ''
  urlAttachmentUrl.value = ''
  importWarnings.value = []
  previewLoading.value = false
  formError.value = ''
  if (fileInput.value) {
    fileInput.value.value = ''
  }
}

function handleModeChange(next: string): void {
  if (busy.value) {
    return
  }
  mode.value = next as UploadMode
  formError.value = ''
  importWarnings.value = []
}

function closeDialog(): void {
  if (uploading.value) {
    return
  }
  emit('update:modelValue', false)
}

function applyFilePreview(data: Awaited<ReturnType<typeof previewImportFile>>): void {
  // 文件预填仅补充当前仍为空的字段，避免覆盖管理员手动修改的内容。
  if (!form.title.trim() && data.title) {
    form.title = data.title
  }
  if (!form.doc_number.trim() && data.doc_number) {
    form.doc_number = data.doc_number
  }
  if (!form.issue_date && data.issue_date) {
    form.issue_date = data.issue_date
  }
  if (!form.effective_date && data.effective_date) {
    form.effective_date = data.effective_date
  }
  if (!form.applicable_grades.length && data.applicable_grades.length) {
    form.applicable_grades = [...data.applicable_grades]
  }
  if (!form.applicable_student_types.length && data.applicable_student_types.length) {
    form.applicable_student_types = [...data.applicable_student_types]
    studentTypesPrevious = [...data.applicable_student_types]
  }
  importWarnings.value = data.warnings ?? []
}

async function handleFileChange(event: Event): Promise<void> {
  const target = event.target as HTMLInputElement
  const file = target.files?.[0] ?? null
  formError.value = ''
  importWarnings.value = []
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

  const seq = ++previewSeq
  previewLoading.value = true
  try {
    const preview = await previewImportFile(file, 'policy')
    if (seq !== previewSeq) {
      return
    }
    applyFilePreview(preview)
  } catch {
    // 后台预填失败不阻断正常文件上传与后端自动提取。
  } finally {
    if (seq === previewSeq) {
      previewLoading.value = false
    }
  }
}

async function handleRecognizeUrl(): Promise<void> {
  if (busy.value) {
    return
  }
  const url = importUrl.value.trim()
  if (!url) {
    formError.value = '请先粘贴要导入的官方网页链接'
    return
  }
  formError.value = ''
  importWarnings.value = []
  const seq = ++previewSeq
  previewLoading.value = true
  try {
    const preview = await previewImportUrl(url, 'policy')
    if (seq !== previewSeq) {
      return
    }
    form.title = preview.title ?? form.title
    form.doc_number = preview.doc_number ?? ''
    form.source_portal = preview.source_portal || 'open'
    form.source_url = preview.source_url || url
    form.issue_date = preview.issue_date ?? ''
    form.effective_date = preview.effective_date ?? ''
    form.status = preview.status ?? ''
    form.applicable_grades = [...(preview.applicable_grades ?? [])]
    form.applicable_student_types = [...(preview.applicable_student_types ?? [])]
    studentTypesPrevious = [...form.applicable_student_types]
    urlAttachmentUrl.value = preview.attachment_url ?? ''
    urlContent.value = preview.content ?? ''
    importWarnings.value = preview.warnings ?? []
    ElMessage.success('已识别网页内容，请核对后提交入库')
  } catch (error) {
    if (seq === previewSeq) {
      formError.value = errorMessage(error, '网页识别失败，请检查链接是否可正常访问')
    }
  } finally {
    if (seq === previewSeq) {
      previewLoading.value = false
    }
  }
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
  const attachmentUrl = urlAttachmentUrl.value.trim()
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
  if (mode.value === 'url' && attachmentUrl) {
    metadata.attachment_url = attachmentUrl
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

function buildUrlUploadFile(): File {
  const safeStem = (form.title.trim() || 'policy-import')
    .replace(/[\\/:*?"<>|]/g, '_')
    .slice(0, 48)
  return new File([urlContent.value.trim()], `${safeStem}.txt`, {
    type: 'text/plain;charset=utf-8',
  })
}

async function submitUpload(): Promise<void> {
  if (mode.value === 'file' && !selectedFile.value) {
    formError.value = '请先选择 PDF、DOCX、HTML 或 TXT 文件'
    return
  }
  if (mode.value === 'url' && !urlContent.value.trim()) {
    formError.value = '请先识别网页链接或填写政策正文后再入库'
    return
  }
  if (busy.value) {
    return
  }
  const fileToUpload =
    mode.value === 'file' ? selectedFile.value! : buildUrlUploadFile()

  uploading.value = true
  formError.value = ''
  try {
    const response: PolicyUploadResponse = await uploadPolicy(
      fileToUpload,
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
    <div class="upload-mode-bar">
      <PillTabs
        :model-value="mode"
        :options="MODE_OPTIONS"
        aria-label="政策导入方式"
        compact
        @change="handleModeChange"
      />
    </div>

    <div class="upload-form">
      <template v-if="mode === 'file'">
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
            <small>
              {{
                previewLoading
                  ? '正在识别文件内容…'
                  : selectedFile
                    ? selectedFileSize
                    : '支持 PDF / DOCX / HTML / TXT，≤ 20MB'
              }}
            </small>
          </span>
          <span class="file-action">{{ selectedFile ? '重新选择' : '浏览文件' }}</span>
        </label>
      </template>

      <template v-else>
        <div class="url-import-box is-wide">
          <span class="field-label">官方网页链接</span>
          <div class="url-import-row">
            <el-input
              v-model="importUrl"
              type="url"
              clearable
              placeholder="粘贴官方网页链接，如 https://open.zufe.edu.cn/..."
              @keydown.enter.prevent="handleRecognizeUrl"
            />
            <el-button
              type="primary"
              plain
              :loading="previewLoading"
              :disabled="uploading"
              @click="handleRecognizeUrl"
            >
              {{ previewLoading ? '识别中…' : '识别填充' }}
            </el-button>
          </div>
          <p class="url-import-hint">
            支持学校官网、信息公开网、教务处及学生处页面；识别后可核对并修改下方信息再入库。
          </p>
        </div>
      </template>

      <div v-if="importWarnings.length" class="warning-box is-wide">
        <p v-for="(warning, index) in importWarnings" :key="index">{{ warning }}</p>
      </div>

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

      <label v-if="mode === 'url'" class="form-field is-wide">
        <span>政策正文（可核对修改）</span>
        <el-input
          v-model="urlContent"
          type="textarea"
          :rows="8"
          resize="none"
          placeholder="点击上方「识别填充」后自动填入正文，也可手动修订后再入库。"
        />
      </label>
    </div>

    <p v-if="formError" class="form-error">{{ formError }}</p>

    <template #footer>
      <div class="dialog-footer">
        <el-button :disabled="uploading" @click="closeDialog">取消</el-button>
        <el-button
          type="primary"
          :loading="uploading"
          :disabled="!canSubmit || previewLoading"
          @click="submitUpload"
        >
          {{ mode === 'url' ? '确认入库' : '上传并解析' }}
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.upload-mode-bar {
  display: flex;
  margin-bottom: 14px;
}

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
  background: rgba(30, 58, 95, 0.03);
  border-color: rgba(30, 58, 95, 0.35);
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

.url-import-box {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px;
  background: var(--surface-muted);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.url-import-row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.url-import-hint {
  margin: 0;
  color: var(--ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.warning-box {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 11px;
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

.field-label,
.form-field > span {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.05em;
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.form-field :deep(.el-select) {
  width: 100%;
}

.form-field :deep(.el-input__wrapper),
.form-field :deep(.el-select__wrapper),
.url-import-row :deep(.el-input__wrapper) {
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

  .url-import-row {
    flex-direction: column;
    align-items: stretch;
  }
}
</style>
