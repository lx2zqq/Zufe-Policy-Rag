<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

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

const calendarNotices = ref<NoticeListItem[]>([])
const calendarLoading = ref(false)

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
  void loadNotices()
  void loadCalendar()
})

async function loadNotices(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    result.value = await listNotices({
      page: result.value.page,
      page_size: result.value.page_size,
      notice_type: filters.type || undefined,
      source_portal: filters.source || undefined,
      only_active: filters.onlyActive,
      keyword: filters.keyword.trim() || undefined,
    })
    expandedIds.value = []
  } catch (error) {
    loadError.value = errorMessage(error, '通知加载失败')
  } finally {
    loading.value = false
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
  result.value.page = 1
  void loadNotices()
}

function resetFilters(): void {
  filters.type = ''
  filters.source = ''
  filters.onlyActive = true
  filters.keyword = ''
  result.value.page = 1
  void loadNotices()
}

function handleSourceChange(event: Event): void {
  filters.source = (event.target as HTMLSelectElement).value as NoticeSourcePortal | ''
  applyFilters()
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

      <label class="search-box">
        <svg viewBox="0 0 18 18" aria-hidden="true">
          <circle cx="8" cy="8" r="4.6" fill="none" stroke="currentColor" stroke-width="1.4" />
          <path d="m11.6 11.6 3 3" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.4" />
        </svg>
        <input
          v-model="filters.keyword"
          type="search"
          placeholder="搜索通知"
          @keydown.enter="applyFilters"
        />
      </label>

      <label class="toolbar-select">
        <select :value="filters.source" aria-label="来源" @change="handleSourceChange">
          <option v-for="option in sourceOptions" :key="option.value" :value="option.value">
            {{ option.label }}
          </option>
        </select>
        <svg viewBox="0 0 12 12" aria-hidden="true">
          <path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.2" />
        </svg>
      </label>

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
                  {{ NOTICE_TYPE_LABELS[notice.notice_type] }}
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
                {{ NOTICE_SOURCE_PORTAL_LABELS[notice.source_portal] }} · 抓取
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

              <div v-if="notice.attachment_links.length" class="attachment-list">
                <a
                  v-for="(link, index) in notice.attachment_links"
                  :key="link"
                  :href="link"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  附件 {{ index + 1 }} · {{ attachmentName(link) }}
                </a>
              </div>
            </div>

            <a
              class="notice-link"
              :href="notice.source_url"
              target="_blank"
              rel="noopener noreferrer"
            >
              原文 ↗
            </a>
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
          <strong>2026–2027</strong>
        </div>

        <div class="calendar-body">
          <div v-if="calendarLoading" class="calendar-loading">
            <span class="skeleton-line"></span>
            <span class="skeleton-line medium"></span>
          </div>

          <p v-else-if="!calendarNotices.length" class="calendar-empty">暂无校历</p>

          <article v-for="notice in calendarNotices" :key="notice.id" class="calendar-item">
            <a
              :href="notice.source_url"
              target="_blank"
              rel="noopener noreferrer"
              class="calendar-title"
            >
              {{ notice.title }}
            </a>
            <p class="calendar-sub">
              {{ formatDate(notice.publish_date) }} · 抓取 {{ formatDateTime(notice.fetched_at) }}
            </p>
            <p v-if="notice.content" class="calendar-excerpt">
              {{ truncate(notice.content, 120) }}
            </p>
            <div v-if="notice.attachment_links.length" class="calendar-attachments">
              <a
                v-for="(link, index) in notice.attachment_links"
                :key="link"
                :href="link"
                target="_blank"
                rel="noopener noreferrer"
              >
                附件 {{ index + 1 }} ↗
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
  margin-bottom: 12px;
}

.type-pills {
  display: flex;
  gap: 2px;
  padding: 3px;
  background: rgba(15, 23, 42, 0.045);
  border-radius: 999px;
}

.type-pills button {
  padding: 5px 11px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 12px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    background-color 0.18s ease,
    box-shadow 0.18s ease;
}

.type-pills button:hover {
  color: var(--ink-soft);
}

.type-pills button.active {
  color: var(--ink);
  background: var(--surface);
  box-shadow: 0 1px 4px rgba(15, 23, 42, 0.1);
  font-weight: 500;
}

