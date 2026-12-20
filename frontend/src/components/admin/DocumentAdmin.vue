<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onActivated, onMounted, reactive, ref } from 'vue'

import {
  convertPolicyToNotice,
  deletePolicy,
  patchPolicy,
  rechunkPolicy,
  uploadPolicy,
} from '@/api/admin'
import type {
  PolicyToNoticeRequest,
  PolicyUpdateRequest,
  PolicyUploadMetadata,
  PolicyUploadResponse,
} from '@/api/admin'
import type { NoticeType } from '@/api/notices'
import { getPolicy, getPolicyMeta, listPolicies } from '@/api/policies'
import type { PolicyListItem, PolicySourcePortal, PolicyStatus } from '@/api/policies'
import GradeScopeInput from '@/components/admin/GradeScopeInput.vue'
import PaginationBar from '@/components/common/PaginationBar.vue'
import ClauseContent from '@/components/policy/ClauseContent.vue'
import { useBeforeUnloadGuard } from '@/composables/useBeforeUnloadGuard'
import {
  NOTICE_TYPE_LABELS,
  POLICY_STATUS_LABELS,
  SOURCE_PORTAL_LABELS,
  SOURCE_PORTAL_OPTIONS,
  errorMessage,
  formatApplicableGrades,
  formatApplicableStudentTypes,
  formatDate,
  safeExternalUrl,
  statusToneClass,
} from '@/utils/display'

const emit = defineEmits<{
  changed: [payload?: { notices?: boolean }]
}>()

const sourceOptions = SOURCE_PORTAL_OPTIONS

const UNCATEGORIZED_FILTER = '__uncategorized__'

const noticeTypeOptions: Array<{ value: NoticeType; label: string }> = [
  { value: 'notice', label: NOTICE_TYPE_LABELS.notice },
  { value: 'guide', label: NOTICE_TYPE_LABELS.guide },
  { value: 'calendar', label: NOTICE_TYPE_LABELS.calendar },
]

const uploadStatusOptions: Array<{ value: PolicyStatus | ''; label: string }> = [
  { value: '', label: '自动判定' },
  { value: 'effective', label: POLICY_STATUS_LABELS.effective },
  { value: 'repealed', label: POLICY_STATUS_LABELS.repealed },
  { value: 'pending_review', label: POLICY_STATUS_LABELS.pending_review },
]

const editStatusOptions: Array<{ value: PolicyStatus; label: string }> = [
  { value: 'effective', label: POLICY_STATUS_LABELS.effective },
  { value: 'repealed', label: POLICY_STATUS_LABELS.repealed },
  { value: 'pending_review', label: POLICY_STATUS_LABELS.pending_review },
]

const studentTypeChoices = ['all', '本科生', '研究生', '硕士研究生', '博士研究生']

const policyCategories = ref<string[]>([])
// 记录上一次学生类别选择，用于判断本次是新增 all 还是新增具体类别。
let uploadStudentTypesPrevious: string[] = []
let editStudentTypesPrevious: string[] = []

const fileInput = ref<HTMLInputElement | null>(null)
const selectedFile = ref<File | null>(null)
const uploadLoading = ref(false)
const uploadError = ref('')
const uploadResult = ref<PolicyUploadResponse | null>(null)
const deletingId = ref<number | null>(null)
const rechunkingId = ref<number | null>(null)
const rechunkingAll = ref(false)

const convertVisible = ref(false)
const convertSaving = ref(false)

useBeforeUnloadGuard(
  () =>
    uploadLoading.value ||
    rechunkingAll.value ||
    rechunkingId.value !== null ||
    convertSaving.value,
)
const convertError = ref('')
const convertTarget = ref<PolicyListItem | null>(null)
const convertHints = reactive({
  relationCount: 0,
  chunkCount: 0,
  charCount: 0,
})
const convertForm = reactive<{
  notice_type: NoticeType
  source_portal: PolicySourcePortal
  source_url: string
  is_pinned: boolean
}>({
  notice_type: 'notice',
  source_portal: 'open',
  source_url: '',
  is_pinned: false,
})

