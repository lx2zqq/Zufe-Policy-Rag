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
  { value: 'notice', label: '通知公告' },
  { value: 'guide', label: '办事指南' },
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
    loadError.value = errorMessage(error, '通知列表加载失败')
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
    return '正文摘要暂未采集。'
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
  <section class="page notice-page">
    <header class="page-head">
      <div>
        <span class="folio">04 / 时效通知</span>
        <h1>新近动态，标明来处。</h1>
        <p class="page-subtitle">
          通知、办事指南与校历快照单独成库，保留发布时间和抓取时间。
        </p>
      </div>
      <span class="phase-chip">Phase 5 · 快照筛选</span>
    </header>

    <section class="notice-toolbar surface">
      <div class="type-tabs" role="group" aria-label="通知类型">
        <button
          v-for="option in typeOptions"
          :key="option.value"
          type="button"
          class="type-tab"
          :class="{ active: filters.type === option.value }"
          @click="setType(option.value)"
        >
          {{ option.label }}
        </button>
      </div>

      <div class="notice-filters">
        <el-select
          v-model="filters.source"
          class="source-select"
          placeholder="全部来源"
          @change="applyFilters"
        >
          <el-option
            v-for="option in sourceOptions"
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
        />

        <label class="active-switch">
          <input
            v-model="filters.onlyActive"
            type="checkbox"
            @change="applyFilters"
          />
          <span aria-hidden="true"></span>
          仅看未过期
        </label>

        <el-button type="primary" @click="applyFilters">检索</el-button>
        <el-button @click="resetFilters">重置</el-button>
      </div>
    </section>

    <div class="notice-layout">
      <section class="notice-stream surface">
        <div class="panel-heading">
          <div class="stream-title">
            <h2>通知与指南</h2>
            <span class="panel-kicker">共 {{ result.total }} 条</span>
          </div>
          <span class="panel-kicker">按发布时间排序</span>
        </div>

        <div class="stream-body">
          <div v-if="loading" class="stream-loading">
            <div v-for="index in 4" :key="index" class="loading-card">
              <span class="skeleton-line short"></span>
              <span class="skeleton-line"></span>
              <span class="skeleton-line medium"></span>
            </div>
          </div>

          <p v-else-if="loadError" class="stream-error">{{ loadError }}</p>

          <div v-else-if="!result.items.length" class="empty">
            <div>
              <span class="empty-glyph">时</span>
              <strong>没有匹配的通知快照</strong>
              <p>可关闭“仅看未过期”或调整关键词后重试。</p>
            </div>
          </div>

          <div v-else class="timeline">
            <article
              v-for="notice in result.items"
              :key="notice.id"
              class="timeline-row"
              :class="{ 'is-expired': notice.is_expired }"
            >
              <div class="timeline-axis">
                <span class="timeline-dot"></span>
                <i></i>
              </div>

              <div class="timeline-card">
                <header class="timeline-meta">
                  <span class="notice-type" :class="typeClass(notice.notice_type)">
                    {{ NOTICE_TYPE_LABELS[notice.notice_type] }}
                  </span>
                  <span
                    class="status-tag"
                    :class="notice.is_expired ? 'is-expired' : 'is-active'"
                  >
                    {{ notice.is_expired ? '已过期' : '时效内' }}
                  </span>
                  <span class="publish-date">
                    发布 {{ formatDate(notice.publish_date) }}
                  </span>
                </header>

                <h3>{{ notice.title }}</h3>

                <p class="notice-meta">
                  {{ NOTICE_SOURCE_PORTAL_LABELS[notice.source_portal] }} ·
                  抓取于 {{ formatDateTime(notice.fetched_at) }}
                </p>

                <p class="notice-content">{{ contentText(notice) }}</p>

                <button
                  v-if="isLongContent(notice)"
                  type="button"
                  class="expand-button"
                  @click="toggleExpanded(notice.id)"
                >
                  {{ isExpanded(notice.id) ? '收起正文' : '展开正文' }}
                </button>

                <div v-if="notice.attachment_links.length" class="attachment-list">
                  <span class="attachment-label">附件</span>
                  <a
                    v-for="(link, index) in notice.attachment_links"
                    :key="link"
                    :href="link"
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    {{ index + 1 }}. {{ attachmentName(link) }}
                  </a>
                </div>

                <footer class="timeline-foot">
                  <a :href="notice.source_url" target="_blank" rel="noopener noreferrer">
                    查看官方原文 ↗
                  </a>
                  <span class="snapshot-mark">快照 #{{ notice.id }}</span>
                </footer>
              </div>
            </article>
          </div>
        </div>

        <footer v-if="result.pages > 1" class="stream-foot">
          <button type="button" :disabled="result.page <= 1" @click="goToPage(result.page - 1)">
            上一页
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
            下一页
          </button>
        </footer>
      </section>

      <aside class="calendar surface">
        <div class="calendar-head">
          <div>
            <span class="calendar-kicker">校历快照</span>
            <h2>2026–2027</h2>
            <p>学年</p>
          </div>
          <span class="calendar-seal" aria-hidden="true">历</span>
        </div>

        <div class="calendar-body">
          <div v-if="calendarLoading" class="calendar-loading">
            <span class="skeleton-line"></span>
            <span class="skeleton-line medium"></span>
          </div>

          <p v-else-if="!calendarNotices.length" class="calendar-empty">
            未采集到校历快照。
          </p>

          <article
            v-for="notice in calendarNotices"
            :key="notice.id"
            class="calendar-item"
          >
            <h3>
              <a :href="notice.source_url" target="_blank" rel="noopener noreferrer">
                {{ notice.title }}
              </a>
            </h3>
            <p class="calendar-meta">
              发布 {{ formatDate(notice.publish_date) }} · 抓取
              {{ formatDateTime(notice.fetched_at) }}
            </p>
            <p v-if="notice.content" class="calendar-excerpt">
              {{ truncate(notice.content, 150) }}
            </p>
            <div v-if="notice.attachment_links.length" class="calendar-attachments">
              <a
                v-for="(link, index) in notice.attachment_links"
                :key="link"
                :href="link"
                target="_blank"
                rel="noopener noreferrer"
              >
                校历附件 {{ index + 1 }} ↗
              </a>
            </div>
          </article>
        </div>

        <div class="calendar-foot">
          <span class="status-tag is-notice">时效标签</span>
          <p>过期通知将自动标记，避免被误用为长期政策。</p>
        </div>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.notice-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px 18px;
  padding: 11px 16px;
  margin-bottom: 14px;
  box-shadow: none;
}