.search-box {
  display: flex;
  gap: 7px;
  align-items: center;
  width: 200px;
  height: 34px;
  padding: 0 11px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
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

.toolbar-select {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.toolbar-select select {
  height: 34px;
  padding: 0 28px 0 11px;
  color: var(--ink-soft);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
  outline: none;
  font-size: 12px;
  cursor: pointer;
  appearance: none;
}

.toolbar-select svg {
  position: absolute;
  right: 10px;
  width: 10px;
  height: 10px;
  color: var(--ink-muted);
  pointer-events: none;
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
  background: rgba(15, 23, 42, 0.12);
  border-radius: 999px;
  transition: background-color 0.18s ease;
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
  transition: transform 0.18s ease;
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
  font-size: 12px;
  cursor: pointer;
}

.reset-button:hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.filter-count {
  margin-left: auto;
  color: var(--ink-muted);
  font-size: 11px;
}

.notice-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(280px, 0.42fr);
  gap: 12px;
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
  padding: 12px 16px;
  color: var(--ink-faint);
  border-bottom: 1px solid var(--line);
  font-size: 11px;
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
  background: var(--surface-muted);
  border-radius: 10px;
}

.loading-card .short {
  width: 22%;
}

.loading-card .medium {
  width: 68%;
}

.list-error {
  padding: 24px 16px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 12px;
}

.notice-list {
  display: flex;
  flex-direction: column;
}

.notice-item {
  display: flex;
  gap: 12px;
  justify-content: space-between;
  padding: 16px;
  border-bottom: 1px solid var(--line);
}

.notice-item:last-child {
  border-bottom: 0;
}

.notice-item.is-expired {
  background: rgba(15, 23, 42, 0.015);
}

.notice-main {
  min-width: 0;
}

.notice-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.type-badge {
  padding: 1px 6px;
  color: var(--ink-faint);
  background: var(--surface-muted);
  border-radius: 4px;
  font-size: 10px;
}

.type-badge.is-notice {
  color: var(--indigo);
  background: var(--indigo-soft);
}

.type-badge.is-guide {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.type-badge.is-calendar {
  color: var(--ink-faint);
  background: var(--surface-muted);
}

.notice-meta .status-tag {
  font-size: 10px;
}

.notice-date {
  color: var(--ink-muted);
  font-size: 10px;
}

.notice-item h3 {
  margin: 6px 0 0;
  color: var(--ink);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.5;
}

.notice-sub {
  margin: 3px 0 0;
  color: var(--ink-muted);
  font-size: 10px;
}

.notice-content {
  display: -webkit-box;
  margin: 8px 0 0;
  overflow: hidden;
  color: var(--ink-soft);
  font-size: 12px;
  line-height: 1.75;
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
  margin-top: 5px;
  color: var(--indigo);
  background: transparent;
  border: 0;
  font-size: 11px;
  cursor: pointer;
}

.attachment-list {
  display: flex;
  flex-wrap: wrap;
  gap: 5px 10px;
  margin-top: 8px;
}

.attachment-list a {
  color: var(--indigo);
  font-size: 11px;
}

.attachment-list a:hover {
  text-decoration: underline;
}

.notice-link {
  flex: 0 0 auto;
  color: var(--indigo);
  font-size: 11px;
}

.notice-link:hover {
  text-decoration: underline;
}

.pager {
  display: flex;
  flex-wrap: wrap;
  gap: 2px;
  align-items: center;
  justify-content: center;
  padding: 9px;
  border-top: 1px solid var(--line);
}

.pager button {
  min-width: 24px;
  height: 24px;
  padding: 0 6px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 6px;
  font-size: 11px;
  cursor: pointer;
}

.pager button:hover:not(:disabled) {
  color: var(--ink);
  background: var(--surface-muted);
}

.pager button.active {
  color: #fff;
  background: var(--indigo);
}

.pager button:disabled {
  cursor: not-allowed;
  opacity: 0.35;
}

.calendar-panel {
  display: flex;
  flex-direction: column;
}

.calendar-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  padding: 16px;
  border-bottom: 1px solid var(--line);
}

.calendar-head span {
  color: var(--ink-faint);
  font-size: 11px;
}

.calendar-head strong {
  color: var(--indigo);
  font-size: 24px;
  font-weight: 500;
  letter-spacing: -0.03em;
  line-height: 1;
}

.calendar-body {
  padding: 0 16px 12px;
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
  padding: 12px 0;
  border-bottom: 1px solid var(--line);
}

.calendar-item:last-child {
  border-bottom: 0;
}

.calendar-title {
  color: var(--ink-soft);
  font-size: 12px;
  font-weight: 500;
  line-height: 1.6;
}

.calendar-title:hover {
  color: var(--indigo);
}

.calendar-sub {
  margin: 3px 0 0;
  color: var(--ink-muted);
  font-size: 10px;
}

.calendar-excerpt {
  margin: 5px 0 0;
  color: var(--ink-faint);
  font-size: 11px;
  line-height: 1.65;
}

.calendar-attachments {
  display: flex;
  flex-wrap: wrap;
  gap: 5px 9px;
  margin-top: 6px;
}

.calendar-attachments a {
  color: var(--indigo);
  font-size: 10px;
}

.calendar-attachments a:hover {
  text-decoration: underline;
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
  }

  .type-pills button {
    flex: 0 0 auto;
  }

  .search-box {
    flex: 1 1 140px;
    width: auto;
  }

  .filter-count {
    display: none;
  }

  .notice-item {
    flex-direction: column;
    gap: 8px;
    padding: 14px;
  }

  .notice-link {
    align-self: flex-start;
  }
}
</style>
