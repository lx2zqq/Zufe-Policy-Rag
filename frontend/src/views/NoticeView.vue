<script setup lang="ts">
import {
  computed,
  onBeforeUnmount,
  onMounted,
  reactive,
  ref,
  watch,
} from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { listNotices } from '@/api/notices'
import type {
  NoticeListItem,
  NoticeSourcePortal,
  NoticeType,
} from '@/api/notices'
import {
  NOTICE_SOURCE_PORTAL_LABELS,
  NOTICE_TYPE_LABELS,
  errorMessage,
  formatDate,
  formatDateTime,
  safeExternalUrl,
  truncate,
} from '@/utils/display'

interface TypeOption {
  value: NoticeType | ''
  label: string
}

const typeOptions: TypeOption[] = [
  { value: '', label: '全部' },
  { value: 'notice', label: '通知' },
  { value: 'guide', label: '指南' },
  { value: 'calendar', label: '校历' },
]

const sourceOptions: Array<{ value: NoticeSourcePortal | ''; label: string }> = [
  { value: '', label: '全部来源' },
  { value: 'xsgl', label: NOTICE_SOURCE_PORTAL_LABELS.xsgl },
  { value: 'jwc', label: NOTICE_SOURCE_PORTAL_LABELS.jwc },
]

const filters = reactive<{
  type: NoticeType | ''
  source: NoticeSourcePortal | ''
  onlyActive: boolean
  keyword: string
}>({
  type: '',
  source: '',
  onlyActive: true,
  keyword: '',
})

const route = useRoute()
const router = useRouter()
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
let searchTimer: number | undefined
let loadRequestSeq = 0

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

const pageNumbers = computed(() => {
  const total = result.value.pages
  if (!total) {
    return []
  }
  const current = result.value.page
  const start = Math.max(1, Math.min(current - 2, total - 4))
  const end = Math.min(total, start + 4)
  const pages: number[] = []
  for (let page = start; page <= end; page += 1) {
    pages.push(page)
  }
  return pages
})

onMounted(() => {
  const keyword = routeKeyword()
  if (keyword) {
    filters.keyword = keyword
    // 从办事清单跳到已过期来源通知时，若仍只筛“未过期”会显示空页。
    filters.onlyActive = false
  }
  void loadNotices()
  void loadCalendar()
})

onBeforeUnmount(() => {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
  }
})

watch(
  () => route.query.keyword,
  () => {
    const keyword = routeKeyword()
    if (!keyword || keyword === filters.keyword) {
      return
    }
    filters.keyword = keyword
    filters.onlyActive = false
    applyFilters()
  },
)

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

function clearKeywordQuery(): void {
  if (!('keyword' in route.query)) {
    return
  }
  const nextQuery = { ...route.query }
  delete nextQuery.keyword
  void router.replace({ path: route.path, query: nextQuery })
}

function clearSearch(): void {
  filters.keyword = ''
  clearKeywordQuery()
  applyFilters()
}

function askAboutNotice(notice: NoticeListItem): void {
  void router.push({
    path: '/chat',
    query: {
      q: `请说明《${notice.title}》的主要安排、适用对象和办理要求。`,
    },
  })
}

async function loadNotices(): Promise<void> {
  const requestId = ++loadRequestSeq
  loading.value = true
  loadError.value = ''
  try {
    const response = await listNotices({
      page: result.value.page,
      page_size: result.value.page_size,
      notice_type: filters.type || undefined,
      source_portal: filters.source || undefined,
      only_active: filters.onlyActive,
      keyword: filters.keyword.trim() || undefined,
    })
    if (requestId !== loadRequestSeq) {
      return
    }
    result.value = response
    expandedIds.value = []
  } catch (error) {
    if (requestId !== loadRequestSeq) {
      return
    }
    loadError.value = errorMessage(error, '通知加载失败')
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
      page: 1,
      page_size: 5,
    })
    calendarNotices.value = response.items
  } catch {
    calendarNotices.value = []
  } finally {
    calendarLoading.value = false
  }
}

function setType(type: NoticeType | ''): void {
  filters.type = type
  result.value.page = 1
  void loadNotices()
}

function applyFilters(): void {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
    searchTimer = undefined
  }
  result.value.page = 1
  void loadNotices()
}