.type-tabs {
  display: flex;
  gap: 2px;
  padding: 3px;
  background: rgba(25, 36, 31, 0.045);
  border-radius: 999px;
}

.type-tab {
  padding: 4px 12px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 10px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    background-color 0.18s ease;
}

.type-tab:hover {
  color: var(--ink-soft);
}

.type-tab.active {
  color: var(--surface-strong);
  background: var(--ink);
}

.notice-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.source-select {
  width: 118px;
}

.keyword-input {
  width: 190px;
}

.active-switch {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--ink-faint);
  font-size: 9px;
  cursor: pointer;
  white-space: nowrap;
}

.active-switch input {
  position: absolute;
  opacity: 0;
  pointer-events: none;
}

.active-switch span {
  position: relative;
  width: 26px;
  height: 14px;
  background: rgba(25, 36, 31, 0.12);
  border-radius: 999px;
  transition: background-color 0.18s ease;
}

.active-switch span::after {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 10px;
  height: 10px;
  content: '';
  background: var(--surface-strong);
  border-radius: 50%;
  transition: transform 0.18s ease;
}

.active-switch input:checked + span {
  background: var(--cinnabar);
}

.active-switch input:checked + span::after {
  transform: translateX(12px);
}

.notice-layout {
  display: grid;
  grid-template-columns: minmax(0, 1.65fr) minmax(280px, 0.75fr);
  gap: 16px;
  align-items: start;
}

.notice-stream {
  overflow: hidden;
}

.stream-title {
  display: flex;
  align-items: baseline;
  gap: 10px;
}

.stream-body {
  padding: 16px 16px 8px;
}

