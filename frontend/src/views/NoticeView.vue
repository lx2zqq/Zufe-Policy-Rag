<script setup lang="ts">
import type { ComponentPublicInstance } from 'vue'
import {
  nextTick,
  onActivated,
  onBeforeUnmount,
  onDeactivated,
  onMounted,
  reactive,
  ref,
  watch,
} from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { listNotices } from '@/api/notices'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import PaginationBar from '@/components/common/PaginationBar.vue'
import SearchInput from '@/components/common/SearchInput.vue'
import ClauseContent from '@/components/policy/ClauseContent.vue'
import type {
  NoticeAttachmentLink,
  NoticeListItem,
  NoticeSourcePortal,
} from '@/api/notices'
import { useFreshnessStore } from '@/stores/freshness'
import {
  NOTICE_SOURCE_PORTAL_LABELS,
  errorMessage,
  formatDate,
  safeExternalUrl,
} from '@/utils/display'

defineOptions({ name: 'NoticeView' })

interface ResolvedAttachment {
  name: string
  url: string
}

const DYNAMIC_ATTACHMENT_RE = /download\.jsp|downloadattachurl|wbfileid/i

const sourceOptions: Array<{ value: NoticeSourcePortal | ''; label: string }> = [
  { value: '', label: '全部来源' },
  { value: 'open', label: NOTICE_SOURCE_PORTAL_LABELS.open },
  { value: 'zufe', label: NOTICE_SOURCE_PORTAL_LABELS.zufe },
  { value: 'xsgl', label: NOTICE_SOURCE_PORTAL_LABELS.xsgl },
  { value: 'jwc', label: NOTICE_SOURCE_PORTAL_LABELS.jwc },
]

const filters = reactive<{
  source: NoticeSourcePortal | ''
  semesterOnly: boolean
  keyword: string
}>({
  source: '',
  semesterOnly: true,
  keyword: '',
})

const route = useRoute()
const router = useRouter()
const freshness = useFreshnessStore()
// 记录最近一次同步通知数据的版本，激活时据此判断是否需要静默刷新。
const seenNoticesVersion = ref(freshness.noticesVersion)
const result = ref({
  items: [] as NoticeListItem[],
  page: 1,
  page_size: 8,
  total: 0,
  pages: 0,
})
const loading = ref(false)
const loadError = ref('')
const expandedIds = ref<number[]>([])
const overflowingIds = ref<number[]>([])
const pageRef = ref<HTMLElement | null>(null)
const previewRefs = new Map<number, HTMLElement>()
let searchTimer: number | undefined
let loadRequestSeq = 0
let viewActive = true
let disposed = false
let measureFrame: number | undefined
let resizeObserver: ResizeObserver | null = null

const VALID_SOURCES = new Set<NoticeSourcePortal>(['open', 'zufe', 'xsgl', 'jwc'])

function readQueryString(raw: unknown): string {
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' ? value.trim() : ''
}

function readQueryPage(raw: unknown): number {
  const parsed = Number(readQueryString(raw))
  return Number.isInteger(parsed) && parsed > 0 ? parsed : 1
}

function readRouteSemesterOnly(): boolean | null {
  const raw = readQueryString(route.query.semesterOnly)
  if (raw === '0' || raw === 'false') {
    return false
  }
  if (raw === '1' || raw === 'true') {
    return true
  }
  return null
}

function hydrateFromRoute(): boolean {
  let changed = false
  const keyword = readQueryString(route.query.keyword)
  const rawSource = readQueryString(route.query.source)
  const nextSource: NoticeSourcePortal | '' = VALID_SOURCES.has(rawSource as NoticeSourcePortal)
    ? (rawSource as NoticeSourcePortal)
    : ''
  const explicitSemester = readRouteSemesterOnly()
  // 从办事清单跳往 /notices?keyword=... 且未显式指定 semesterOnly 时，默认放开本学期筛选。
  const nextSemesterOnly =
    explicitSemester !== null ? explicitSemester : !keyword
  const nextPage = readQueryPage(route.query.page)

  if (filters.keyword.trim() !== keyword) {
    filters.keyword = keyword
    changed = true
  }
  if (filters.source !== nextSource) {
    filters.source = nextSource
    changed = true
  }
  if (filters.semesterOnly !== nextSemesterOnly) {
    filters.semesterOnly = nextSemesterOnly
    changed = true
  }
  if (result.value.page !== nextPage) {
    result.value.page = nextPage
    changed = true
  }
  return changed
}