function resetFilters(): void {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
    searchTimer = undefined
  }
  filters.type = ''
  filters.source = ''
  filters.onlyActive = true
  filters.keyword = ''
  clearKeywordQuery()
  result.value.page = 1
  void loadNotices()
}

function goToPage(page: number): void {
  if (page < 1 || page > result.value.pages || page === result.value.page) {
    return
  }
  result.value.page = page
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

function attachmentName(url: string): string {
  try {
    const path = decodeURIComponent(new URL(url).pathname)
    return path.split('/').filter(Boolean).pop() || url
  } catch {
    return url
  }
}

function safeAttachmentLinks(notice: NoticeListItem): string[] {
  return notice.attachment_links
    .map((link) => safeExternalUrl(link))
    .filter((link): link is string => link !== null)
}

function typeClass(type: NoticeType): string {
  return `is-${type}`
}
</script>

<template>
  <section class="page-shell notice-page">
    <div class="filter-bar">
      <div class="type-pills" role="group" aria-label="通知类型">
        <button
          v-for="option in typeOptions"
          :key="option.value"
          type="button"
          :class="{ active: filters.type === option.value }"
          @click="setType(option.value)"
        >
          {{ option.label }}
        </button>
      </div>

      <div class="search-box">
        <svg viewBox="0 0 18 18" aria-hidden="true">
          <circle cx="8" cy="8" r="4.6" fill="none" stroke="currentColor" stroke-width="1.4" />
          <path d="m11.6 11.6 3 3" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.4" />
        </svg>
        <input
          v-model="filters.keyword"
          type="search"
          placeholder="搜索通知"
          @input="scheduleSearch"
          @keydown.enter="applyFilters"
        />
        <button
          v-if="filters.keyword"
          type="button"
          class="search-clear"
          aria-label="清除搜索"
          @click="clearSearch"
        >
          ×
        </button>
        <button type="button" class="search-submit" @click="applyFilters">搜索</button>
      </div>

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

      <label class="active-toggle">
        <input v-model="filters.onlyActive" type="checkbox" @change="applyFilters" />
        <span aria-hidden="true"></span>
        未过期
      </label>

      <button type="button" class="reset-button" @click="resetFilters">重置</button>
      <span class="filter-count">{{ result.total }} 条</span>
    </div>

    <div class="notice-layout">
      <section class="notice-panel surface">
        <div class="list-head">
          <span>通知</span>
          <span>{{ result.page }} / {{ result.pages || 1 }}</span>
        </div>

        <div v-if="loading" class="list-loading">
          <div v-for="index in 4" :key="index" class="loading-card">
            <span class="skeleton-line short"></span>
            <span class="skeleton-line"></span>
            <span class="skeleton-line medium"></span>
          </div>
        </div>

        <p v-else-if="loadError" class="list-error">{{ loadError }}</p>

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
                {{ NOTICE_SOURCE_PORTAL_LABELS[notice.source_portal] ?? notice.source_portal }} · 抓取
                {{ formatDateTime(notice.fetched_at) }}
              </p>
              <p class="notice-content" :class="{ expanded: isExpanded(notice.id) }">
                {{ contentText(notice) }}
              </p>

              <button
                v-if="isLongContent(notice)"
                type="button"
                class="expand-button"
                @click="toggleExpanded(notice.id)"
              >
                {{ isExpanded(notice.id) ? '收起' : '展开' }}
              </button>

              <div v-if="safeAttachmentLinks(notice).length" class="attachment-list">
                <a
                  v-for="link in safeAttachmentLinks(notice)"
                  :key="link"
                  class="attachment-chip"
                  :href="link"
                  :title="attachmentName(link)"
                  :aria-label="`附件：${attachmentName(link)}`"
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
                  <span class="attachment-name">{{ attachmentName(link) }}</span>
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

        <footer v-if="result.pages > 1" class="pager">
          <button type="button" :disabled="result.page <= 1" @click="goToPage(result.page - 1)">
            ‹
          </button>
          <button
            v-for="page in pageNumbers"
            :key="page"
            type="button"
            :class="{ active: page === result.page }"
            @click="goToPage(page)"
          >
            {{ page }}
          </button>
          <button
            type="button"
            :disabled="result.page >= result.pages"
            @click="goToPage(result.page + 1)"
          >
            ›
          </button>
        </footer>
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
            <p class="calendar-sub">
              {{ formatDate(notice.publish_date) }} · 抓取 {{ formatDateTime(notice.fetched_at) }}
            </p>
            <p v-if="notice.content" class="calendar-excerpt">
              {{ truncate(notice.content, 120) }}
            </p>
            <button
              type="button"
              class="calendar-ask"
              @click="askAboutNotice(notice)"
            >
              针对此校历提问
            </button>
            <div v-if="safeAttachmentLinks(notice).length" class="calendar-attachments">
              <a
                v-for="link in safeAttachmentLinks(notice)"
                :key="link"
                class="attachment-chip is-mini"
                :href="link"
                :title="attachmentName(link)"
                :aria-label="`附件：${attachmentName(link)}`"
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
                <span class="attachment-name">{{ attachmentName(link) }}</span>
              </a>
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

.type-pills {
  display: flex;
  gap: 2px;
  padding: 3px;
  background: rgba(16, 24, 40, 0.045);
  border-radius: 999px;
  box-shadow:
    inset 0 1px 2px rgba(16, 24, 40, 0.06),
    inset 0 0 0 1px rgba(16, 24, 40, 0.03);
}

.type-pills button {
  padding: 5px 12px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur) var(--ease),
    background-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease);
}