.stream-loading {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.loading-card {
  display: flex;
  flex-direction: column;
  gap: 9px;
  padding: 14px;
  border: 1px solid var(--line);
}

.loading-card .short {
  width: 24%;
}

.loading-card .medium {
  width: 68%;
}

.stream-error {
  padding: 22px 6px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 11px;
}

.empty {
  min-height: 260px;
}

.empty-glyph {
  display: grid;
  width: 44px;
  height: 44px;
  margin: 0 auto 13px;
  color: var(--surface-strong);
  background: var(--cinnabar);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 18px;
  place-items: center;
}

.timeline {
  display: flex;
  flex-direction: column;
}

.timeline-row {
  display: grid;
  grid-template-columns: 24px minmax(0, 1fr);
  gap: 10px;
}

.timeline-axis {
  display: flex;
  flex-direction: column;
  align-items: center;
}

.timeline-dot {
  flex: 0 0 auto;
  width: 7px;
  height: 7px;
  margin-top: 16px;
  background: var(--surface);
  border: 1px solid var(--line-strong);
  border-radius: 50%;
}

.timeline-row:first-child .timeline-dot {
  background: var(--cinnabar);
  border-color: var(--cinnabar);
}

.timeline-row.is-expired .timeline-dot {
  background: var(--ink-faint);
  border-color: var(--ink-faint);
}

.timeline-axis i {
  width: 1px;
  height: calc(100% - 7px);
  background: var(--line);
}

.timeline-card {
  padding: 12px 14px;
  margin-bottom: 12px;
  background: rgba(255, 253, 248, 0.52);
  border: 1px solid var(--line);
}

.timeline-row.is-expired .timeline-card {
  background: rgba(25, 36, 31, 0.02);
}

.timeline-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: 6px;
}

.notice-type {
  padding: 1px 6px;
  border: 1px solid var(--line);
  border-radius: 2px;
  font-size: 8px;
  font-weight: 600;
  letter-spacing: 0.04em;
}

.notice-type.is-notice {
  color: var(--cinnabar);
  border-color: rgba(159, 49, 40, 0.24);
}

.notice-type.is-guide {
  color: var(--moss);
  border-color: rgba(81, 107, 89, 0.28);
}

.notice-type.is-calendar {
  color: #9b631f;
  border-color: rgba(170, 134, 82, 0.32);
}

.timeline-meta .status-tag {
  padding: 1px 6px;
  font-size: 8px;
}

.publish-date {
  margin-left: auto;
  color: var(--ink-faint);
  font-family: Georgia, serif;
  font-size: 8px;
}

.timeline-card h3 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.5;
}

.notice-meta {
  margin: 3px 0 0;
  color: var(--ink-faint);
  font-size: 8px;
  letter-spacing: 0.03em;
}

.notice-content {
  margin: 8px 0 0;
  color: var(--ink-soft);
  font-size: 10px;
  line-height: 1.8;
  white-space: pre-wrap;
}

.expand-button {
  padding: 0;
  margin-top: 5px;
  color: var(--cinnabar);
  background: transparent;
  border: 0;
  font-size: 9px;
  cursor: pointer;
}

.expand-button:hover {
  text-decoration: underline;
}

.attachment-list {
  display: flex;
  flex-wrap: wrap;
  gap: 5px 10px;
  padding-top: 8px;
  margin-top: 9px;
  border-top: 1px dashed var(--line);
}

.attachment-label {
  color: var(--ink-faint);
  font-size: 8px;
  font-weight: 600;
  letter-spacing: 0.08em;
}

.attachment-list a {
  color: var(--moss);
  font-size: 9px;
}

.attachment-list a:hover {
  text-decoration: underline;
}

.timeline-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-top: 8px;
  margin-top: 9px;
  border-top: 1px solid var(--line);
}

.timeline-foot a {
  color: var(--cinnabar);
  font-size: 9px;
  font-weight: 600;
}

.timeline-foot a:hover {
  text-decoration: underline;
}

.snapshot-mark {
  color: var(--ink-faint);
  font-family: Georgia, serif;
  font-size: 8px;
}

.stream-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 11px;
  border-top: 1px solid var(--line);
}

.stream-foot button {
  min-width: 26px;
  padding: 4px 7px;
  color: var(--ink-faint);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 2px;
  font-size: 9px;
  cursor: pointer;
}

.stream-foot button:hover:not(:disabled) {
  color: var(--ink);
  border-color: var(--line);
}