function syncRouteQuery(): void {
  if (route.name !== 'notices') {
    return
  }
  const keyword = filters.keyword.trim()
  const nextSource = filters.source || undefined
  const nextKeyword = keyword || undefined
  // 默认仅看本学期：无 keyword 时省略；有 keyword 时显式标记，避免刷新被误判为外链跳转。
  const nextSemester = filters.semesterOnly
    ? keyword
      ? '1'
      : undefined
    : '0'
  const nextPage = result.value.page > 1 ? String(result.value.page) : undefined

  const currentSource = readQueryString(route.query.source) || undefined
  const currentKeyword = readQueryString(route.query.keyword) || undefined
  const currentSemester = readQueryString(route.query.semesterOnly) || undefined
  const currentPage = readQueryString(route.query.page) || undefined
  if (
    currentSource === nextSource &&
    currentKeyword === nextKeyword &&
    currentSemester === nextSemester &&
    currentPage === nextPage
  ) {
    return
  }

  const nextQuery = { ...route.query }
  if (nextSource) {
    nextQuery.source = nextSource
  } else {
    delete nextQuery.source
  }
  if (nextKeyword) {
    nextQuery.keyword = nextKeyword
  } else {
    delete nextQuery.keyword
  }
  if (nextSemester) {
    nextQuery.semesterOnly = nextSemester
  } else {
    delete nextQuery.semesterOnly
  }
  if (nextPage) {
    nextQuery.page = nextPage
  } else {
    delete nextQuery.page
  }
  void router.replace({ path: route.path, query: nextQuery })
}

onMounted(() => {
  hydrateFromRoute()
  void loadNotices()
  if (typeof ResizeObserver !== 'undefined' && pageRef.value) {
    resizeObserver = new ResizeObserver(() => {
      scheduleOverflowMeasure()
    })
    resizeObserver.observe(pageRef.value)
  }
  window.addEventListener('resize', handleWindowResize)
  void document.fonts?.ready.then(() => {
    if (!disposed) {
      scheduleOverflowMeasure()
    }
  })
  scheduleOverflowMeasure()
})

onBeforeUnmount(() => {
  disposed = true
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
  }
  clearMeasureFrame()
  window.removeEventListener('resize', handleWindowResize)
  if (resizeObserver) {
    resizeObserver.disconnect()
    resizeObserver = null
  }
})

onDeactivated(() => {
  viewActive = false
})

onActivated(() => {
  // 缓存页重新激活时补处理带筛选/keyword 进入的场景，恢复无 query 返回的筛选 URL，并同步管理端改动。
  let routeApplied = false
  if (route.name === 'notices') {
    if (Object.keys(route.query).length === 0) {
      syncRouteQuery()
    } else {
      routeApplied = applyRouteKeyword(true)
      if (!routeApplied && hydrateFromRoute()) {
        void loadNotices()
        routeApplied = true
      }
    }
  }
  if (seenNoticesVersion.value !== freshness.noticesVersion) {
    seenNoticesVersion.value = freshness.noticesVersion
    // route query 触发的加载已拿到最新数据时无需重复拉取。
    if (!routeApplied) {
      void loadNotices({ silent: true, preserveExpanded: true })
    }
  }
  viewActive = true
  scheduleOverflowMeasure()
})

watch(
  () => [
    route.query.source,
    route.query.semesterOnly,
    route.query.keyword,
    route.query.page,
  ],
  () => {
    // 缓存期间 watch 仍会触发，非当前页时忽略其他路由的 query 变化。
    if (!viewActive || route.name !== 'notices') {
      return
    }
    if (hydrateFromRoute()) {
      void loadNotices()
    }
  },
)

function applyRouteKeyword(forceReset = false): boolean {
  const keyword = routeKeyword()
  if (!keyword) {
    return false
  }
  const explicitSemester = readRouteSemesterOnly()
  if (explicitSemester !== null) {
    if (hydrateFromRoute()) {
      void loadNotices()
      return true
    }
    return false
  }
  const keywordChanged = keyword !== filters.keyword
  const filtersDirty = filters.source !== '' || filters.semesterOnly !== false
  if (!keywordChanged && (!forceReset || !filtersDirty)) {
    return false
  }
  filters.keyword = keyword
  filters.source = ''
  // 从办事清单跳到往期来源通知时，关闭“本学期”筛选避免显示空页。
  filters.semesterOnly = false
  applyFilters()
  return true
}