.type-pills button:hover {
  color: var(--ink-soft);
}

.type-pills button.active {
  color: var(--ink);
  background: var(--surface);
  box-shadow:
    inset 0 1px 0 #fff,
    0 1px 2px rgba(15, 23, 42, 0.06),
    0 4px 9px -5px rgba(30, 58, 95, 0.24);
  font-weight: 500;
}

.search-box {
  display: flex;
  gap: 7px;
  align-items: center;
  width: 290px;
  height: 36px;
  padding: 0 6px 0 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 11px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
  transition:
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.search-box:focus-within {
  border-color: rgba(30, 58, 95, 0.3);
  box-shadow:
    0 0 0 3px rgba(30, 58, 95, 0.07),
    0 1px 2px rgba(15, 23, 42, 0.03);
}

.search-box svg {
  flex: 0 0 auto;
  width: 14px;
  height: 14px;
  color: var(--ink-muted);
}

.search-box input {
  width: 100%;
  padding: 0;
  color: var(--ink);
  background: transparent;
  border: 0;
  outline: none;
  font-size: 13px;
}

.search-box input::placeholder {
  color: var(--ink-muted);
}

.search-clear {
  display: grid;
  flex: 0 0 auto;
  width: 20px;
  height: 20px;
  padding: 0;
  color: var(--ink-muted);
  background: transparent;
  border: 0;
  border-radius: 50%;
  font-size: 15px;
  line-height: 1;
  cursor: pointer;
  place-items: center;
}

.search-clear:hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.search-submit {
  flex: 0 0 auto;
  height: 26px;
  padding: 0 10px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.08);
  border-radius: 8px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.search-submit:hover {
  color: #fff;
  background: var(--indigo);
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

.attachment-index {
  flex: 0 0 auto;
  color: var(--ink-faint);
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

.pager {
  display: flex;
  flex-wrap: wrap;
  gap: 3px;
  align-items: center;
  justify-content: center;
  padding: 10px;
  border-top: 1px solid var(--line);
}

.pager button {
  min-width: 28px;
  height: 28px;
  padding: 0 7px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 7px;
  font-family: var(--font-mono);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.pager button:hover:not(:disabled) {
  color: var(--ink);
  background: var(--surface-muted);
}

.pager button.active {
  color: #fff;
  background: linear-gradient(160deg, #31577f, var(--indigo-deep));
  box-shadow: 0 4px 10px -6px rgba(30, 58, 95, 0.45);
}

.pager button:disabled {
  cursor: not-allowed;
  opacity: 0.35;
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

  .type-pills {
    max-width: 100%;
    overflow-x: auto;
    scrollbar-width: none;
  }

  .type-pills::-webkit-scrollbar {
    display: none;
  }

  .type-pills button {
    flex: 0 0 auto;
  }

  .search-box {
    flex: 1 1 100%;
    width: 100%;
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