.stream-foot button.active {
  color: var(--surface-strong);
  background: var(--ink);
}

.stream-foot button:disabled {
  cursor: not-allowed;
  opacity: 0.35;
}

.calendar {
  display: flex;
  flex-direction: column;
  padding: 20px 18px;
  color: #eee6d7;
  background:
    radial-gradient(circle at 88% 10%, rgba(201, 101, 85, 0.18), transparent 35%),
    #1c2822;
  border-color: rgba(255, 255, 255, 0.06);
}

.calendar-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 16px;
  border-bottom: 1px solid rgba(238, 230, 215, 0.13);
}

.calendar-kicker {
  display: block;
  margin-bottom: 7px;
  color: rgba(238, 230, 215, 0.4);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.15em;
}

.calendar-head h2 {
  margin: 0;
  font-family: Georgia, var(--font-display);
  font-size: clamp(30px, 3.2vw, 40px);
  font-weight: 400;
  letter-spacing: -0.04em;
  line-height: 1;
}

.calendar-head p {
  margin: 4px 0 0;
  color: rgba(238, 230, 215, 0.38);
  font-size: 9px;
  letter-spacing: 0.16em;
}

.calendar-seal {
  display: grid;
  width: 35px;
  height: 35px;
  color: #f3e9d9;
  border: 1px solid rgba(238, 230, 215, 0.24);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 14px;
  place-items: center;
}

.calendar-body {
  flex: 1;
  padding-top: 4px;
}

.calendar-loading {
  display: flex;
  flex-direction: column;
  gap: 9px;
  padding: 18px 0;
  opacity: 0.3;
}

.calendar-loading .medium {
  width: 68%;
}

.calendar-empty {
  padding: 18px 0;
  margin: 0;
  color: rgba(238, 230, 215, 0.4);
  font-size: 9px;
}

.calendar-item {
  padding: 14px 0;
  border-bottom: 1px solid rgba(238, 230, 215, 0.09);
}

.calendar-item:last-child {
  border-bottom: 0;
}

.calendar-item h3 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 14px;
  font-weight: 500;
  line-height: 1.55;
}

.calendar-item h3 a:hover {
  color: #f3c9bd;
}

.calendar-meta {
  margin: 4px 0 0;
  color: rgba(238, 230, 215, 0.34);
  font-size: 8px;
}

.calendar-excerpt {
  margin: 7px 0 0;
  color: rgba(238, 230, 215, 0.6);
  font-size: 9px;
  line-height: 1.8;
}

.calendar-attachments {
  display: flex;
  flex-wrap: wrap;
  gap: 5px 9px;
  margin-top: 8px;
}

.calendar-attachments a {
  color: #e9b8a9;
  font-size: 9px;
}

.calendar-attachments a:hover {
  text-decoration: underline;
}

.calendar-foot {
  padding-top: 15px;
  margin-top: auto;
  border-top: 1px solid rgba(238, 230, 215, 0.1);
}

.calendar-foot .status-tag {
  font-size: 8px;
}

.calendar-foot p {
  margin: 9px 0 0;
  color: rgba(238, 230, 215, 0.38);
  font-size: 9px;
  line-height: 1.8;
}

@media (max-width: 1020px) {
  .notice-layout {
    grid-template-columns: minmax(0, 1fr) 270px;
  }
}

@media (max-width: 840px) {
  .notice-layout {
    grid-template-columns: 1fr;
  }

  .calendar {
    min-height: 340px;
  }
}

@media (max-width: 620px) {
  .notice-toolbar {
    align-items: flex-start;
    flex-direction: column;
  }

  .type-tabs {
    max-width: 100%;
    overflow-x: auto;
  }

  .type-tab {
    flex: 0 0 auto;
  }

  .notice-filters {
    width: 100%;
  }

  .source-select,
  .keyword-input {
    flex: 1 1 130px;
    width: auto;
  }

  .stream-body {
    padding: 12px 10px 6px;
  }

  .timeline-row {
    grid-template-columns: 15px minmax(0, 1fr);
    gap: 6px;
  }

  .timeline-meta {
    align-items: flex-start;
  }

  .publish-date {
    width: 100%;
    margin-left: 0;
  }

  .calendar {
    padding: 17px 15px;
  }
}
</style>
