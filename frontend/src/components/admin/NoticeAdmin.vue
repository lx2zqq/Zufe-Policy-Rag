<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { onMounted, reactive, ref, watch } from 'vue'

import { parseNoticeImage, patchNotice } from '@/api/admin'
import type { NoticeUpdateRequest } from '@/api/admin'
import { listNotices } from '@/api/notices'
import type {
  NoticeAttachmentLink,
  NoticeListItem,
  NoticeType,
} from '@/api/notices'
import PaginationBar from '@/components/common/PaginationBar.vue'
import {
  NOTICE_TYPE_LABELS,
  errorMessage,
  formatDate,
  formatDateTime,
  truncate,
} from '@/utils/display'

const props = defineProps<{
  refreshToken?: number
}>()

const emit = defineEmits<{
  changed: []
}>()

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
const filters = reactive<{ type: NoticeType | ''; keyword: string }>({
  type: '',
  keyword: '',
})

const editVisible = ref(false)
const editSaving = ref(false)
const editError = ref('')
const editTarget = ref<NoticeListItem | null>(null)
const editForm = reactive<{
  title: string
  notice_type: NoticeType
  publish_date: string
  content: string
  attachment_text: string
  is_expired: boolean
}>({
  title: '',
  notice_type: 'notice',
  publish_date: '',
  content: '',
  attachment_text: '',
  is_expired: false,
})

onMounted(() => {
  void loadNotices()
})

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
  editForm.publish_date = notice.publish_date ?? ''
  editForm.content = notice.content ?? ''
  editForm.attachment_text = notice.attachment_links.map(attachmentLine).join('\n')
  editForm.is_expired = notice.is_expired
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
  const patch = buildPatch()
  if (!Object.keys(patch).length) {
    ElMessage.info('没有需要保存的字段变化')
    return
  }
  editSaving.value = true
  editError.value = ''
  try {
    const response = await patchNotice(editTarget.value.id, patch)
    replaceNotice(response.notice)
    ElMessage.success(response.message)
    if (response.embedding_cleared) {
      ElMessage.warning('正文已变更，该通知向量已清空，请到健康度面板重建索引')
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
      <span class="panel-kicker">共 {{ result.total }} 条 · 含已过期</span>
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
            <span class="notice-date">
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
          </p>
        </div>

        <div class="notice-actions">
          <el-button size="small" @click="openEdit(notice)">编辑元数据</el-button>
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
        <label class="form-field">
          <span>通知类型</span>
          <el-select v-model="editForm.notice_type">
            <el-option label="通知公告" value="notice" />
            <el-option label="办事指南" value="guide" />
            <el-option label="校历" value="calendar" />
          </el-select>
        </label>
        <label class="form-field">
          <span>发布日期</span>
          <input v-model="editForm.publish_date" type="date" />
        </label>
        <label class="form-field is-wide">
          <span>正文</span>
          <el-input
            v-model="editForm.content"
            type="textarea"
            :rows="8"
            resize="none"
            placeholder="正文变更会清空该通知的向量，需要重建索引。"
          />
        </label>
        <label class="form-field is-wide">
          <span>附件链接（每行一个，可写“名称 | URL”）</span>
          <el-input
            v-model="editForm.attachment_text"
            type="textarea"
            :rows="4"
            resize="none"
            placeholder="https://...&#10;校历原图 | https://..."
          />
        </label>
        <label class="expired-check is-wide">
          <input v-model="editForm.is_expired" type="checkbox" />
          <span aria-hidden="true"></span>
          已过期，仅作为历史参考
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

.keyword-input {
  width: 220px;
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

.form-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.form-field.is-wide {
  grid-column: 1 / -1;
}

.form-field > span {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.05em;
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
  min-height: 33px;
  height: 33px;
  border-radius: var(--radius-sm);
  font-size: 13px;
}

.form-field input:focus,
.form-field select:focus {
  border-color: var(--indigo);
}

.expired-check {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  color: var(--ink-soft);
  font-size: 13px;
  cursor: pointer;
}

.expired-check input {
  position: absolute;
  opacity: 0;
  pointer-events: none;
}

.expired-check span {
  position: relative;
  width: 26px;
  height: 14px;
  background: rgba(15, 23, 42, 0.12);
  border-radius: 999px;
  transition: background-color var(--dur-fast) var(--ease);
}

.expired-check span::after {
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

.expired-check input:checked + span::after {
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

  .edit-form {
    grid-template-columns: 1fr;
  }

  .type-select,
  .keyword-input {
    width: 100%;
  }
}
</style>
