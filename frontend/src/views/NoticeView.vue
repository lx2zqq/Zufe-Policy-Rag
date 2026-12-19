<script setup lang="ts">
import {
  computed,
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
  NoticeType,
} from '@/api/notices'
import { useFreshnessStore } from '@/stores/freshness'
import {
  NOTICE_SOURCE_PORTAL_LABELS,
  NOTICE_TYPE_LABELS,
  errorMessage,
  formatDate,
  safeExternalUrl,
  truncate,
} from '@/utils/display'

defineOptions({ name: 'NoticeView' })

interface ResolvedAttachment {
  name: string
  url: string
}

const DYNAMIC_ATTACHMENT_RE = /download\.jsp|downloadattachurl|wbfileid/i
const IMAGE_EXTENSION_RE = /\.(?:jpe?g|png|gif|webp|bmp)$/i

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
const calendarExpandedIds = ref<number[]>([])
let searchTimer: number | undefined
let loadRequestSeq = 0
let viewActive = true

const calendarNotices = ref<NoticeListItem[]>([])
const calendarLoading = ref(false)
const calendarYear = computed(() => {
  for (const notice of calendarNotices.value) {
    const match = notice.title.match(/(20\d{2})\s*[-–—~至]\s*(20\d{2})/)
    if (match) {
      return `${match[1]}–${match[2]}`
    }
  }
  return ''
})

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
  void loadCalendar()
})