const uploadForm = reactive<{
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

const listResult = ref({
  items: [] as PolicyListItem[],
  page: 1,
  page_size: 10,
  total: 0,
  pages: 0,
})
const listLoading = ref(false)
const listError = ref('')
const listFilters = reactive<{
  keyword: string
  status: PolicyStatus | ''
  source_portal: PolicySourcePortal | ''
  category: string
}>({
  keyword: '',
  status: '',
  source_portal: '',
  category: '',
})

const editVisible = ref(false)
const editSaving = ref(false)
const editError = ref('')
const editTarget = ref<PolicyListItem | null>(null)
const editForm = reactive<{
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

const selectedFileSize = computed(() => {
  if (!selectedFile.value) {
    return ''
  }
  return `${(selectedFile.value.size / 1024 / 1024).toFixed(2)} MB`
})

const convertNeedsSourceUrl = computed(() => {
  const target = convertTarget.value
  return Boolean(target && !target.source_url && !target.attachment_url)
})

onMounted(() => {
  void loadPolicies()
  void loadPolicyCategories()
})

let categoriesActivated = false

onActivated(() => {
  // 首次激活已由 onMounted 加载；之后切回文档页时同步其他管理页新建的分类。
  if (!categoriesActivated) {
    categoriesActivated = true
    return
  }
  void loadPolicyCategories()
})

async function loadPolicyCategories(): Promise<void> {
  try {
    const meta = await getPolicyMeta()
    policyCategories.value = meta.categories
  } catch {
    // 分类候选加载失败时保留已有列表，不阻塞上传与编辑。
  }
}

function normalizeStudentTypesSelection(next: string[], previous: string[]): string[] {
  if (!next.includes('all')) {
    return next
  }
  if (previous.includes('all') && next.length > 1) {
    // 由 all 改为具体类别：移除 all，保留本次新增的具体类别。
    return next.filter((item) => item !== 'all')
  }
  return ['all']
}

function handleUploadStudentTypesChange(value: string[]): void {
  const next = normalizeStudentTypesSelection(value, uploadStudentTypesPrevious)
  uploadStudentTypesPrevious = [...next]
  uploadForm.applicable_student_types = next
}

function handleEditStudentTypesChange(value: string[]): void {
  const next = normalizeStudentTypesSelection(value, editStudentTypesPrevious)
  editStudentTypesPrevious = [...next]
  editForm.applicable_student_types = next
}

function studentTypeLabel(value: string): string {
  return value === 'all' ? '全体学生' : value
}

function handleFileChange(event: Event): void {
  const target = event.target as HTMLInputElement
  const file = target.files?.[0] ?? null
  uploadError.value = ''
  if (!file) {
    selectedFile.value = null
    return
  }
  if (file.size > 20 * 1024 * 1024) {
    uploadError.value = '上传文件不得超过 20MB'
    selectedFile.value = null
    target.value = ''
    return
  }
  selectedFile.value = file
}

function clearSelectedFile(): void {
  selectedFile.value = null
  if (fileInput.value) {
    fileInput.value.value = ''
  }
}

function buildUploadMetadata(): PolicyUploadMetadata {
  const metadata: PolicyUploadMetadata = {
    source_portal: uploadForm.source_portal,
  }
  const title = uploadForm.title.trim()
  const docNumber = uploadForm.doc_number.trim()
  const category = (uploadForm.category ?? '').trim()
  const sourceUrl = uploadForm.source_url.trim()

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
  if (uploadForm.issue_date) {
    metadata.issue_date = uploadForm.issue_date
  }
  if (uploadForm.effective_date) {
    metadata.effective_date = uploadForm.effective_date
  }
  if (uploadForm.status) {
    metadata.status = uploadForm.status
  }
  if (uploadForm.applicable_grades.length) {
    metadata.applicable_grades = [...uploadForm.applicable_grades]
  }
  if (uploadForm.applicable_student_types.length) {
    metadata.applicable_student_types = [...uploadForm.applicable_student_types]
  }
  return metadata
}

async function submitUpload(): Promise<void> {
  if (!selectedFile.value) {
    uploadError.value = '请先选择 PDF、DOCX、HTML 或 TXT 文件'
    return
  }
  uploadLoading.value = true
  uploadError.value = ''
  try {
    uploadResult.value = await uploadPolicy(
      selectedFile.value,
      buildUploadMetadata(),
    )
    const action = uploadResult.value.created ? '政策已解析并入库' : '政策已替换并重新切分'
    const embeddedChunks = uploadResult.value.embedded_chunks ?? 0
    const vectorNote =
      embeddedChunks > 0
        ? `，已自动向量化 ${embeddedChunks} 条条款`
        : '，未自动向量化，请点击“重建索引”'
    ElMessage.success(`${action}${vectorNote}`)
    // 上传成功后清空表单与文件选择，但保留 uploadResult 以继续展示解析预览卡片。
    clearUploadFormFields()
    listResult.value.page = 1
    emit('changed')
    await loadPolicies()
    void loadPolicyCategories()
  } catch (error) {
    uploadError.value = errorMessage(error, '政策上传失败')
  } finally {
    uploadLoading.value = false
  }
}

function clearUploadFormFields(): void {
  uploadForm.title = ''
  uploadForm.doc_number = ''
  uploadForm.category = ''
  uploadForm.source_portal = 'open'
  uploadForm.source_url = ''
  uploadForm.issue_date = ''
  uploadForm.effective_date = ''
  uploadForm.status = ''
  uploadForm.applicable_grades = []
  uploadForm.applicable_student_types = []
  uploadStudentTypesPrevious = []
  uploadError.value = ''
  clearSelectedFile()
}

function resetUploadForm(): void {
  clearUploadFormFields()
  uploadResult.value = null
}

async function removePolicy(policy: PolicyListItem): Promise<void> {
  if (deletingId.value !== null) {
    return
  }
  try {
    await ElMessageBox.confirm(
      `删除《${policy.title}》后，其全部条款、版本关系与检索索引将一并清理，且不可恢复。`,
      '删除政策',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  deletingId.value = policy.id
  try {
    await deletePolicy(policy.id)
    ElMessage.success('政策已删除')
    if (uploadResult.value?.document.id === policy.id) {
      uploadResult.value = null
    }
    if (listResult.value.items.length === 1 && listResult.value.page > 1) {
      listResult.value.page -= 1
    }
    emit('changed')
    await loadPolicies()
    void loadPolicyCategories()
  } catch (error) {
    ElMessage.error(errorMessage(error, '政策删除失败'))
  } finally {
    deletingId.value = null
  }
}

function openConvert(policy: PolicyListItem): void {
  convertTarget.value = policy
  convertForm.notice_type = 'notice'
  convertForm.source_portal = policy.source_portal
  convertForm.source_url = ''
  convertForm.is_pinned = false
  convertHints.relationCount = 0
  convertHints.chunkCount = 0
  convertHints.charCount = 0
  convertError.value = ''
  convertVisible.value = true
  void loadConvertHints(policy.id)
}

async function loadConvertHints(policyId: number): Promise<void> {
  // 关系与正文长度只用于弹窗提示，加载失败不阻塞转换。
  const detail = await getPolicy(policyId).catch(() => null)
  if (!detail || convertTarget.value?.id !== policyId) {
    return
  }
  convertHints.chunkCount = detail.chunks.length
  convertHints.charCount = detail.chunks.reduce(
    (total, chunk) => total + chunk.content.length,
    0,
  )
  convertHints.relationCount = detail.relations.length
}

async function submitConvert(): Promise<void> {
  const target = convertTarget.value
  if (!target) {
    return
  }
  const manualUrl = convertForm.source_url.trim()
  if (!manualUrl && !target.source_url && !target.attachment_url) {
    convertError.value = '原政策缺少原文链接，请补填来源链接'
    return
  }
  const payload: PolicyToNoticeRequest = {
    notice_type: convertForm.notice_type,
    source_portal: convertForm.source_portal,
    is_pinned: convertForm.is_pinned,
  }
  if (manualUrl) {
    payload.source_url = manualUrl
  }
  convertSaving.value = true
  convertError.value = ''
  try {
    const response = await convertPolicyToNotice(target.id, payload)
    const checklistNote = response.migrated_checklists.length
      ? `，已迁移 ${response.migrated_checklists.length} 条办事清单引用`
      : ''
    ElMessage.success(
      `${response.message} · 生成 ${response.chunk_count} 条通知切片${checklistNote}`,
    )
    if (response.warnings.length) {
      ElMessage.warning(response.warnings.join('；'))
    }
    convertVisible.value = false
    if (uploadResult.value?.document.id === target.id) {
      uploadResult.value = null
    }
    if (listResult.value.items.length === 1 && listResult.value.page > 1) {
      listResult.value.page -= 1
    }
    emit('changed', { notices: true })
    await loadPolicies()
    void loadPolicyCategories()
  } catch (error) {
    convertError.value = errorMessage(error, '政策转通知失败')
  } finally {
    convertSaving.value = false
  }
}

async function rechunkPolicyRow(policy: PolicyListItem): Promise<void> {
  if (rechunkingId.value !== null || rechunkingAll.value) {
    return
  }
  try {
    await ElMessageBox.confirm(
      `将按新的清洗规则重排《${policy.title}》正文并重建条款切片，现有切片与向量会被替换。`,
      '重新切分政策',
      {
        confirmButtonText: '重新切分',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  rechunkingId.value = policy.id
  try {
    const response = await rechunkPolicy({ policy_id: policy.id })
    ElMessage.success(
      `${response.message} · ${response.chunk_count} 条切片，向量化 ${response.embedded_chunks} 条`,
    )
    if (response.warnings.length) {
      ElMessage.warning(response.warnings.join('；'))
    }
    emit('changed')
    await loadPolicies()
  } catch (error) {
    ElMessage.error(errorMessage(error, '政策重新切分失败'))
  } finally {
    rechunkingId.value = null
  }
}

async function rechunkAllPolicies(): Promise<void> {
  if (rechunkingAll.value || rechunkingId.value !== null) {
    return
  }
  try {
    await ElMessageBox.confirm(
      '将按最新切分规则对全部含正文的政策重新切分条款、重算向量并刷新检索索引（耗时约数十秒），确认继续？',
      '全量重切条款',
      {
        confirmButtonText: '开始重切',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  rechunkingAll.value = true
  try {
    const response = await rechunkPolicy({})
    ElMessage.success(
      `${response.message} · 生成 ${response.chunk_count} 条切片，向量化 ${response.embedded_chunks} 条`,
    )
    if (response.warnings.length) {
      ElMessage.warning(response.warnings.join('；'))
    }
    emit('changed')
    await loadPolicies()
  } catch (error) {
    ElMessage.error(errorMessage(error, '政策全量重切失败'))
  } finally {
    rechunkingAll.value = false
  }
}

async function loadPolicies(): Promise<void> {
  listLoading.value = true
  listError.value = ''
  try {
    const uncategorized = listFilters.category === UNCATEGORIZED_FILTER
    listResult.value = await listPolicies({
      page: listResult.value.page,
      page_size: listResult.value.page_size,
      status: listFilters.status || undefined,
      source_portal: listFilters.source_portal || undefined,
      category:
        !uncategorized && listFilters.category ? listFilters.category : undefined,
      uncategorized: uncategorized || undefined,
      keyword: listFilters.keyword.trim() || undefined,
    })
  } catch (error) {
    listError.value = errorMessage(error, '政策列表加载失败')
  } finally {
    listLoading.value = false
  }
}

function applyListFilters(): void {
  listResult.value.page = 1
  void loadPolicies()
}

function resetListFilters(): void {
  listFilters.keyword = ''
  listFilters.status = ''
  listFilters.source_portal = ''
  listFilters.category = ''
  listResult.value.page = 1
  void loadPolicies()
}

function goToPage(page: number): void {
  if (page < 1 || page > listResult.value.pages || page === listResult.value.page) {
    return
  }
  listResult.value.page = page
  void loadPolicies()
}

function openEdit(policy: PolicyListItem): void {
  editTarget.value = policy
  editForm.title = policy.title
  editForm.doc_number = policy.doc_number ?? ''
  editForm.category = policy.category ?? ''
  editForm.source_portal = policy.source_portal
  editForm.source_url = policy.source_url ?? ''
  editForm.issue_date = policy.issue_date ?? ''
  editForm.effective_date = policy.effective_date ?? ''
  editForm.status = policy.status
  editForm.applicable_grades = [...policy.applicable_grades]
  // 历史数据可能同时含 all 与具体类别，编辑时按互斥规则收敛。
  editForm.applicable_student_types = policy.applicable_student_types.includes('all')
    ? ['all']
    : [...policy.applicable_student_types]
  editStudentTypesPrevious = [...editForm.applicable_student_types]
  editError.value = ''
  editVisible.value = true
  void loadPolicyCategories()
}

function clauseLabel(value: string | null): string {
  if (!value) {
    return '未编号'
  }
  const attachment = value.match(/^附件\s*\d*/)
  return attachment?.[0] ?? value
}

function sameStringSet(left: string[], right: string[]): boolean {
  if (left.length !== right.length) {
    return false
  }
  const normalizedLeft = [...left].sort()
  const normalizedRight = [...right].sort()
  return normalizedLeft.every((value, index) => value === normalizedRight[index])
}

function buildPolicyPatch(): PolicyUpdateRequest {
  const target = editTarget.value
  if (!target) {
    return {}
  }
  const patch: PolicyUpdateRequest = {}
  const title = editForm.title.trim()
  const docNumber = editForm.doc_number.trim()
  const category = (editForm.category ?? '').trim()
  const sourceUrl = editForm.source_url.trim()

  if (title && title !== target.title) {
    patch.title = title
  }
  if ((docNumber || null) !== target.doc_number) {
    patch.doc_number = docNumber || null
  }
  if ((category || null) !== target.category) {
    patch.category = category || null
  }
  if (editForm.source_portal !== target.source_portal) {
    patch.source_portal = editForm.source_portal
  }
  if ((sourceUrl || null) !== target.source_url) {
    patch.source_url = sourceUrl || null
  }
  if (editForm.issue_date !== (target.issue_date ?? '')) {
    patch.issue_date = editForm.issue_date || null
  }
  if (editForm.effective_date !== (target.effective_date ?? '')) {
    patch.effective_date = editForm.effective_date || null
  }
  if (editForm.status !== target.status) {
    patch.status = editForm.status
  }
  if (!sameStringSet(editForm.applicable_grades, target.applicable_grades)) {
    patch.applicable_grades = [...editForm.applicable_grades]
  }
  if (
    !sameStringSet(
      editForm.applicable_student_types,
      target.applicable_student_types,
    )
  ) {
    patch.applicable_student_types = [...editForm.applicable_student_types]
  }
  return patch
}

async function saveEdit(): Promise<void> {
  if (!editTarget.value) {
    return
  }
  if (!editForm.title.trim()) {
    editError.value = '政策标题不能为空'
    return
  }
  const patch = buildPolicyPatch()
  if (!Object.keys(patch).length) {
    ElMessage.info('没有需要保存的字段变化')
    return
  }
  editSaving.value = true
  editError.value = ''
  try {
    const response = await patchPolicy(editTarget.value.id, patch)
    ElMessage.success(`${response.message} · 共 ${response.chunk_count} 条片段`)
    editVisible.value = false
    emit('changed')
    await loadPolicies()
    void loadPolicyCategories()
  } catch (error) {
    editError.value = errorMessage(error, '政策元数据保存失败')
  } finally {
    editSaving.value = false
  }
}
</script>

<template>
  <div class="document-admin">
    <div class="upload-grid">
      <section class="upload-panel surface">
        <div class="panel-heading">
          <h2>上传或替换政策</h2>
          <span class="panel-kicker">PDF / DOCX / HTML / TXT</span>
        </div>

        <div class="panel-body">
          <label class="file-drop">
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
                  selectedFile ? selectedFileSize : '≤ 20MB'
                }}
              </small>
            </span>
            <span class="file-action">{{ selectedFile ? '重新选择' : '浏览文件' }}</span>
          </label>

          <div class="form-grid">
            <label class="form-field">
              <span>政策标题</span>
              <input v-model="uploadForm.title" type="text" placeholder="留空则从正文提取" />
            </label>
            <label class="form-field">
              <span>发文文号</span>
              <input v-model="uploadForm.doc_number" type="text" placeholder="如 浙财大〔2025〕6号" />
            </label>
            <div class="form-field">
              <span>来源站点</span>
              <el-select v-model="uploadForm.source_portal">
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
                v-model="uploadForm.category"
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
            <label class="form-field is-wide">
              <span>官方原文链接</span>
              <input v-model="uploadForm.source_url" type="url" placeholder="https://..." />
            </label>
            <label class="form-field">
              <span>发文日期</span>
              <input v-model="uploadForm.issue_date" type="date" />
            </label>
            <label class="form-field">
              <span>生效日期</span>
              <input v-model="uploadForm.effective_date" type="date" />
            </label>
            <div class="form-field">
              <span>效力状态</span>
              <el-select v-model="uploadForm.status" placeholder="自动判定">
                <el-option
                  v-for="option in uploadStatusOptions"
                  :key="option.value"
                  :label="option.label"
                  :value="option.value"
                />
              </el-select>
              <small class="form-hint">留空则自动判定</small>
            </div>
            <div class="form-field is-wide">
              <span>适用年级</span>
              <GradeScopeInput
                v-model="uploadForm.applicable_grades"
                placeholder="留空则自动识别"
              />
            </div>
            <div class="form-field is-wide">
              <span>适用学生类别</span>
              <el-select
                v-model="uploadForm.applicable_student_types"
                multiple
                filterable
                allow-create
                default-first-option
                placeholder="留空则默认为本科生"
                @change="handleUploadStudentTypesChange"
              >
                <el-option
                  v-for="studentType in studentTypeChoices"
                  :key="studentType"
                  :label="studentTypeLabel(studentType)"
                  :value="studentType"
                />
              </el-select>
            </div>
          </div>

          <p v-if="uploadError" class="form-error">{{ uploadError }}</p>

          <div class="form-actions">
            <el-button @click="resetUploadForm">清空表单</el-button>
            <el-button
              type="primary"
              :loading="uploadLoading"
              :disabled="!selectedFile"
              @click="submitUpload"
            >
              上传并解析
            </el-button>
          </div>
        </div>
      </section>

      <section class="preview-panel surface">
        <div class="panel-heading">
          <h2>解析预览</h2>
          <span class="panel-kicker">
            {{ uploadResult ? `${uploadResult.chunk_count} 条片段` : '等待上传' }}
          </span>
        </div>

        <div v-if="!uploadResult" class="preview-empty">
          <span class="preview-mark" aria-hidden="true">析</span>
          <strong>尚未上传</strong>
          <p>上传后预览条款切分</p>
        </div>

        <div v-else class="preview-body">
          <div class="preview-head">
            <div>
              <span class="status-tag" :class="statusToneClass(uploadResult.status)">
                {{ POLICY_STATUS_LABELS[uploadResult.status] ?? uploadResult.status }}
              </span>
              <h3>{{ uploadResult.document.title }}</h3>
              <p>
                {{ uploadResult.document.doc_number ?? '未标注文号' }} ·
                {{ uploadResult.created ? '新建文档' : '替换已有文档' }}
              </p>
            </div>
            <span class="preview-count">{{ uploadResult.chunk_count }} 条</span>
          </div>

          <ul v-if="uploadResult.review_reasons.length" class="review-list">
            <li v-for="reason in uploadResult.review_reasons" :key="reason">{{ reason }}</li>
          </ul>
          <ul v-if="uploadResult.warnings.length" class="warning-list">
            <li v-for="warning in uploadResult.warnings" :key="warning">{{ warning }}</li>
          </ul>

          <div class="preview-chunks">
            <article
              v-for="chunk in uploadResult.preview"
              :key="`${chunk.chunk_index}-${chunk.clause_number}`"
              class="preview-chunk"
            >
              <span class="chunk-no" :title="chunk.clause_number ?? undefined">
                {{ clauseLabel(chunk.clause_number) }}
              </span>
              <div>
                <h4 v-if="chunk.section_title">{{ chunk.section_title }}</h4>
                <ClauseContent
                  :content="chunk.content"
                  :strip-leading-clause="chunk.clause_number"
                />
                <small>{{ chunk.token_count }} tokens</small>
              </div>
            </article>
          </div>
        </div>
      </section>
    </div>

    <section class="policy-admin surface">
      <div class="panel-heading">
        <h2>政策元数据管理</h2>
        <div class="panel-actions">
          <span class="panel-kicker">共 {{ listResult.total }} 份</span>
          <el-button
            size="small"
            :loading="rechunkingAll"
            :disabled="rechunkingId !== null"
            @click="rechunkAllPolicies"
          >
            全量重切条款
          </el-button>
        </div>
      </div>

      <div class="list-toolbar">
        <el-select
          v-model="listFilters.status"
          class="status-select"
          placeholder="全部效力"
          @change="applyListFilters"
        >
          <el-option label="全部效力" value="" />
          <el-option
            v-for="option in editStatusOptions"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
        <el-select
          v-model="listFilters.source_portal"
          class="source-select"
          placeholder="全部来源"
          @change="applyListFilters"
        >
          <el-option label="全部来源" value="" />
          <el-option
            v-for="option in sourceOptions"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
        <el-select
          v-model="listFilters.category"
          class="category-select"
          placeholder="全部分类"
          @change="applyListFilters"
        >
          <el-option label="全部分类" value="" />
          <el-option label="未分类" :value="UNCATEGORIZED_FILTER" />
          <el-option
            v-for="category in policyCategories"
            :key="category"
            :label="category"
            :value="category"
          />
        </el-select>
        <el-input
          v-model="listFilters.keyword"
          class="keyword-input"
          clearable
          placeholder="标题、文号或分类"
          @keydown.enter="applyListFilters"
        />
        <el-button size="small" @click="applyListFilters">检索</el-button>
        <el-button size="small" @click="resetListFilters">重置</el-button>
      </div>

      <div v-if="listLoading" class="list-loading">
        <span v-for="index in 4" :key="index" class="skeleton-line"></span>
      </div>
      <p v-else-if="listError" class="list-error">{{ listError }}</p>
      <div v-else-if="!listResult.items.length" class="empty">
        <div>
          <div class="empty-mark" aria-hidden="true">档</div>
          <strong>没有匹配的政策</strong>
          <p>调整筛选条件或先上传政策文件。</p>
        </div>
      </div>

      <div v-else class="policy-table">
        <div class="policy-table-head" aria-hidden="true">
          <span>政策条目</span>
          <span>操作</span>
        </div>
        <article
          v-for="policy in listResult.items"
          :key="policy.id"
          class="policy-row"
        >
          <div class="policy-main">
            <div class="policy-title-row">
              <span class="status-tag" :class="statusToneClass(policy.status)">
                {{ POLICY_STATUS_LABELS[policy.status] ?? policy.status }}
              </span>
              <strong>{{ policy.title }}</strong>
            </div>
            <p class="policy-number">{{ policy.doc_number ?? '未标注文号' }}</p>
            <div class="policy-meta">
              <span>{{ SOURCE_PORTAL_LABELS[policy.source_portal] ?? policy.source_portal }}</span>
              <span>{{ policy.category ?? '未分类' }}</span>
              <span>发文 {{ formatDate(policy.issue_date) }}</span>
              <span>适用 {{ formatApplicableGrades(policy.applicable_grades) }}</span>
              <span>{{ formatApplicableStudentTypes(policy.applicable_student_types) }}</span>
            </div>
          </div>
          <div class="policy-row-actions">
            <el-button size="small" @click="openEdit(policy)">编辑元数据</el-button>
            <el-button size="small" @click="openConvert(policy)">转为通知</el-button>
            <el-button
              size="small"
              :loading="rechunkingId === policy.id"
              :disabled="rechunkingAll || (rechunkingId !== null && rechunkingId !== policy.id)"
              @click="rechunkPolicyRow(policy)"
            >
              重新切分
            </el-button>
            <el-button
              size="small"
              type="danger"
              plain
              :loading="deletingId === policy.id"
              :disabled="deletingId !== null"
              @click="removePolicy(policy)"
            >
              删除
            </el-button>
          </div>
        </article>
      </div>

      <PaginationBar
        :page="listResult.page"
        :pages="listResult.pages"
        prev-label="上一页"
        next-label="下一页"
        @change="goToPage"
      />
    </section>

    <el-dialog
      v-model="editVisible"
      title="编辑政策元数据"
      width="min(680px, 94vw)"
      class="admin-dialog"
      destroy-on-close
    >
      <div class="edit-form">
        <label class="form-field is-wide">
          <span>政策标题</span>
          <input v-model="editForm.title" type="text" />
        </label>
        <label class="form-field">
          <span>发文文号</span>
          <input v-model="editForm.doc_number" type="text" placeholder="留空表示未标注" />
        </label>
        <div class="form-field">
          <span>分类</span>
          <el-select
            v-model="editForm.category"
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
          <el-select v-model="editForm.source_portal">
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
          <el-select v-model="editForm.status">
            <el-option
              v-for="option in editStatusOptions"
              :key="option.value"
              :label="option.label"
              :value="option.value"
            />
          </el-select>
        </div>
        <div class="form-field is-wide">
          <div class="form-field-head">
            <span>官方原文链接</span>
            <a
              v-if="safeExternalUrl(editForm.source_url)"
              class="source-link"
              :href="safeExternalUrl(editForm.source_url) ?? undefined"
              target="_blank"
              rel="noopener noreferrer"
            >
              打开原文 ↗
            </a>
          </div>
          <input v-model="editForm.source_url" type="url" />
        </div>
        <label class="form-field">
          <span>发文日期</span>
          <input v-model="editForm.issue_date" type="date" />
        </label>
        <label class="form-field">
          <span>生效日期</span>
          <input v-model="editForm.effective_date" type="date" />
        </label>
        <div class="form-field is-wide">
          <span>适用年级</span>
          <GradeScopeInput v-model="editForm.applicable_grades" />
        </div>
        <div class="form-field is-wide">
          <span>适用学生类别</span>
          <el-select
            v-model="editForm.applicable_student_types"
            multiple
            filterable
            allow-create
            default-first-option
            @change="handleEditStudentTypesChange"
          >
            <el-option
              v-for="studentType in studentTypeChoices"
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
          <el-button @click="editVisible = false">取消</el-button>
          <el-button type="primary" :loading="editSaving" @click="saveEdit">
            保存修改
          </el-button>
        </div>
      </template>
    </el-dialog>

    <el-dialog
      v-model="convertVisible"
      title="转为通知快照"
      width="min(560px, 94vw)"
      class="admin-dialog"
      destroy-on-close
    >
      <p v-if="convertTarget" class="convert-lead">
        将《{{ convertTarget.title }}》转为通知后，原政策及其条款、版本关系会被删除。
      </p>

      <div class="edit-form">
        <div class="form-field">
          <span>通知类型</span>
          <el-select v-model="convertForm.notice_type">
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
          <el-select v-model="convertForm.source_portal">
            <el-option
              v-for="option in sourceOptions"
              :key="option.value"
              :label="option.label"
              :value="option.value"
            />
          </el-select>
        </div>
        <label v-if="convertTarget && !convertTarget.source_url" class="form-field is-wide">
          <span>
            通知原文链接
            <template v-if="convertNeedsSourceUrl">（必填）</template>
          </span>
          <input
            v-model="convertForm.source_url"
            type="url"
            placeholder="https://..."
          />
          <small v-if="convertTarget.attachment_url" class="form-hint">
            留空将使用原政策的附件地址作为通知来源。
          </small>
        </label>
        <div class="convert-check is-wide">
          <el-checkbox v-model="convertForm.is_pinned">
            长期保留（不随学期清理）
          </el-checkbox>
        </div>
      </div>

      <ul
        v-if="convertHints.relationCount || convertHints.charCount > 3000 || convertHints.chunkCount > 6"
        class="warning-list convert-hints"
      >
        <li v-if="convertHints.relationCount">
          该政策存在 {{ convertHints.relationCount }} 条版本关系，转换后关系记录会一并删除。
        </li>
        <li v-if="convertHints.charCount > 3000 || convertHints.chunkCount > 6">
          正文约 {{ convertHints.charCount }} 字、{{ convertHints.chunkCount }} 条切片，
          转为通知后会按长文重新拆分。
        </li>
      </ul>

      <p v-if="convertError" class="form-error">{{ convertError }}</p>

      <template #footer>
        <div class="dialog-footer">
          <el-button :disabled="convertSaving" @click="convertVisible = false">
            取消
          </el-button>
          <el-button type="primary" :loading="convertSaving" @click="submitConvert">
            确认转换
          </el-button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.document-admin {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.upload-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.2fr) minmax(0, 0.8fr);
  gap: 14px;
  align-items: start;
}

.upload-panel,
.preview-panel,
.policy-admin {
  overflow: hidden;
}

.panel-heading > h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 20px;
  font-weight: 600;
  line-height: 1.4;
}

.panel-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 9px;
}

.panel-body {
  padding: 16px;
}

.file-drop {
  display: flex;
  align-items: center;
  gap: 11px;
  padding: 13px;
  background: rgba(15, 23, 42, 0.025);
  border: 1px dashed var(--line-strong);
  cursor: pointer;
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
  min-width: 0;
  gap: 2px;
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

.form-grid,
.edit-form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-top: 14px;
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.form-field.is-wide {
  grid-column: 1 / -1;
}

.form-field > span,
.form-field-head > span {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.05em;
}

.form-field-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.source-link {
  color: var(--indigo);
  font-size: 12px;
  font-weight: 600;
  text-decoration: none;
  white-space: nowrap;
}

.source-link:hover {
  color: var(--cinnabar);
  text-decoration: underline;
}

.form-field input {
  width: 100%;
  height: 33px;
  padding: 0 9px;
  color: var(--ink);
  background: var(--surface-strong);
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  font-size: 13px;
  outline: none;
}

.form-field input:focus {
  border-color: var(--indigo);
}

.form-field :deep(.el-select) {
  width: 100%;
}

.form-field :deep(.el-select__wrapper) {
  height: auto;
  min-height: 33px;
  border-radius: var(--radius-sm);
  font-size: 13px;
}

.form-field input::placeholder {
  color: var(--ink-muted);
}

.form-hint {
  color: var(--ink-faint);
  font-size: 13px;
  line-height: 1.55;
}

.convert-lead {
  margin: 0 0 12px;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.7;
}

.convert-check {
  display: flex;
  align-items: center;
  min-width: 0;
}

.convert-hints {
  padding-left: 16px;
  margin-bottom: 0;
}

.form-error {
  padding: 9px 11px;
  margin: 12px 0 0;
  color: var(--cinnabar);
  background: rgba(184, 59, 42, 0.04);
  border-left: 2px solid var(--cinnabar);
  font-size: 13px;
}

.form-actions {
  display: flex;
  justify-content: flex-end;
  gap: 7px;
  padding-top: 13px;
  margin-top: 13px;
  border-top: 1px solid var(--line);
}

.preview-empty {
  padding: 40px 26px;
  text-align: center;
}

.preview-mark {
  display: grid;
  width: 48px;
  height: 48px;
  margin: 0 auto 13px;
  color: var(--indigo);
  border: 1px solid rgba(30, 58, 95, 0.22);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 20px;
  place-items: center;
}

.preview-empty strong {
  display: block;
  font-family: var(--font-display);
  font-size: 15px;
  font-weight: 600;
}

.preview-empty p {
  max-width: 340px;
  margin: 7px auto 0;
  color: var(--ink-faint);
  font-size: 13px;
  line-height: 1.8;
}

.preview-body {
  padding: 14px 16px 16px;
}

.preview-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--line);
}

.preview-head h3 {
  margin: 6px 0 0;
  font-family: var(--font-display);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.45;
}

.preview-head p {
  margin: 4px 0 0;
  color: var(--ink-faint);
  font-size: 13px;
}

.preview-count {
  flex: 0 0 auto;
  color: var(--indigo);
  font-family: var(--font-serif);
  font-size: 19px;
}

.review-list,
.warning-list {
  padding-left: 16px;
  margin: 10px 0 0;
  font-size: 13px;
  line-height: 1.72;
}

.review-list {
  color: var(--cinnabar);
}

.warning-list {
  color: var(--ink-faint);
}

.preview-chunks {
  display: flex;
  flex-direction: column;
  gap: 7px;
  max-height: 320px;
  padding-top: 10px;
  overflow: auto;
}

.preview-chunk {
  display: grid;
  grid-template-columns: 64px minmax(0, 1fr);
  gap: 8px;
  padding: 8px;
  background: rgba(15, 23, 42, 0.025);
  border: 1px solid var(--line);
}

.chunk-no {
  color: var(--ink-faint);
  font-family: var(--font-display);
  font-size: 12px;
}

.preview-chunk h4 {
  margin: 0 0 3px;
  color: var(--ink-faint);
  font-size: 13px;
}

.preview-chunk :deep(.clause-paragraph) {
  font-size: 13px;
  line-height: 1.72;
}

.preview-chunk :deep(.clause-table) {
  font-size: 12px;
}

.preview-chunk :deep(.clause-content) {
  gap: 6px;
}

.preview-chunk small {
  display: block;
  margin-top: 3px;
  color: var(--ink-faint);
  font-size: 12px;
}

.list-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  padding: 11px 16px;
  border-bottom: 1px solid var(--line);
}

.status-select {
  width: 120px;
}

.source-select {
  width: 122px;
}

.category-select {
  width: 132px;
}

.keyword-input {
  width: 200px;
}

.list-loading {
  display: flex;
  flex-direction: column;
  gap: 13px;
  padding: 20px;
}

.list-error {
  padding: 20px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 13px;
}

.policy-table {
  display: flex;
  flex-direction: column;
}

.policy-table-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 18px;
  color: var(--ink-muted);
  background: #f7f5f0;
  border-bottom: 1px solid var(--line);
  font-family: var(--font-mono);
  font-size: 12px;
  letter-spacing: 0.04em;
}

.policy-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 18px;
  border-bottom: 1px solid var(--line);
  transition: background-color var(--dur-fast) var(--ease);
}

.policy-row:last-child {
  border-bottom: 0;
}

.policy-row:hover {
  background: #fbfaf6;
}

.policy-main {
  min-width: 0;
}

.policy-title-row {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  align-items: baseline;
}

.policy-title-row strong {
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.55;
}

.policy-title-row .status-tag {
  font-size: 12px;
}

.policy-row-actions {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.policy-number {
  margin: 3px 0 0;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.policy-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 3px 0;
  margin-top: 4px;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.policy-meta span {
  position: relative;
}

.policy-meta span + span::before {
  margin-right: 9px;
  content: '·';
}

.dialog-footer {
  display: flex;
  justify-content: flex-end;
  gap: 7px;
}

:deep(.admin-dialog) {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
}

:deep(.admin-dialog .el-dialog__title) {
  font-family: var(--font-display);
  font-size: 18px;
  color: var(--ink);
}

@media (max-width: 980px) {
  .upload-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 620px) {
  .form-grid,
  .edit-form {
    grid-template-columns: 1fr;
  }

  .policy-row {
    flex-direction: column;
  }

  .list-toolbar {
    align-items: stretch;
  }

  .status-select,
  .source-select,
  .category-select,
  .keyword-input {
    width: 100%;
  }
}
</style>