function routeKeyword(): string {
  const raw = route.query.keyword
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' ? value.trim() : ''
}

function scheduleSearch(): void {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
  }
  searchTimer = window.setTimeout(() => {
    searchTimer = undefined
    applyFilters()
  }, 300)
}

function clearSearch(): void {
  filters.keyword = ''
  applyFilters()
}

function askAboutNotice(notice: NoticeListItem): void {
  void router.push({
    path: '/chat',
    query: {
      draft: `关于《${notice.title}》，`,
    },
  })
}

async function loadNotices(
  options: { silent?: boolean; preserveExpanded?: boolean } = {},
): Promise<void> {
  const requestId = ++loadRequestSeq
  if (!options.silent) {
    loading.value = true
    loadError.value = ''
  }
  try {
    const response = await listNotices({
      page: result.value.page,
      page_size: result.value.page_size,
      exclude_calendar: true,
      source_portal: filters.source || undefined,
      only_active: filters.semesterOnly,
      semester_only: filters.semesterOnly,
      keyword: filters.keyword.trim() || undefined,
    })
    if (requestId !== loadRequestSeq) {
      return
    }
    result.value = response
    if (options.preserveExpanded) {
      // 刷新后仅保留仍存在的通知的展开状态。
      const validIds = new Set(response.items.map((item) => item.id))
      expandedIds.value = expandedIds.value.filter((id) => validIds.has(id))
    } else {
      expandedIds.value = []
    }
    scheduleOverflowMeasure()
  } catch (error) {
    if (requestId !== loadRequestSeq) {
      return
    }
    if (!options.silent) {
      loadError.value = errorMessage(error, '通知加载失败')
    }
  } finally {
    if (requestId === loadRequestSeq) {
      loading.value = false
    }
  }
}

function applyFilters(): void {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
    searchTimer = undefined
  }
  result.value.page = 1
  syncRouteQuery()
  void loadNotices()
}

function resetFilters(): void {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
    searchTimer = undefined
  }
  filters.source = ''
  filters.semesterOnly = true
  filters.keyword = ''
  result.value.page = 1
  syncRouteQuery()
  void loadNotices()
}

function goToPage(page: number): void {
  if (page < 1 || page > result.value.pages || page === result.value.page) {
    return
  }
  result.value.page = page
  syncRouteQuery()
  void loadNotices()
}

function isExpanded(id: number): boolean {
  return expandedIds.value.includes(id)
}

function toggleExpanded(id: number): void {
  if (isExpanded(id)) {
    expandedIds.value = expandedIds.value.filter((item) => item !== id)
  } else {
    expandedIds.value = [...expandedIds.value, id]
  }
  scheduleOverflowMeasure()
}

function canToggle(notice: NoticeListItem): boolean {
  return isExpanded(notice.id) || overflowingIds.value.includes(notice.id)
}

function setPreviewRef(
  id: number,
  element: Element | ComponentPublicInstance | null,
): void {
  if (element instanceof HTMLElement) {
    previewRefs.set(id, element)
    return
  }
  const current = previewRefs.get(id)
  if (current && !current.isConnected) {
    previewRefs.delete(id)
  }
}

function sameIdList(left: number[], right: number[]): boolean {
  return left.length === right.length && left.every((id, index) => id === right[index])
}

function clearMeasureFrame(): void {
  if (measureFrame !== undefined) {
    window.cancelAnimationFrame(measureFrame)
    measureFrame = undefined
  }
}

function measurePreviewOverflow(): void {
  if (disposed) {
    return
  }
  const next: number[] = []
  for (const notice of result.value.items) {
    if (isExpanded(notice.id)) {
      continue
    }
    const element = previewRefs.get(notice.id)
    if (!element || element.clientWidth <= 0) {
      continue
    }
    if (element.scrollHeight > element.clientHeight + 1) {
      next.push(notice.id)
    }
  }
  if (!sameIdList(overflowingIds.value, next)) {
    overflowingIds.value = next
  }
}