onBeforeUnmount(() => {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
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
    // route query 触发的加载已拿到最新数据，此时只需刷新校历。
    if (!routeApplied) {
      void loadNotices({ silent: true, preserveExpanded: true })
    }
    void loadCalendar()
  }
  viewActive = true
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

async function loadCalendar(): Promise<void> {
  calendarLoading.value = true
  try {
    const response = await listNotices({
      notice_type: 'calendar',
      only_active: false,
      semester_only: false,
      page: 1,
      page_size: 5,
    })
    calendarNotices.value = response.items
    // 刷新后仅保留仍存在的校历的展开状态。
    const validIds = new Set(response.items.map((item) => item.id))
    calendarExpandedIds.value = calendarExpandedIds.value.filter((id) => validIds.has(id))
  } catch {
    calendarNotices.value = []
  } finally {
    calendarLoading.value = false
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
}

function isLongContent(notice: NoticeListItem): boolean {
  return Boolean(notice.content && notice.content.length > 240)
}

function contentText(notice: NoticeListItem): string {
  const content = notice.content?.trim() ?? ''
  if (!content) {
    return '正文暂未采集'
  }
  return isExpanded(notice.id) ? content : truncate(content, 240)
}

function isCalendarLong(notice: NoticeListItem): boolean {
  return Boolean(notice.content && notice.content.trim().length > 120)
}

function isCalendarExpanded(id: number): boolean {
  return calendarExpandedIds.value.includes(id)
}

function toggleCalendarExpanded(id: number): void {
  if (isCalendarExpanded(id)) {
    calendarExpandedIds.value = calendarExpandedIds.value.filter((item) => item !== id)
  } else {
    calendarExpandedIds.value = [...calendarExpandedIds.value, id]
  }
}

function calendarContentText(notice: NoticeListItem): string {
  const content = notice.content?.trim() ?? ''
  if (!content) {
    return ''
  }
  return isCalendarExpanded(notice.id) ? content : truncate(content, 120)
}

function rawAttachment(link: NoticeAttachmentLink): ResolvedAttachment {
  if (typeof link === 'string') {
    return { name: '', url: link }
  }
  return { name: link.name?.trim() ?? '', url: link.url }
}

function isImageAttachment(url: string): boolean {
  try {
    const parsed = new URL(url)
    return IMAGE_EXTENSION_RE.test(decodeURIComponent(parsed.pathname))
  } catch {
    return IMAGE_EXTENSION_RE.test(url.split('?')[0] ?? url)
  }
}

function attachmentName(
  notice: NoticeListItem,
  link: ResolvedAttachment,
  index: number,
): string {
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
    if (isImageAttachment(link.url) && notice.notice_type === 'calendar') {
      return '校历原图'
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

function typeClass(type: NoticeType): string {
  return `is-${type}`
}
</script>

<template>
  <section class="page-shell notice-page">
    <div class="filter-bar">
      <SearchInput
        v-model="filters.keyword"
        width="290px"
        placeholder="搜索通知与指南"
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

    <div class="notice-layout">
      <section class="notice-panel surface">
        <div class="list-head">
          <span>通知与指南</span>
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
                <span class="type-badge" :class="typeClass(notice.notice_type)">
                  <svg v-if="notice.notice_type === 'notice'" viewBox="0 0 20 20" aria-hidden="true">
                    <path
                      d="M5 3.8h7.2l2.8 2.8v9.6H5V3.8Z"
                      fill="none"
                      stroke="currentColor"
                      stroke-linejoin="round"
                      stroke-width="1.3"
                    />
                    <path
                      d="M12 4v2.8h2.8M7.5 10h4.6M7.5 12.5h4.6"
                      fill="none"
                      stroke="currentColor"
                      stroke-linecap="round"
                      stroke-width="1.2"
                    />
                  </svg>
                  <svg v-else-if="notice.notice_type === 'guide'" viewBox="0 0 20 20" aria-hidden="true">
                    <circle cx="5" cy="5" r="1.6" fill="none" stroke="currentColor" stroke-width="1.2" />
                    <circle cx="15" cy="15" r="1.6" fill="none" stroke="currentColor" stroke-width="1.2" />
                    <path
                      d="M5 6.8v2.5a3 3 0 0 0 3 3h4a3 3 0 0 1 3 3"
                      fill="none"
                      stroke="currentColor"
                      stroke-linecap="round"
                      stroke-width="1.2"
                    />
                  </svg>
                  <svg v-else viewBox="0 0 20 20" aria-hidden="true">
                    <rect
                      x="3.8"
                      y="5"
                      width="12.4"
                      height="10.5"
                      rx="2"
                      fill="none"
                      stroke="currentColor"
                      stroke-width="1.3"
                    />
                    <path
                      d="M3.8 8.3h12.4M6.9 3.5v3M13.1 3.5v3"
                      fill="none"
                      stroke="currentColor"
                      stroke-linecap="round"
                      stroke-width="1.2"
                    />
                  </svg>
                  {{ NOTICE_TYPE_LABELS[notice.notice_type] ?? notice.notice_type }}
                </span>
                <span
                  v-if="notice.is_expired"
                  class="status-tag is-expired"
                >
                  已过期
                </span>
                <span class="notice-date">{{ formatDate(notice.publish_date) }}</span>
              </div>

              <h3>{{ notice.title }}</h3>
              <p class="notice-sub">
                {{ NOTICE_SOURCE_PORTAL_LABELS[notice.source_portal] ?? notice.source_portal }}
              </p>
              <p v-if="!isExpanded(notice.id)" class="notice-content">
                {{ contentText(notice) }}
              </p>
              <ClauseContent
                v-else
                class="notice-content-rich"
                :content="notice.content ?? ''"
              />

              <button
                v-if="isLongContent(notice)"
                type="button"
                class="expand-button"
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
                  :title="attachmentName(notice, link, index)"
                  :aria-label="`附件：${attachmentName(notice, link, index)}`"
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
                  <span class="attachment-name">{{ attachmentName(notice, link, index) }}</span>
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

      <aside class="calendar-panel surface">
        <div class="calendar-head">
          <span>校历</span>
          <strong v-if="calendarYear">{{ calendarYear }}</strong>
        </div>

        <div class="calendar-body">
          <div v-if="calendarLoading" class="calendar-loading">
            <span class="skeleton-line"></span>
            <span class="skeleton-line medium"></span>
          </div>

          <p v-else-if="!calendarNotices.length" class="calendar-empty">暂无校历</p>

          <article v-for="notice in calendarNotices" :key="notice.id" class="calendar-item">
            <a
              v-if="safeExternalUrl(notice.source_url)"
              :href="safeExternalUrl(notice.source_url) ?? undefined"
              target="_blank"
              rel="noopener noreferrer"
              class="calendar-title"
            >
              {{ notice.title }}
            </a>
            <span v-else class="calendar-title">{{ notice.title }}</span>
            <p class="calendar-sub">{{ formatDate(notice.publish_date) }}</p>
            <template v-if="notice.content">
              <p v-if="!isCalendarExpanded(notice.id)" class="calendar-excerpt">
                {{ calendarContentText(notice) }}
              </p>
              <ClauseContent
                v-else
                class="calendar-content-rich"
                :content="notice.content"
              />
            </template>
            <button
              v-if="isCalendarLong(notice)"
              type="button"
              class="expand-button calendar-expand"
              :aria-expanded="isCalendarExpanded(notice.id)"
              @click="toggleCalendarExpanded(notice.id)"
            >
              {{ isCalendarExpanded(notice.id) ? '收起' : '展开' }}
            </button>
            <button
              type="button"
              class="calendar-ask"
              @click="askAboutNotice(notice)"
            >
              针对此校历提问
            </button>
            <div v-if="safeAttachments(notice).length" class="calendar-attachments">
              <template v-for="(link, index) in safeAttachments(notice)" :key="link.url">
                <a
                  v-if="isImageAttachment(link.url)"
                  class="calendar-thumb"
                  :href="link.url"
                  :title="attachmentName(notice, link, index)"
                  :aria-label="`查看大图：${attachmentName(notice, link, index)}`"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  <img
                    :src="link.url"
                    :alt="attachmentName(notice, link, index)"
                    loading="lazy"
                  />
                </a>
                <a
                  v-else
                  class="attachment-chip is-mini"
                  :href="link.url"
                  :title="attachmentName(notice, link, index)"
                  :aria-label="`附件：${attachmentName(notice, link, index)}`"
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
                  <span class="attachment-name">{{ attachmentName(notice, link, index) }}</span>
                </a>
              </template>
            </div>
          </article>
        </div>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.notice-page {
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

.notice-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(300px, 0.42fr);
  gap: 14px;
  align-items: start;
}

.notice-panel,
.calendar-panel {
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

.type-badge {
  display: inline-flex;
  gap: 5px;
  align-items: center;
  padding: 3px 8px;
  color: var(--ink-faint);
  background: var(--surface-muted);
  border: 1px solid rgba(16, 24, 40, 0.04);
  border-radius: 6px;
  font-size: 12px;
  font-weight: 500;
}

.type-badge svg {
  width: 11px;
  height: 11px;
}

.type-badge.is-notice {
  color: var(--indigo);
  background: var(--indigo-soft);
  border-color: rgba(30, 58, 95, 0.08);
}

.type-badge.is-guide {
  color: var(--moss);
  background: var(--success-faint);
  border-color: rgba(47, 125, 91, 0.1);
}

.type-badge.is-calendar {
  color: var(--amber);
  background: var(--amber-faint);
  border-color: rgba(180, 83, 9, 0.1);
}

.notice-meta .status-tag {
  font-size: 12px;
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

.notice-sub {
  margin: 4px 0 0;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.notice-content {
  display: -webkit-box;
  margin: 10px 0 0;
  overflow: hidden;
  color: var(--ink-soft);
  font-size: 15px;
  line-height: 1.8;
  white-space: pre-wrap;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 4;
}

.notice-content.expanded {
  display: block;
  overflow: visible;
  -webkit-line-clamp: unset;
}

.notice-content-rich {
  margin-top: 10px;
}

.calendar-content-rich {
  margin-top: 5px;
}

.calendar-content-rich :deep(.clause-paragraph) {
  font-size: 13px;
  line-height: 1.7;
}

.calendar-content-rich :deep(.clause-table) {
  font-size: 12px;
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

.calendar-panel {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: linear-gradient(180deg, #fff, #fdfaf4);
  border-color: rgba(180, 83, 9, 0.14);
}

.calendar-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  padding: 20px 18px 16px;
  background: linear-gradient(180deg, #fff, #fbf8f1);
  border-bottom: 1px solid var(--line);
}

.calendar-head span {
  color: var(--ink-faint);
  font-family: var(--font-serif);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.08em;
}

.calendar-head strong {
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 25px;
  font-weight: 500;
  letter-spacing: -0.01em;
  line-height: 1;
  font-variant-numeric: tabular-nums;
}

.calendar-body {
  padding: 4px 18px 14px;
}

.calendar-loading {
  display: flex;
  flex-direction: column;
  gap: 9px;
  padding: 16px 0;
}

.calendar-loading .medium {
  width: 68%;
}

.calendar-empty {
  padding: 18px 0;
  margin: 0;
  color: var(--ink-muted);
  font-size: 12px;
}

.calendar-item {
  position: relative;
  padding: 14px 0 14px 16px;
  border-bottom: 1px solid var(--line);
}

.calendar-item::before {
  position: absolute;
  top: 20px;
  left: 0;
  width: 6px;
  height: 6px;
  content: '';
  background: var(--amber);
  border-radius: 50%;
  box-shadow: 0 0 0 3px rgba(180, 83, 9, 0.07);
}

.calendar-item::after {
  position: absolute;
  top: 29px;
  bottom: 4px;
  left: 2.5px;
  width: 1px;
  content: '';
  background: linear-gradient(180deg, rgba(180, 83, 9, 0.16), transparent);
}

.calendar-item:last-child {
  border-bottom: 0;
}

.calendar-item:last-child::after {
  display: none;
}

.calendar-title {
  color: var(--ink-soft);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.65;
  transition: color var(--dur-fast) var(--ease);
}

.calendar-title:hover {
  color: var(--indigo);
}

.calendar-sub {
  margin: 4px 0 0;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.calendar-excerpt {
  margin: 6px 0 0;
  color: var(--ink-faint);
  font-size: 13px;
  line-height: 1.75;
}

.calendar-ask {
  padding: 4px 8px;
  margin-top: 8px;
  color: var(--amber);
  background: var(--amber-faint);
  border: 1px solid rgba(180, 83, 9, 0.1);
  border-radius: 7px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.calendar-ask:hover {
  color: #fff;
  background: var(--amber);
}

.calendar-attachments {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.calendar-thumb {
  display: block;
  width: 100%;
  overflow: hidden;
  background: #f4f2ec;
  border: 1px solid rgba(180, 83, 9, 0.14);
  border-radius: 10px;
  transition:
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur) var(--ease);
}

.calendar-thumb:hover {
  border-color: rgba(180, 83, 9, 0.34);
  box-shadow: 0 8px 22px -16px rgba(180, 83, 9, 0.55);
}

.calendar-thumb img {
  display: block;
  width: 100%;
  max-height: 260px;
  object-fit: cover;
  object-position: top center;
}

.attachment-chip.is-mini {
  padding: 3px 7px;
  font-size: 12px;
}

@media (max-width: 960px) {
  .notice-layout {
    grid-template-columns: 1fr;
  }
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
