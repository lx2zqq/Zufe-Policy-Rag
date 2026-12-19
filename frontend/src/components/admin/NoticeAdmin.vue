<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { onActivated, onMounted, reactive, ref, watch } from 'vue'

import {
  convertNoticeToPolicy,
  deleteNotice,
  parseNoticeImage,
  patchNotice,
  rolloverNotices,
} from '@/api/admin'
import type {
  NoticeSemesterRolloverRequest,
  NoticeSemesterRolloverResponse,
  NoticeToPolicyRequest,
  NoticeUpdateRequest,
} from '@/api/admin'
import { listNotices } from '@/api/notices'
import type {
  NoticeAttachmentLink,
  NoticeListItem,
  NoticeSortBy,
  NoticeSourcePortal,
  NoticeType,
} from '@/api/notices'
import { getPolicyMeta } from '@/api/policies'
import type { PolicySourcePortal, PolicyStatus } from '@/api/policies'
import GradeScopeInput from '@/components/admin/GradeScopeInput.vue'
import PaginationBar from '@/components/common/PaginationBar.vue'
import { useBeforeUnloadGuard } from '@/composables/useBeforeUnloadGuard'
import {
  NOTICE_TYPE_LABELS,
  POLICY_STATUS_LABELS,
  SOURCE_PORTAL_LABELS,
  SOURCE_PORTAL_OPTIONS,
  errorMessage,
  formatDate,
  formatDateTime,
  safeExternalUrl,
  truncate,
} from '@/utils/display'

const props = defineProps<{
  refreshToken?: number
}>()

const emit = defineEmits<{
  changed: [payload?: { policies?: boolean }]
}>()

const sourceOptions = SOURCE_PORTAL_OPTIONS

const policyStatusOptions: Array<{ value: PolicyStatus | ''; label: string }> = [
  { value: '', label: '自动判定' },
  { value: 'effective', label: POLICY_STATUS_LABELS.effective },
  { value: 'repealed', label: POLICY_STATUS_LABELS.repealed },
  { value: 'pending_review', label: POLICY_STATUS_LABELS.pending_review },
]

const policyCategories = ref<string[]>([])

const sortOptions: Array<{ value: NoticeSortBy; label: string }> = [
  { value: 'publish_date', label: '按发布时间' },
  { value: 'fetched_at', label: '按最新抓取' },
]

const typeOptions: Array<{ value: NoticeType | ''; label: string }> = [
  { value: '', label: '全部类型' },
  { value: 'notice', label: NOTICE_TYPE_LABELS.notice },
  { value: 'guide', label: NOTICE_TYPE_LABELS.guide },
  { value: 'calendar', label: NOTICE_TYPE_LABELS.calendar },
]