function scheduleOverflowMeasure(): void {
  if (disposed) {
    return
  }
  clearMeasureFrame()
  void nextTick(() => {
    if (disposed) {
      return
    }
    measureFrame = window.requestAnimationFrame(() => {
      measureFrame = undefined
      measurePreviewOverflow()
    })
  })
}

function handleWindowResize(): void {
  scheduleOverflowMeasure()
}

function readablePreview(content: string): string {
  return content
    .replace(/\r\n?/g, '\n')
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) =>
      line
        .replace(/^\s*\|\s*/, '')
        .replace(/\s*\|\s*$/, '')
        .replace(/\s*\|\s*/g, ' · '),
    )
    .join('\n')
}

function contentText(notice: NoticeListItem): string {
  const content = notice.content?.trim() ?? ''
  if (!content) {
    return '正文暂未采集'
  }
  return readablePreview(content)
}

function rawAttachment(link: NoticeAttachmentLink): ResolvedAttachment {
  if (typeof link === 'string') {
    return { name: '', url: link }
  }
  return { name: link.name?.trim() ?? '', url: link.url }
}

function attachmentName(link: ResolvedAttachment, index: number): string {
  if (link.name) {
    return link.name
  }
  const fallback = `附件 ${index + 1}`
  if (DYNAMIC_ATTACHMENT_RE.test(link.url)) {
    return fallback
  }
  try {
    const path = decodeURIComponent(new URL(link.url).pathname)
    const basename = path.split('/').filter(Boolean).pop() ?? ''
    if (!basename || basename.toLowerCase().endsWith('.jsp')) {
      return fallback
    }
    return basename
  } catch {
    return fallback
  }
}

function safeAttachments(notice: NoticeListItem): ResolvedAttachment[] {
  const seen = new Set<string>()
  const items: ResolvedAttachment[] = []
  for (const link of notice.attachment_links) {
    const resolved = rawAttachment(link)
    const safeUrl = safeExternalUrl(resolved.url)
    if (!safeUrl || seen.has(safeUrl)) {
      continue
    }
    seen.add(safeUrl)
    items.push({ name: resolved.name, url: safeUrl })
  }
  return items
}
</script>

<template>
  <section ref="pageRef" class="page-shell notice-page">
    <div class="filter-bar">
      <SearchInput
        v-model="filters.keyword"
        width="290px"
        placeholder="搜索通知"
        @input="scheduleSearch"
        @search="applyFilters"
        @clear="clearSearch"
      />

      <el-select
        v-model="filters.source"
        class="toolbar-select"
        placeholder="全部来源"
        aria-label="来源"
        @change="applyFilters"
      >
        <el-option
          v-for="option in sourceOptions"
          :key="option.value"
          :label="option.label"
          :value="option.value"
        />
      </el-select>

      <label class="active-toggle" title="默认只看本学期通知；关闭后可查看往期归档">
        <input v-model="filters.semesterOnly" type="checkbox" @change="applyFilters" />
        <span aria-hidden="true"></span>
        本学期
      </label>

      <button type="button" class="reset-button" @click="resetFilters">重置</button>
      <span class="filter-count">{{ result.total }} 条</span>
    </div>

    <section class="notice-panel surface">
      <div class="list-head">
        <span>通知公告</span>
        <span>{{ result.page }} / {{ result.pages || 1 }}</span>
      </div>

        <div v-if="loading" class="list-loading">
          <div v-for="index in 4" :key="index" class="loading-card">
            <span class="skeleton-line short"></span>
            <span class="skeleton-line"></span>
            <span class="skeleton-line medium"></span>
          </div>
        </div>

        <ErrorBanner v-else-if="loadError" class="list-error-banner" :message="loadError" />

        <div v-else-if="!result.items.length" class="empty">
          <div>
            <strong>没有匹配的通知</strong>
            <p>调整筛选条件后重试</p>
          </div>
        </div>

        <div v-else class="notice-list">
          <article
            v-for="notice in result.items"
            :key="notice.id"
            class="notice-item"
            :class="{ 'is-expired': notice.is_expired }"
          >
            <div class="notice-main">
              <div class="notice-meta">
                <span class="notice-source">
                  {{ NOTICE_SOURCE_PORTAL_LABELS[notice.source_portal] ?? notice.source_portal }}
                </span>
                <span v-if="notice.is_expired" class="status-tag is-expired">已过期</span>
                <span class="notice-date">{{ formatDate(notice.publish_date) }}</span>
              </div>

              <h3>{{ notice.title }}</h3>
              <p
                v-if="!isExpanded(notice.id)"
                :ref="(element) => setPreviewRef(notice.id, element)"
                class="notice-content"
              >
                {{ contentText(notice) }}
              </p>
              <ClauseContent
                v-else
                class="notice-content-rich"
                :content="notice.content ?? ''"
              />

              <button
                v-if="canToggle(notice)"
                type="button"
                class="expand-button"
                :aria-expanded="isExpanded(notice.id)"
                @click="toggleExpanded(notice.id)"
              >
                {{ isExpanded(notice.id) ? '收起' : '展开' }}
              </button>

              <div v-if="safeAttachments(notice).length" class="attachment-list">
                <a
                  v-for="(link, index) in safeAttachments(notice)"
                  :key="link.url"
                  class="attachment-chip"
                  :href="link.url"
                  :title="attachmentName(link, index)"
                  :aria-label="`附件：${attachmentName(link, index)}`"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  <svg viewBox="0 0 20 20" aria-hidden="true">
                    <path
                      d="M14.3 8.6 8.8 14.1a3.1 3.1 0 0 1-4.4-4.4l6-6a2.2 2.2 0 0 1 3.1 3.1L7.6 12.7a1.2 1.2 0 0 1-1.7-1.7l5.4-5.4"
                      fill="none"
                      stroke="currentColor"
                      stroke-linecap="round"
                      stroke-width="1.2"
                    />
                  </svg>
                  <span class="attachment-name">{{ attachmentName(link, index) }}</span>
                </a>
              </div>
            </div>

            <div class="notice-actions">
              <button type="button" class="notice-ask" @click="askAboutNotice(notice)">
                针对此通知提问
              </button>
              <a
                v-if="safeExternalUrl(notice.source_url)"
                class="notice-link"
                :href="safeExternalUrl(notice.source_url) ?? undefined"
                target="_blank"
                rel="noopener noreferrer"
              >
                <span>原文</span>
                <svg viewBox="0 0 12 12" aria-hidden="true">
                  <path
                    d="M4.5 2.5h5v5M9.5 2.5 3 9M2.5 4.8v4.7h4.7"
                    fill="none"
                    stroke="currentColor"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                    stroke-width="1.1"
                  />
                </svg>
              </a>
            </div>
          </article>
        </div>

        <PaginationBar
          :page="result.page"
          :pages="result.pages"
          @change="goToPage"
        />
    </section>
  </section>
</template>

<style scoped>
.notice-page {
  max-width: 1040px;
  padding-top: 18px;
}

.filter-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 14px;
}

.toolbar-select {
  width: 132px;
}

.toolbar-select :deep(.el-select__wrapper) {
  min-height: 36px;
  height: 36px;
  border-radius: 11px;
  font-size: 13px;
}

.toolbar-select :deep(.el-select__placeholder),
.toolbar-select :deep(.el-select__selected-item) {
  color: var(--ink-soft);
  font-size: 13px;
}

.active-toggle {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  color: var(--ink-faint);
  font-size: 12px;
  cursor: pointer;
  white-space: nowrap;
}

.active-toggle input {
  position: absolute;
  opacity: 0;
  pointer-events: none;
}

.active-toggle span {
  position: relative;
  width: 28px;
  height: 16px;
  background: rgba(16, 24, 40, 0.12);
  border-radius: 999px;
  box-shadow: inset 0 1px 2px rgba(16, 24, 40, 0.08);
  transition: background-color var(--dur) var(--ease);
}

.active-toggle span::after {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 12px;
  height: 12px;
  content: '';
  background: #fff;
  border-radius: 50%;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.2);
  transition: transform var(--dur) var(--ease);
}

.active-toggle input:checked + span {
  background: var(--indigo);
}

.active-toggle input:checked + span::after {
  transform: translateX(12px);
}

.reset-button {
  padding: 5px 8px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 7px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.reset-button:hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.filter-count {
  margin-left: auto;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.notice-panel {
  overflow: hidden;
}

.list-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 13px 18px;
  color: var(--ink-faint);
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.9), rgba(250, 248, 242, 0.72));
  border-bottom: 1px solid var(--line);
  font-size: 12px;
}