const IMAGE_URL_RE = /\.(jpe?g|png|gif|webp|bmp)(?:[?#].*)?$/i

const result = ref({
  items: [] as NoticeListItem[],
  page: 1,
  page_size: 10,
  total: 0,
  pages: 0,
})
const loading = ref(false)
const loadError = ref('')
const busyId = ref<number | null>(null)
const parsingId = ref<number | null>(null)
const deletingId = ref<number | null>(null)
const filters = reactive<{
  type: NoticeType | ''
  source_portal: NoticeSourcePortal | ''
  sort_by: NoticeSortBy
  keyword: string
}>({
  type: '',
  source_portal: '',
  sort_by: 'publish_date',
  keyword: '',
})

const convertVisible = ref(false)
const convertSaving = ref(false)
const convertError = ref('')
const convertTarget = ref<NoticeListItem | null>(null)
const convertForm = reactive<{
  source_portal: PolicySourcePortal
  category: string
  status: PolicyStatus | ''
  applicable_grades: string[]
}>({
  source_portal: 'open',
  category: '',
  status: '',
  applicable_grades: [],
})

const editVisible = ref(false)
const editSaving = ref(false)
const editError = ref('')
const editTarget = ref<NoticeListItem | null>(null)
const editForm = reactive<{
  title: string
  notice_type: NoticeType
  source_portal: NoticeSourcePortal
  source_url: string
  publish_date: string
  content: string
  attachment_text: string
  is_expired: boolean
  is_pinned: boolean
}>({
  title: '',
  notice_type: 'notice',
  source_portal: 'zufe',
  source_url: '',
  publish_date: '',
  content: '',
  attachment_text: '',
  is_expired: false,
  is_pinned: false,
})

const rolloverVisible = ref(false)
const rolloverLoading = ref(false)
const rolloverApplying = ref(false)
const rolloverError = ref('')

useBeforeUnloadGuard(
  () =>
    parsingId.value !== null ||
    convertSaving.value ||
    rolloverApplying.value,
)
const rolloverForm = reactive({
  current_start: '',
  archive_start: '',
  only_current: false,
})
const rolloverPreview = ref<NoticeSemesterRolloverResponse | null>(null)

onMounted(() => {
  void loadNotices()
  void loadPolicyCategories()
})

let categoriesActivated = false

onActivated(() => {
  // 首次激活已由 onMounted 加载；之后切回通知页时同步政策页新建的分类。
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
    // 分类候选加载失败不阻塞通知管理主流程。
  }
}

watch(
  () => props.refreshToken,
  (value, previous) => {
    if (value === undefined || value === previous) {
      return
    }
    // 管理页刷新通知成功后，列表组件即使正在挂载也同步重新拉取。
    result.value.page = 1
    void loadNotices()
  },
)

async function loadNotices(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    result.value = await listNotices({
      page: result.value.page,
      page_size: result.value.page_size,
      notice_type: filters.type || undefined,
      source_portal: filters.source_portal || undefined,
      sort_by: filters.sort_by,
      keyword: filters.keyword.trim() || undefined,
      only_active: false,
      semester_only: false,
    })
  } catch (error) {
    loadError.value = errorMessage(error, '通知列表加载失败')
  } finally {
    loading.value = false
  }
}

function applyFilters(): void {
  result.value.page = 1
  void loadNotices()
}

function resetFilters(): void {
  filters.type = ''
  filters.source_portal = ''
  filters.sort_by = 'publish_date'
  filters.keyword = ''
  applyFilters()
}

function goToPage(page: number): void {
  if (page < 1 || page > result.value.pages || page === result.value.page) {
    return
  }
  result.value.page = page
  void loadNotices()
}

async function toggleExpired(notice: NoticeListItem): Promise<void> {
  const nextValue = !notice.is_expired
  try {
    await ElMessageBox.confirm(
      nextValue
        ? `将「${notice.title}」标记为已过期？过期通知不会再作为有效时效信息展示。`
        : `将「${notice.title}」恢复为未过期？`,
      nextValue ? '标记过期' : '恢复未过期',
      {
        confirmButtonText: '确认',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  busyId.value = notice.id
  try {
    const response = await patchNotice(notice.id, { is_expired: nextValue })
    replaceNotice(response.notice)
    ElMessage.success(response.message)
    emit('changed')
  } catch (error) {
    ElMessage.error(errorMessage(error, '通知状态更新失败'))
  } finally {
    busyId.value = null
  }
}

async function removeNotice(notice: NoticeListItem): Promise<void> {
  if (deletingId.value !== null) {
    return
  }
  try {
    await ElMessageBox.confirm(
      `将永久删除通知「${notice.title}」及其切片，并自动拉黑来源网址，后续同步不再重新抓取。此操作不可撤销，确认删除？`,
      '删除通知',
      {
        confirmButtonText: '确认删除',
        cancelButtonText: '取消',
        type: 'warning',
        confirmButtonClass: 'el-button--danger',
      },
    )
  } catch {
    return
  }
  deletingId.value = notice.id
  try {
    await deleteNotice(notice.id)
    ElMessage.success('通知已删除，来源网址已加入拉黑名单')
    if (result.value.items.length === 1 && result.value.page > 1) {
      result.value.page -= 1
    }
    emit('changed')
    await loadNotices()
  } catch (error) {
    ElMessage.error(errorMessage(error, '通知删除失败'))
  } finally {
    deletingId.value = null
  }
}

function isImageNotice(notice: NoticeListItem): boolean {
  if (notice.notice_type === 'calendar') {
    return true
  }
  return notice.attachment_links.some((link) => {
    const url = (typeof link === 'string' ? link : link.url).trim().toLowerCase()
    return url.startsWith('data:image/') || IMAGE_URL_RE.test(url)
  })
}

async function reparseImage(notice: NoticeListItem): Promise<void> {
  if (parsingId.value !== null) {
    return
  }
  parsingId.value = notice.id
  try {
    const response = await parseNoticeImage(notice.id)
    replaceNotice(response.notice)
    ElMessage.success(response.message || '图片正文已重新识别')
    if (response.warnings.length) {
      ElMessage.warning(response.warnings.join('；'))
    }
    emit('changed')
    await loadNotices()
  } catch (error) {
    ElMessage.error(errorMessage(error, '图片重新识别失败'))
  } finally {
    parsingId.value = null
  }
}

function openConvert(notice: NoticeListItem): void {
  convertTarget.value = notice
  convertForm.source_portal = notice.source_portal
  convertForm.category = ''
  convertForm.status = ''
  convertForm.applicable_grades = []
  convertError.value = notice.content?.trim()
    ? ''
    : '该通知正文为空，暂不能转为政策。'
  convertVisible.value = true
  void loadPolicyCategories()
}

async function submitConvert(): Promise<void> {
  const target = convertTarget.value
  if (!target) {
    return
  }
  if (!target.content?.trim()) {
    convertError.value = '该通知正文为空，暂不能转为政策'
    return
  }

  const payload: NoticeToPolicyRequest = {
    source_portal: convertForm.source_portal,
  }
  const category = (convertForm.category ?? '').trim()
  if (category) {
    payload.category = category
  }
  if (convertForm.status) {
    payload.status = convertForm.status
  }
  if (convertForm.applicable_grades.length) {
    payload.applicable_grades = [...convertForm.applicable_grades]
  }

  convertSaving.value = true
  convertError.value = ''
  try {
    const response = await convertNoticeToPolicy(target.id, payload)
    const checklistNote = response.migrated_checklists.length
      ? `，已迁移 ${response.migrated_checklists.length} 条办事清单引用`
      : ''
    ElMessage.success(
      `${response.message} · 生成 ${response.chunk_count} 条政策切片${checklistNote}`,
    )
    if (response.warnings.length) {
      ElMessage.warning(response.warnings.join('；'))
    }
    convertVisible.value = false
    if (result.value.items.length === 1 && result.value.page > 1) {
      result.value.page -= 1
    }
    emit('changed', { policies: true })
    await loadNotices()
    void loadPolicyCategories()
  } catch (error) {
    convertError.value = errorMessage(error, '通知转政策失败')
  } finally {
    convertSaving.value = false
  }
}

function attachmentLine(link: NoticeAttachmentLink): string {
  if (typeof link === 'string') {
    return link
  }
  return link.name.trim() ? `${link.name.trim()} | ${link.url}` : link.url
}

function parseAttachmentLine(line: string): NoticeAttachmentLink {
  const separator = line.indexOf('|')
  if (separator < 0) {
    return line
  }
  const name = line.slice(0, separator).trim()
  const url = line.slice(separator + 1).trim()
  return url ? { name, url } : line
}

function openEdit(notice: NoticeListItem): void {
  editTarget.value = notice
  editForm.title = notice.title
  editForm.notice_type = notice.notice_type
  editForm.source_portal = notice.source_portal
  editForm.source_url = notice.source_url
  editForm.publish_date = notice.publish_date ?? ''
  editForm.content = notice.content ?? ''
  editForm.attachment_text = notice.attachment_links.map(attachmentLine).join('\n')
  editForm.is_expired = notice.is_expired
  editForm.is_pinned = notice.is_pinned
  editError.value = ''
  editVisible.value = true
}

function arraysEqual(left: string[], right: string[]): boolean {
  return left.length === right.length && left.every((value, index) => value === right[index])
}

function buildPatch(): NoticeUpdateRequest {
  const target = editTarget.value
  if (!target) {
    return {}
  }
  const patch: NoticeUpdateRequest = {}
  const title = editForm.title.trim()
  const content = editForm.content.trim()
  const attachmentLines = editForm.attachment_text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
  const targetAttachmentLines = target.attachment_links.map(attachmentLine)

  if (title && title !== target.title) {
    patch.title = title
  }
  if (editForm.notice_type !== target.notice_type) {
    patch.notice_type = editForm.notice_type
  }
  if (editForm.source_portal !== target.source_portal) {
    patch.source_portal = editForm.source_portal
  }
  const sourceUrl = editForm.source_url.trim()
  if (sourceUrl !== target.source_url) {
    if (!sourceUrl) {
      editError.value = '来源网址不能为空'
      return {}
    }
    if (!/^https?:\/\//i.test(sourceUrl)) {
      editError.value = '来源网址需以 http:// 或 https:// 开头'
      return {}
    }
    patch.source_url = sourceUrl
  }
  if (editForm.publish_date !== (target.publish_date ?? '')) {
    patch.publish_date = editForm.publish_date || null
  }
  // 与后端一致按 trim 后比较，避免只改标题/日期时误判正文变更并清空向量。
  if ((content || null) !== (target.content?.trim() || null)) {
    patch.content = content || null
  }
  if (!arraysEqual(attachmentLines, targetAttachmentLines)) {
    patch.attachment_links = attachmentLines.map(parseAttachmentLine)
  }
  if (editForm.is_expired !== target.is_expired) {
    patch.is_expired = editForm.is_expired
  }
  if (editForm.is_pinned !== target.is_pinned) {
    patch.is_pinned = editForm.is_pinned
  }
  return patch
}

async function saveEdit(): Promise<void> {
  if (!editTarget.value) {
    return
  }
  if (!editForm.title.trim()) {
    editError.value = '通知标题不能为空'
    return
  }
  editError.value = ''
  const patch = buildPatch()
  if (editError.value) {
    return
  }
  if (!Object.keys(patch).length) {
    ElMessage.info('没有需要保存的字段变化')
    return
  }
  editSaving.value = true
  try {
    const response = await patchNotice(editTarget.value.id, patch)
    replaceNotice(response.notice)
    ElMessage.success(response.message)
    if (response.embedding_cleared) {
      ElMessage.warning(
        '正文或元数据已变更，该通知切片向量已清空，请到健康度面板重建索引',
      )
    }
    editVisible.value = false
    emit('changed')
    await loadNotices()
  } catch (error) {
    editError.value = errorMessage(error, '通知元数据保存失败')
  } finally {
    editSaving.value = false
  }
}

function openRollover(): void {
  rolloverVisible.value = true
  rolloverError.value = ''
  rolloverPreview.value = null
  void previewRollover()
}

function rolloverPayload(dryRun: boolean): NoticeSemesterRolloverRequest {
  return {
    dry_run: dryRun,
    current_semester_start: rolloverForm.current_start || null,
    archive_before: rolloverForm.only_current
      ? null
      : rolloverForm.archive_start || null,
    only_current_semester: rolloverForm.only_current,
  }
}

async function previewRollover(): Promise<void> {
  rolloverLoading.value = true
  rolloverError.value = ''
  try {
    rolloverPreview.value = await rolloverNotices(rolloverPayload(true))
  } catch (error) {
    rolloverError.value = errorMessage(error, '学期清理预览失败')
  } finally {
    rolloverLoading.value = false
  }
}

async function applyRollover(): Promise<void> {
  rolloverApplying.value = true
  rolloverError.value = ''
  try {
    // 执行前按当前表单再预览一次，避免用户改动日期后仍沿用旧结果。
    const preview = await rolloverNotices(rolloverPayload(true))
    rolloverPreview.value = preview
    try {
      await ElMessageBox.confirm(
        `将归档 ${preview.archive_count} 条、删除 ${preview.delete_count} 条通知，` +
          `并级联清理 ${preview.deleted_chunk_count} 条切片。此操作不可撤销，确认继续？`,
        '确认学期清理',
        {
          confirmButtonText: '确认执行',
          cancelButtonText: '取消',
          type: 'warning',
        },
      )
    } catch {
      return
    }

    const response = await rolloverNotices(rolloverPayload(false))
    ElMessage.success(response.message || '学期清理完成')
    if (response.warnings.length) {
      ElMessage.warning(response.warnings.join('；'))
    }
    rolloverVisible.value = false
    emit('changed')
    await loadNotices()
  } catch (error) {
    rolloverError.value = errorMessage(error, '学期清理执行失败')
  } finally {
    rolloverApplying.value = false
  }
}

function titleSummary(titles: string[], limit = 5): string {
  if (!titles.length) {
    return '无'
  }
  const head = titles.slice(0, limit).join('、')
  return titles.length > limit ? `${head} 等 ${titles.length} 条` : head
}

function replaceNotice(notice: NoticeListItem): void {
  result.value.items = result.value.items.map((item) =>
    item.id === notice.id ? notice : item,
  )
}
</script>

<template>
  <section class="notice-admin surface">
    <div class="panel-heading">
      <h2>通知快照管理</h2>
      <div class="panel-actions">
        <span class="panel-kicker">共 {{ result.total }} 条 · 含已过期</span>
        <el-button size="small" @click="openRollover">学期清理与归档</el-button>
      </div>
    </div>

    <div class="list-toolbar">
      <el-select
        v-model="filters.type"
        class="type-select"
        placeholder="全部类型"
        @change="applyFilters"
      >
        <el-option
          v-for="option in typeOptions"
          :key="option.value"
          :label="option.label"
          :value="option.value"
        />
      </el-select>
      <el-select
        v-model="filters.source_portal"
        class="source-select"
        placeholder="全部来源"
        @change="applyFilters"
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
        v-model="filters.sort_by"
        class="sort-select"
        placeholder="排序"
        @change="applyFilters"
      >
        <el-option
          v-for="option in sortOptions"
          :key="option.value"
          :label="option.label"
          :value="option.value"
        />
      </el-select>
      <el-input
        v-model="filters.keyword"
        class="keyword-input"
        clearable
        placeholder="标题或正文关键词"
        @keydown.enter="applyFilters"
        @clear="applyFilters"
      />
      <el-button size="small" @click="applyFilters">检索</el-button>
      <el-button size="small" @click="resetFilters">重置</el-button>
    </div>

    <div v-if="loading" class="list-loading">
      <span v-for="index in 4" :key="index" class="skeleton-line"></span>
    </div>

    <p v-else-if="loadError" class="list-error">{{ loadError }}</p>

    <div v-else-if="!result.items.length" class="empty">
      <div>
        <div class="empty-mark" aria-hidden="true">通</div>
        <strong>没有匹配的通知快照</strong>
        <p>可调整类型或关键词后重试。</p>
      </div>
    </div>

    <div v-else class="notice-list">
      <article
        v-for="notice in result.items"
        :key="notice.id"
        class="notice-row"
        :class="{ 'is-expired': notice.is_expired }"
      >
        <div class="notice-main">
          <div class="notice-head">
            <span class="notice-type" :class="`is-${notice.notice_type}`">
              {{ NOTICE_TYPE_LABELS[notice.notice_type] ?? notice.notice_type }}
            </span>
            <span
              class="status-tag"
              :class="notice.is_expired ? 'is-expired' : 'is-active'"
            >
              {{ notice.is_expired ? '已过期' : '时效内' }}
            </span>
            <span v-if="notice.is_pinned" class="status-tag is-active">长期保留</span>
            <span class="notice-date">
              {{ SOURCE_PORTAL_LABELS[notice.source_portal] ?? notice.source_portal }} ·
              发布 {{ formatDate(notice.publish_date) }} ·
              抓取 {{ formatDateTime(notice.fetched_at) }}
            </span>
          </div>
          <h3>{{ notice.title }}</h3>
          <p class="notice-excerpt">
            {{ truncate(notice.content ?? '正文暂未采集。', 160) }}
          </p>
          <p class="notice-meta">
            快照 #{{ notice.id }} · 附件 {{ notice.attachment_links.length }} 个
            <template v-if="safeExternalUrl(notice.source_url)">
              ·
              <a
                class="source-link"
                :href="safeExternalUrl(notice.source_url) ?? undefined"
                target="_blank"
                rel="noopener noreferrer"
              >
                查看原文 ↗
              </a>
            </template>
          </p>
        </div>

        <div class="notice-actions">
          <el-button size="small" @click="openEdit(notice)">编辑元数据</el-button>
          <el-button size="small" @click="openConvert(notice)">转为政策</el-button>
          <el-button
            v-if="isImageNotice(notice)"
            size="small"
            :loading="parsingId === notice.id"
            :disabled="parsingId !== null && parsingId !== notice.id"
            @click="reparseImage(notice)"
          >
            重新识别图片
          </el-button>
          <el-button
            size="small"
            :type="notice.is_expired ? 'default' : 'warning'"
            :loading="busyId === notice.id"
            :disabled="busyId !== null && busyId !== notice.id"
            @click="toggleExpired(notice)"
          >
            {{ notice.is_expired ? '恢复未过期' : '标记过期' }}
          </el-button>
          <el-button
            size="small"
            type="danger"
            plain
            :loading="deletingId === notice.id"
            :disabled="deletingId !== null && deletingId !== notice.id"
            @click="removeNotice(notice)"
          >
            删除
          </el-button>
        </div>
      </article>
    </div>

    <PaginationBar
      :page="result.page"
      :pages="result.pages"
      prev-label="上一页"
      next-label="下一页"
      @change="goToPage"
    />

    <el-dialog
      v-model="editVisible"
      title="修正通知元数据"
      width="min(720px, 94vw)"
      class="admin-dialog"
      destroy-on-close
    >
      <div class="edit-form">
        <label class="form-field is-wide">
          <span>通知标题</span>
          <input v-model="editForm.title" type="text" />
        </label>
        <div class="form-field">
          <span>通知类型</span>
          <el-select v-model="editForm.notice_type">
            <el-option label="通知公告" value="notice" />
            <el-option label="办事指南" value="guide" />
            <el-option label="校历" value="calendar" />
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
        <label class="form-field">
          <span>发布日期</span>
          <input v-model="editForm.publish_date" type="date" />
        </label>
        <div class="form-field is-wide">
          <div class="form-field-head">
            <span>来源网址</span>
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
        <div class="form-field is-wide">
          <span>正文</span>
          <el-input
            v-model="editForm.content"
            type="textarea"
            :rows="8"
            resize="none"
            placeholder="正文变更会重建切片并清空切片向量，需要重建索引。"
          />
        </div>
        <div class="form-field is-wide">
          <span>附件链接（每行一个，可写“名称 | URL”）</span>
          <el-input
            v-model="editForm.attachment_text"
            type="textarea"
            :rows="4"
            resize="none"
            placeholder="https://...&#10;校历原图 | https://..."
          />
        </div>
        <label class="expired-check is-wide">
          <input v-model="editForm.is_expired" type="checkbox" />
          <span aria-hidden="true"></span>
          已过期，仅作为历史参考
        </label>
        <label class="pinned-check is-wide">
          <input v-model="editForm.is_pinned" type="checkbox" />
          <span aria-hidden="true"></span>
          长期保留（跳过学期清理）
        </label>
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
      title="转为政策文档"
      width="min(620px, 94vw)"
      class="admin-dialog"
      destroy-on-close
    >
      <p v-if="convertTarget" class="convert-lead">
        将「{{ convertTarget.title }}」转为政策后，原通知及其切片会被删除。
      </p>

      <div class="edit-form">
        <div class="form-field">
          <span>政策来源站点</span>
          <el-select v-model="convertForm.source_portal">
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
          <el-select v-model="convertForm.status" placeholder="自动判定">
            <el-option
              v-for="option in policyStatusOptions"
              :key="option.value"
              :label="option.label"
              :value="option.value"
            />
          </el-select>
        </div>
        <div class="form-field is-wide">
          <span>分类</span>
          <el-select
            v-model="convertForm.category"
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
            v-model="convertForm.applicable_grades"
            placeholder="留空则从正文自动识别"
          />
        </div>
      </div>

      <p class="form-hint convert-hint">
        发文文号、发文日期与适用范围会从通知正文自动提取；正文为空时无法转换。
      </p>

      <p v-if="convertError" class="form-error">{{ convertError }}</p>

      <template #footer>
        <div class="dialog-footer">
          <el-button :disabled="convertSaving" @click="convertVisible = false">
            取消
          </el-button>
          <el-button
            type="primary"
            :loading="convertSaving"
            :disabled="!convertTarget?.content?.trim()"
            @click="submitConvert"
          >
            确认转换
          </el-button>
        </div>
      </template>
    </el-dialog>

    <el-dialog
      v-model="rolloverVisible"
      title="学期清理与归档"
      width="min(680px, 94vw)"
      class="admin-dialog"
      destroy-on-close
    >
      <div class="rollover-form">
        <label class="form-field">
          <span>本学期起始日</span>
          <input
            v-model="rolloverForm.current_start"
            type="date"
            :disabled="rolloverLoading || rolloverApplying"
          />
        </label>
        <label class="form-field">
          <span>上学期起始日（归档边界）</span>
          <input
            v-model="rolloverForm.archive_start"
            type="date"
            :disabled="rolloverForm.only_current || rolloverLoading || rolloverApplying"
          />
        </label>
        <label class="expired-check is-wide">
          <input
            v-model="rolloverForm.only_current"
            type="checkbox"
            :disabled="rolloverLoading || rolloverApplying"
          />
          <span aria-hidden="true"></span>
          仅保留本学期（不归档上学期）
        </label>
      </div>

      <div class="rollover-toolbar">
        <span>本学期起始日留空时使用系统配置；归档边界留空则仅保留本学期。</span>
        <el-button
          size="small"
          :loading="rolloverLoading"
          :disabled="rolloverApplying"
          @click="previewRollover"
        >
          重新预览
        </el-button>
      </div>

      <p v-if="rolloverError" class="form-error">{{ rolloverError }}</p>

      <div v-if="rolloverLoading" class="list-loading">
        <span v-for="index in 3" :key="index" class="skeleton-line"></span>
      </div>

      <div v-else-if="rolloverPreview" class="rollover-preview">
        <div class="rollover-grid">
          <div>
            <span>本学期起始日</span>
            <strong>{{ formatDate(rolloverPreview.current_semester_start) }}</strong>
          </div>
          <div>
            <span>归档边界</span>
            <strong>
              {{
                rolloverPreview.archive_before
                  ? formatDate(rolloverPreview.archive_before)
                  : '仅保留本学期'
              }}
            </strong>
          </div>
          <div>
            <span>将归档</span>
            <strong>{{ rolloverPreview.archive_count }} 条</strong>
          </div>
          <div>
            <span>将删除</span>
            <strong>{{ rolloverPreview.delete_count }} 条</strong>
          </div>
          <div>
            <span>级联清理切片</span>
            <strong>{{ rolloverPreview.deleted_chunk_count }} 条</strong>
          </div>
          <div>
            <span>跳过</span>
            <strong>
              {{ rolloverPreview.skipped_pinned_count }} 置顶 /
              {{ rolloverPreview.skipped_referenced_count }} 引用
            </strong>
          </div>
        </div>

        <dl class="rollover-detail">
          <div>
            <dt>将归档通知</dt>
            <dd>{{ titleSummary(rolloverPreview.archived_titles) }}</dd>
          </div>
          <div>
            <dt>将删除通知</dt>
            <dd>{{ titleSummary(rolloverPreview.deleted_titles) }}</dd>
          </div>
          <div>
            <dt>办事清单引用（不删除）</dt>
            <dd>{{ titleSummary(rolloverPreview.referenced_titles) }}</dd>
          </div>
          <div>
            <dt>置顶通知（不处理）</dt>
            <dd>{{ titleSummary(rolloverPreview.pinned_titles) }}</dd>
          </div>
          <div>
            <dt>指南/校历保护</dt>
            <dd>{{ rolloverPreview.protected_count }} 条不受影响</dd>
          </div>
        </dl>
      </div>

      <template #footer>
        <div class="dialog-footer">
          <el-button :disabled="rolloverApplying" @click="rolloverVisible = false">
            取消
          </el-button>
          <el-button
            type="danger"
            :loading="rolloverApplying"
            :disabled="rolloverApplying || !rolloverPreview || rolloverLoading"
            @click="applyRollover"
          >
            确认执行清理
          </el-button>
        </div>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.notice-admin {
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

.list-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  padding: 11px 16px;
  border-bottom: 1px solid var(--line);
}

.type-select {
  width: 120px;
}

.source-select {
  width: 122px;
}

.sort-select {
  width: 126px;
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

.notice-list {
  display: flex;
  flex-direction: column;
}

.notice-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--line);
}

.notice-row:last-child {
  border-bottom: 0;
}

.notice-row.is-expired {
  background: rgba(15, 23, 42, 0.018);
}

.notice-main {
  min-width: 0;
}

.notice-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.notice-type {
  padding: 1px 6px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  font-size: 12px;
  font-weight: 600;
}

.notice-type.is-notice {
  color: var(--indigo);
  border-color: rgba(30, 58, 95, 0.22);
}

.notice-type.is-guide {
  color: var(--indigo);
  border-color: rgba(30, 58, 95, 0.28);
}

.notice-type.is-calendar {
  color: var(--ink-faint);
  border-color: var(--line);
}

.notice-head .status-tag {
  font-size: 12px;
}

.notice-date {
  color: var(--ink-faint);
  font-size: 12px;
}

.notice-row h3 {
  margin: 7px 0 0;
  font-family: var(--font-display);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.5;
}

.notice-excerpt {
  margin: 5px 0 0;
  color: var(--ink-faint);
  font-size: 13px;
  line-height: 1.72;
}

.notice-meta {
  margin: 4px 0 0;
  color: var(--ink-faint);
  font-family: var(--font-serif);
  font-size: 12px;
}

.notice-actions {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 5px;
  justify-content: flex-end;
}

.edit-form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.convert-lead {
  margin: 0 0 12px;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.7;
}

.convert-hint {
  margin: 10px 0 0;
  color: var(--ink-faint);
  font-size: 13px;
  line-height: 1.6;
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

.form-field input,
.form-field select {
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

.form-field :deep(.el-select) {
  width: 100%;
}

.form-field :deep(.el-select__wrapper) {
  height: auto;
  min-height: 33px;
  border-radius: var(--radius-sm);
  font-size: 13px;
}

.form-field input:focus,
.form-field select:focus {
  border-color: var(--indigo);
}

.expired-check,
.pinned-check {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  color: var(--ink-soft);
  font-size: 13px;
  cursor: pointer;
}

.expired-check input,
.pinned-check input {
  position: absolute;
  opacity: 0;
  pointer-events: none;
}

.expired-check span,
.pinned-check span {
  position: relative;
  width: 26px;
  height: 14px;
  background: rgba(15, 23, 42, 0.12);
  border-radius: 999px;
  transition: background-color var(--dur-fast) var(--ease);
}

.expired-check span::after,
.pinned-check span::after {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 10px;
  height: 10px;
  content: '';
  background: var(--surface-strong);
  border-radius: 50%;
  transition: transform var(--dur-fast) var(--ease);
}

.expired-check input:checked + span {
  background: var(--cinnabar);
}

.pinned-check input:checked + span {
  background: var(--indigo);
}

.expired-check input:checked + span::after,
.pinned-check input:checked + span::after {
  transform: translateX(12px);
}

.form-error {
  padding: 8px 10px;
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

.rollover-form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.rollover-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 0;
  margin-top: 4px;
  color: var(--ink-faint);
  font-size: 12px;
}

.rollover-preview {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.rollover-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}

.rollover-grid > div {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 9px 10px;
  background: var(--surface-muted);
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
}

.rollover-grid span {
  color: var(--ink-faint);
  font-size: 12px;
}

.rollover-grid strong {
  color: var(--ink);
  font-family: var(--font-display);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.5;
}

.rollover-detail {
  display: flex;
  flex-direction: column;
  gap: 7px;
  margin: 0;
}

.rollover-detail > div {
  display: grid;
  grid-template-columns: 130px minmax(0, 1fr);
  gap: 10px;
  padding-bottom: 7px;
  border-bottom: 1px solid var(--line);
}

.rollover-detail > div:last-child {
  padding-bottom: 0;
  border-bottom: 0;
}

.rollover-detail dt {
  color: var(--ink-faint);
  font-size: 12px;
  font-weight: 600;
}

.rollover-detail dd {
  margin: 0;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.65;
  word-break: break-word;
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

@media (max-width: 700px) {
  .notice-row {
    flex-direction: column;
  }

  .notice-actions {
    justify-content: flex-start;
  }

  .edit-form,
  .rollover-form,
  .rollover-grid {
    grid-template-columns: 1fr;
  }

  .rollover-detail > div {
    grid-template-columns: 1fr;
    gap: 3px;
  }

  .type-select,
  .source-select,
  .sort-select,
  .keyword-input {
    width: 100%;
  }
}
</style>