.list-head span:first-child {
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.05em;
}

.list-head span:last-child {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.list-loading {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px;
}

.loading-card {
  display: flex;
  flex-direction: column;
  gap: 9px;
  padding: 14px;
  background: #fbfaf6;
  border: 1px solid rgba(16, 24, 40, 0.04);
  border-radius: 12px;
}

.loading-card .short {
  width: 22%;
}

.loading-card .medium {
  width: 68%;
}

.list-error {
  padding: 24px 18px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 13px;
}

.notice-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
}

.notice-item {
  display: flex;
  gap: 14px;
  justify-content: space-between;
  padding: 16px;
  overflow: hidden;
  background: linear-gradient(180deg, #fff, #fdfcf9);
  border: 1px solid rgba(16, 24, 40, 0.07);
  border-radius: 14px;
  box-shadow:
    0 1px 2px rgba(15, 23, 42, 0.03),
    0 8px 22px -22px rgba(30, 58, 95, 0.35);
  transition:
    border-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.notice-item:hover {
  border-color: rgba(30, 58, 95, 0.13);
  box-shadow: var(--shadow-card);
  transform: translateY(-1px);
}

.notice-item.is-expired {
  background: #fcfbf8;
}

.notice-main {
  flex: 1;
  min-width: 0;
}

.notice-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  align-items: center;
}

.notice-meta .status-tag {
  font-size: 12px;
}

.notice-source {
  color: var(--ink-faint);
  font-size: 12px;
  font-weight: 500;
}

.notice-date {
  margin-left: auto;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.notice-item h3 {
  margin: 9px 0 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 20px;
  font-weight: 600;
  line-height: 1.45;
  letter-spacing: 0.005em;
}

.notice-content {
  display: -webkit-box;
  margin: 10px 0 0;
  overflow: hidden;
  color: var(--ink-soft);
  font-size: 15px;
  line-height: 1.8;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 4;
}

.notice-content-rich {
  margin-top: 10px;
}

.expand-button {
  padding: 2px 0;
  margin-top: 6px;
  color: var(--indigo);
  background: transparent;
  border: 0;
  font-size: 13px;
  cursor: pointer;
  text-underline-offset: 3px;
}

.expand-button:hover {
  text-decoration: underline;
}

.attachment-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 10px;
}

.attachment-chip {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  max-width: min(100%, 360px);
  padding: 5px 9px;
  color: var(--ink-soft);
  background: #fbfaf6;
  border: 1px solid rgba(16, 24, 40, 0.06);
  border-radius: 8px;
  font-size: 12px;
  transition:
    color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.attachment-chip svg {
  flex: 0 0 auto;
  width: 11px;
  height: 11px;
  color: var(--ink-muted);
}

.attachment-name {
  min-width: 0;
  overflow: hidden;
  color: inherit;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.attachment-chip:hover {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.12);
}

.notice-actions {
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  gap: 6px;
  align-items: flex-end;
}

.notice-ask {
  padding: 6px 9px;
  color: var(--moss);
  white-space: nowrap;
  background: var(--success-faint);
  border: 1px solid rgba(47, 125, 91, 0.1);
  border-radius: 8px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.notice-ask:hover {
  color: #fff;
  background: var(--moss);
}

.notice-link {
  display: inline-flex;
  flex: 0 0 auto;
  gap: 4px;
  align-items: center;
  align-self: flex-end;
  padding: 6px 9px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.07);
  border-radius: 8px;
  font-size: 13px;
  font-weight: 500;
  transition:
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.notice-link svg {
  width: 9px;
  height: 9px;
}

.notice-link:hover {
  background: var(--indigo-soft);
  border-color: rgba(30, 58, 95, 0.12);
}

@media (max-width: 700px) {
  .filter-bar {
    gap: 6px;
  }

  .filter-count {
    display: none;
  }

  .notice-list {
    gap: 8px;
    padding: 8px;
  }

  .notice-item {
    flex-direction: column;
    gap: 8px;
    padding: 14px 13px 13px 16px;
  }

  .notice-date {
    margin-left: 0;
  }

  .notice-actions {
    align-items: flex-start;
    flex-direction: row;
    flex-wrap: wrap;
  }

  .notice-link {
    align-self: flex-start;
  }
}
</style>
