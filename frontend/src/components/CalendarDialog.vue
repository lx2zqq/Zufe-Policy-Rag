<script setup lang="ts">
import { ElImageViewer } from 'element-plus'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { listNotices } from '@/api/notices'
import type {
  NoticeAttachmentLink,
  NoticeListItem,
} from '@/api/notices'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import PillTabs from '@/components/common/PillTabs.vue'
import type { PillTabOption } from '@/components/common/PillTabs.vue'
import ClauseContent from '@/components/policy/ClauseContent.vue'
import { useFreshnessStore } from '@/stores/freshness'
import {
  defaultSemesterIndex,
  parseCalendarContent,
} from '@/utils/calendar'
import type { CalendarSemester } from '@/utils/calendar'
import {
  NOTICE_SOURCE_PORTAL_LABELS,
  errorMessage,
  formatDate,
  safeExternalUrl,
} from '@/utils/display'

const props = defineProps<{
  modelValue: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [visible: boolean]
}>()

interface ResolvedAttachment {
  name: string
  url: string
}

interface SingleImageSize {
  url: string
  width: number
  height: number
}

const DYNAMIC_ATTACHMENT_RE = /download\.jsp|downloadattachurl|wbfileid/i
const IMAGE_EXTENSION_RE = /\.(?:jpe?g|png|gif|webp|bmp)$/i

const router = useRouter()
const freshness = useFreshnessStore()
const notices = ref<NoticeListItem[]>([])
const loading = ref(false)
const loadError = ref('')
const loadedVersion = ref<number | null>(null)
const activeNoticeId = ref<number | null>(null)
const activeSemesterKey = ref('0')
const singleImageRef = ref<HTMLImageElement | null>(null)
const singleImageSize = ref<SingleImageSize | null>(null)
const singleImageErrorUrl = ref('')
const viewerVisible = ref(false)
const viewerIndex = ref(0)
let requestSeq = 0

const activeNotice = computed<NoticeListItem | null>(() => {
  const items = notices.value
  if (!items.length) {
    return null
  }
  return items.find((item) => item.id === activeNoticeId.value) ?? items[0] ?? null
})

const parsedCalendar = computed(() => {
  const content = activeNotice.value?.content
  return content ? parseCalendarContent(content) : null
})

const semesterTabs = computed<PillTabOption[]>(() => {
  const semesters = parsedCalendar.value?.semesters ?? []
  return semesters.map((semester, index) => ({
    value: String(index),
    label: semester.title,
  }))
})

const activeSemester = computed<CalendarSemester | null>(() => {
  const semesters = parsedCalendar.value?.semesters ?? []
  if (!semesters.length) {
    return null
  }
  const index = Number(activeSemesterKey.value)
  return semesters[index] ?? semesters[0] ?? null
})

const activeSemesterIndex = computed(() => {
  const total = parsedCalendar.value?.semesters.length ?? 0
  if (!total) {
    return 0
  }
  const index = Number(activeSemesterKey.value)
  if (!Number.isInteger(index) || index < 0 || index >= total) {
    return 0
  }
  return index
})

const portalLabel = computed(() => {
  const notice = activeNotice.value
  if (!notice) {
    return ''
  }
  return NOTICE_SOURCE_PORTAL_LABELS[notice.source_portal] ?? notice.source_portal
})

const sourceUrl = computed(() => safeExternalUrl(activeNotice.value?.source_url))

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

const resolvedAttachments = computed<ResolvedAttachment[]>(() => {
  const notice = activeNotice.value
  if (!notice) {
    return []
  }
  return safeAttachments(notice).map((link, index) => ({
    name: attachmentName(notice, link, index),
    url: link.url,
  }))
})

const imageAttachments = computed(() =>
  resolvedAttachments.value.filter((link) => isImageAttachment(link.url)),
)

const fileAttachments = computed(() =>
  resolvedAttachments.value.filter((link) => !isImageAttachment(link.url)),
)

const imagePreviewUrls = computed(() => imageAttachments.value.map((link) => link.url))

// 单张上下拼接的学年校历：两个学期共用一张竖长图。
const isCompositeSingle = computed(
  () =>
    imageAttachments.value.length === 1 &&
    (parsedCalendar.value?.semesters.length ?? 0) === 2,
)

const isMultiSemesterImages = computed(() => {
  const total = parsedCalendar.value?.semesters.length ?? 0
  return total > 1 && imageAttachments.value.length >= total
})

const activeImageIndex = computed(() => {
  if (!isMultiSemesterImages.value) {
    return 0
  }
  const maxIndex = Math.max(0, imageAttachments.value.length - 1)
  return Math.min(activeSemesterIndex.value, maxIndex)
})

const activeImage = computed<ResolvedAttachment | null>(() => {
  if (!isMultiSemesterImages.value) {
    return null
  }
  return imageAttachments.value[activeImageIndex.value] ?? imageAttachments.value[0] ?? null
})

const singleImage = computed<ResolvedAttachment | null>(() =>
  isCompositeSingle.value ? (imageAttachments.value[0] ?? null) : null,
)

const singleImageUrl = computed(() => singleImage.value?.url ?? '')

const singleImageError = computed(
  () => Boolean(singleImageUrl.value && singleImageErrorUrl.value === singleImageUrl.value),
)

const singleImageDimensions = computed(() => {
  const size = singleImageSize.value
  if (!size || size.url !== singleImageUrl.value) {
    return null
  }
  return size
})

const isSingleCropped = computed(() => {
  if (!isCompositeSingle.value || !singleImageDimensions.value) {
    return false
  }
  const { width, height } = singleImageDimensions.value
  // 明显竖长才按上下半图裁切，横图或普通比例仍完整展示。
  return width > 0 && height > width * 1.15
})

const singleImageFrameStyle = computed(() => {
  const size = singleImageDimensions.value
  if (!isSingleCropped.value || !size) {
    return undefined
  }
  return { aspectRatio: `${size.width} / ${size.height / 2}` }
})

const singleImageIsBottomHalf = computed(
  () => isSingleCropped.value && activeSemesterIndex.value === 1,
)

function syncActiveSemester(forceDefault = false): void {
  const parsed = parsedCalendar.value
  if (!parsed || !parsed.semesters.length) {
    activeSemesterKey.value = '0'
    return
  }
  const valid = parsed.semesters.some(
    (_, index) => String(index) === activeSemesterKey.value,
  )
  if (forceDefault || !valid) {
    activeSemesterKey.value = String(defaultSemesterIndex(parsed.semesters))
  }
}

async function loadCalendars(): Promise<void> {
  const requestId = ++requestSeq
  loading.value = true
  loadError.value = ''
  try {
    const response = await listNotices({
      notice_type: 'calendar',
      only_active: false,
      semester_only: false,
      page: 1,
      page_size: 5,
    })
    if (requestId !== requestSeq) {
      return
    }
    notices.value = response.items
    loadedVersion.value = freshness.noticesVersion
    if (!response.items.some((item) => item.id === activeNoticeId.value)) {
      activeNoticeId.value = response.items[0]?.id ?? null
    }
    syncActiveSemester(true)
  } catch (error) {
    if (requestId !== requestSeq) {
      return
    }
    loadError.value = errorMessage(error, '校历加载失败')
  } finally {
    if (requestId === requestSeq) {
      loading.value = false
    }
  }
}

function openFromCache(): boolean {
  if (loadedVersion.value === null || loadedVersion.value !== freshness.noticesVersion) {
    return false
  }
  syncActiveSemester(true)
  return true
}

function handleVisibleChange(visible: boolean): void {
  emit('update:modelValue', visible)
}

function selectNotice(id: number): void {
  if (activeNoticeId.value === id) {
    return
  }
  activeNoticeId.value = id
  syncActiveSemester(true)
}

function selectSemester(value: string): void {
  activeSemesterKey.value = value
}

function captureSingleImageSize(element: HTMLImageElement | null = singleImageRef.value): void {
  const url = singleImageUrl.value
  if (!element || !url) {
    return
  }
  if (!element.complete || !element.naturalWidth || !element.naturalHeight) {
    return
  }
  // 仅接受当前地址已加载完成的图片，避免切换通知时旧图尺寸串用。
  if (element.currentSrc && element.currentSrc !== url) {
    return
  }
  singleImageSize.value = {
    url,
    width: element.naturalWidth,
    height: element.naturalHeight,
  }
  if (singleImageErrorUrl.value === url) {
    singleImageErrorUrl.value = ''
  }
}

function handleSingleImageLoad(event: Event): void {
  if (event.target instanceof HTMLImageElement) {
    captureSingleImageSize(event.target)
  }
}

function handleSingleImageError(): void {
  if (singleImageUrl.value) {
    singleImageErrorUrl.value = singleImageUrl.value
  }
}

function openImageViewer(index = 0): void {
  if (!imagePreviewUrls.value.length) {
    return
  }
  const maxIndex = imagePreviewUrls.value.length - 1
  viewerIndex.value = Math.min(Math.max(index, 0), maxIndex)
  viewerVisible.value = true
}

function askAboutCalendar(): void {
  const notice = activeNotice.value
  if (!notice) {
    return
  }
  emit('update:modelValue', false)
  void router.push({
    path: '/chat',
    query: {
      draft: `关于《${notice.title}》，`,
    },
  })
}

watch(
  () => props.modelValue,
  (visible) => {
    if (!visible) {
      viewerVisible.value = false
      return
    }
    if (singleImageErrorUrl.value === singleImageUrl.value && singleImageErrorUrl.value) {
      singleImageErrorUrl.value = ''
    }
    void nextTick(() => captureSingleImageSize())
    if (openFromCache()) {
      return
    }
    void loadCalendars()
  },
)

watch(
  () => freshness.noticesVersion,
  () => {
    if (props.modelValue) {
      void loadCalendars()
    }
  },
)

watch(singleImageUrl, (url) => {
  if (singleImageSize.value && singleImageSize.value.url !== url) {
    singleImageSize.value = null
  }
  if (singleImageErrorUrl.value && singleImageErrorUrl.value !== url) {
    singleImageErrorUrl.value = ''
  }
  void nextTick(() => captureSingleImageSize())
})

watch(
  () => activeNotice.value?.id,
  () => {
    syncActiveSemester(true)
    viewerVisible.value = false
    singleImageSize.value = null
    singleImageErrorUrl.value = ''
    void nextTick(() => captureSingleImageSize())
  },
)

onBeforeUnmount(() => {
  requestSeq += 1
})
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="校历"
    width="min(860px, 94vw)"
    append-to-body
    class="calendar-dialog"
    @update:model-value="handleVisibleChange"
  >
    <div class="calendar-body">
      <div v-if="loading && !notices.length" class="calendar-loading" aria-label="校历加载中">
        <span class="skeleton-line short"></span>
        <span class="skeleton-line"></span>
        <span class="skeleton-line medium"></span>
        <span class="skeleton-line"></span>
      </div>

      <ErrorBanner
        v-else-if="loadError && !notices.length"
        :message="loadError"
      />

      <div v-else-if="!notices.length" class="calendar-empty">
        <strong>暂无校历</strong>
        <p>教务处发布校历后会自动同步到这里</p>
      </div>

      <template v-else>
        <ErrorBanner
          v-if="loadError"
          class="calendar-refresh-error"
          :message="loadError"
          compact
        />

        <div v-if="notices.length > 1" class="calendar-picker" role="tablist" aria-label="校历版本">
          <button
            v-for="notice in notices"
            :key="notice.id"
            type="button"
            role="tab"
            :aria-selected="activeNotice?.id === notice.id"
            :class="{ active: activeNotice?.id === notice.id }"
            @click="selectNotice(notice.id)"
          >
            {{ notice.title }}
          </button>
        </div>

        <header v-if="activeNotice" class="calendar-header">
          <div class="calendar-header-main">
            <span class="calendar-kicker">浙江财经大学</span>
            <h3>{{ activeNotice.title }}</h3>
            <p class="calendar-meta">
              <span>{{ portalLabel }}</span>
              <span aria-hidden="true">·</span>
              <span>{{ formatDate(activeNotice.publish_date) }}</span>
              <span v-if="activeNotice.is_expired" class="calendar-expired">已过期</span>
            </p>
          </div>
          <span v-if="parsedCalendar?.yearRange" class="calendar-year">
            {{ parsedCalendar.yearRange }}
          </span>
        </header>

        <template v-if="parsedCalendar">
          <div class="semester-bar">
            <PillTabs
              :model-value="activeSemesterKey"
              :options="semesterTabs"
              aria-label="学期切换"
              @change="selectSemester"
            />
          </div>

          <section v-if="activeSemester" class="semester-panel">
            <p v-if="activeSemester.subheading" class="semester-subheading">
              {{ activeSemester.subheading }}
            </p>

            <div v-if="activeSemester.milestones.length" class="calendar-section">
              <h4>关键时间节点</h4>
              <ol class="milestone-list">
                <li
                  v-for="(item, index) in activeSemester.milestones"
                  :key="`${index}-${item.label}`"
                  class="milestone-item"
                >
                  <span class="milestone-mark" aria-hidden="true"></span>
                  <div class="milestone-copy">
                    <strong>{{ item.label }}</strong>
                    <span v-if="item.detail">{{ item.detail }}</span>
                  </div>
                </li>
              </ol>
            </div>

            <div
              v-if="activeSemester.holidays.length || activeSemester.holidayNote"
              class="calendar-section"
            >
              <h4>节假日标注</h4>
              <div v-if="activeSemester.holidays.length" class="holiday-list">
                <div
                  v-for="(holiday, index) in activeSemester.holidays"
                  :key="`${index}-${holiday.month}-${holiday.name}`"
                  class="holiday-chip"
                >
                  <span class="holiday-month">{{ holiday.month }}</span>
                  <strong>{{ holiday.name }}</strong>
                  <span v-if="holiday.date" class="holiday-date">{{ holiday.date }}</span>
                </div>
              </div>
              <p v-if="activeSemester.holidayNote" class="holiday-note">
                法定节假日：{{ activeSemester.holidayNote }}
              </p>
            </div>

            <div v-if="activeSemester.schedules.length" class="calendar-section">
              <h4>教学作息表</h4>
              <div class="schedule-grid">
                <div
                  v-for="group in activeSemester.schedules"
                  :key="group.period"
                  class="schedule-card"
                >
                  <div class="schedule-period">{{ group.period }}</div>
                  <dl class="schedule-list">
                    <div
                      v-for="(item, index) in group.items"
                      :key="`${index}-${item.label}`"
                      class="schedule-row"
                    >
                      <dt>{{ item.label }}</dt>
                      <dd>{{ item.time }}</dd>
                    </div>
                  </dl>
                </div>
              </div>
            </div>
          </section>
        </template>

        <section v-else class="calendar-fallback">
          <h4>校历安排</h4>
          <ClauseContent :content="activeNotice?.content ?? ''" />
        </section>

        <section
          v-if="imageAttachments.length || fileAttachments.length"
          class="calendar-image-section"
        >
          <div class="section-head">
            <div class="section-title">
              <h4>校历原图</h4>
              <button
                v-if="isCompositeSingle"
                type="button"
                class="calendar-full-button"
                @click="openImageViewer(0)"
              >
                查看完整学年原图
              </button>
            </div>
            <span v-if="imageAttachments.length">点击图片可放大查看</span>
          </div>

          <div v-if="imageAttachments.length" class="calendar-images">
            <template v-if="isCompositeSingle && singleImage">
              <div v-if="singleImageError" class="calendar-image-frame is-error">
                <div class="calendar-image-error">校历原图加载失败</div>
              </div>
              <button
                v-else
                type="button"
                class="calendar-image-frame"
                :class="{ 'is-cropped': isSingleCropped }"
                :style="singleImageFrameStyle"
                aria-label="查看完整校历原图"
                @click="openImageViewer(0)"
              >
                <img
                  ref="singleImageRef"
                  class="calendar-full-image"
                  :class="{
                    'is-half': isSingleCropped,
                    'is-bottom-half': singleImageIsBottomHalf,
                  }"
                  :src="singleImage.url"
                  :alt="singleImage.name || '校历原图'"
                  decoding="async"
                  @load="handleSingleImageLoad"
                  @error="handleSingleImageError"
                />
              </button>
            </template>

            <el-image
              v-else-if="isMultiSemesterImages && activeImage"
              :key="activeImage.url"
              class="calendar-image"
              :src="activeImage.url"
              :alt="activeImage.name"
              :preview-src-list="imagePreviewUrls"
              :initial-index="activeImageIndex"
              preview-teleported
              hide-on-click-modal
              fit="contain"
            >
              <template #error>
                <div class="calendar-image-error">校历原图加载失败</div>
              </template>
            </el-image>

            <template v-else>
              <el-image
                v-for="(image, index) in imageAttachments"
                :key="image.url"
                class="calendar-image"
                :src="image.url"
                :alt="image.name"
                :preview-src-list="imagePreviewUrls"
                :initial-index="index"
                preview-teleported
                hide-on-click-modal
                fit="contain"
                loading="lazy"
              >
                <template #error>
                  <div class="calendar-image-error">校历原图加载失败</div>
                </template>
              </el-image>
            </template>
          </div>

          <div v-if="fileAttachments.length" class="calendar-files">
            <a
              v-for="file in fileAttachments"
              :key="file.url"
              class="calendar-file-chip"
              :href="file.url"
              :title="file.name"
              :aria-label="`附件：${file.name}`"
              target="_blank"
              rel="noopener noreferrer"
            >
              {{ file.name }}
            </a>
          </div>
        </section>
      </template>
    </div>

    <template #footer>
      <div v-if="activeNotice" class="calendar-footer">
        <a
          v-if="sourceUrl"
          class="calendar-source"
          :href="sourceUrl"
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
        <button type="button" class="calendar-ask" @click="askAboutCalendar">
          针对此校历提问
        </button>
      </div>
    </template>
  </el-dialog>

  <ElImageViewer
    v-if="viewerVisible"
    :url-list="imagePreviewUrls"
    :initial-index="viewerIndex"
    :z-index="3000"
    teleported
    hide-on-click-modal
    @close="viewerVisible = false"
  />
</template>

<style scoped>
.calendar-body {
  min-height: 160px;
}

.calendar-loading {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 10px 0;
}

.calendar-loading .short {
  width: 24%;
}

.calendar-loading .medium {
  width: 64%;
}

.calendar-empty {
  padding: 34px 12px;
  color: var(--ink-muted);
  text-align: center;
}

.calendar-empty strong {
  display: block;
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 15px;
  font-weight: 600;
}

.calendar-empty p {
  margin: 6px 0 0;
  font-size: 13px;
}

.calendar-refresh-error {
  margin-bottom: 12px;
}

.calendar-picker {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 12px;
}

.calendar-picker button {
  padding: 5px 10px;
  color: var(--ink-faint);
  background: var(--surface-muted);
  border: 1px solid transparent;
  border-radius: 999px;
  font-size: 12px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.calendar-picker button:hover {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.calendar-picker button.active {
  color: var(--indigo);
  background: var(--indigo-soft);
  border-color: rgba(30, 58, 95, 0.14);
  font-weight: 600;
}

.calendar-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--line);
}

.calendar-header-main {
  min-width: 0;
}

.calendar-kicker {
  color: var(--cinnabar);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.14em;
}

.calendar-header h3 {
  margin: 5px 0 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 20px;
  font-weight: 600;
  line-height: 1.45;
}

.calendar-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  margin: 6px 0 0;
  color: var(--ink-muted);
  font-size: 12px;
}

.calendar-expired {
  padding: 1px 6px;
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border-radius: 5px;
  font-size: 11px;
}

.calendar-year {
  flex: 0 0 auto;
  padding: 4px 11px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.1);
  border-radius: 999px;
  font-family: var(--font-mono);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}

.semester-bar {
  margin-top: 14px;
}

.semester-panel {
  display: flex;
  flex-direction: column;
  gap: 18px;
  margin-top: 14px;
}

.semester-subheading {
  margin: 0;
  color: var(--ink-faint);
  font-size: 12.5px;
  line-height: 1.6;
}

.calendar-section h4,
.calendar-fallback h4,
.section-head h4 {
  display: flex;
  gap: 8px;
  align-items: center;
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 0.05em;
}

.calendar-section h4::before,
.calendar-fallback h4::before,
.section-head h4::before {
  width: 3px;
  height: 13px;
  content: '';
  background: var(--cinnabar);
  border-radius: 2px;
}

.milestone-list {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 10px;
  padding: 0;
  margin: 10px 0 0;
  list-style: none;
}

.milestone-item {
  display: flex;
  gap: 10px;
  padding: 11px 12px;
  background: #fbfaf6;
  border: 1px solid rgba(16, 24, 40, 0.06);
  border-radius: 12px;
}

.milestone-mark {
  flex: 0 0 auto;
  width: 7px;
  height: 7px;
  margin-top: 7px;
  background: var(--indigo);
  border-radius: 50%;
  box-shadow: 0 0 0 3px rgba(30, 58, 95, 0.08);
}

.milestone-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.milestone-copy strong {
  color: var(--ink);
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.55;
}

.milestone-copy span {
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.65;
}

.holiday-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
}

.holiday-chip {
  display: inline-flex;
  gap: 7px;
  align-items: baseline;
  padding: 6px 11px;
  background: var(--cinnabar-faint);
  border: 1px solid rgba(178, 58, 43, 0.12);
  border-radius: 10px;
}

.holiday-month {
  color: var(--cinnabar);
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.holiday-chip strong {
  color: var(--ink);
  font-size: 13px;
  font-weight: 600;
}

.holiday-date {
  color: var(--ink-muted);
  font-size: 12px;
}

.holiday-note {
  margin: 8px 0 0;
  color: var(--ink-muted);
  font-size: 12px;
}

.schedule-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 10px;
  margin-top: 10px;
}

.schedule-card {
  padding: 11px 13px 12px;
  background: #fffdf8;
  border: 1px solid var(--line);
  border-radius: 12px;
}

.schedule-period {
  padding-bottom: 7px;
  color: var(--indigo);
  border-bottom: 1px solid var(--line);
  font-family: var(--font-serif);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.08em;
}

.schedule-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin: 8px 0 0;
}

.schedule-row {
  display: flex;
  gap: 10px;
  align-items: baseline;
  justify-content: space-between;
  font-size: 12.5px;
  line-height: 1.6;
}

.schedule-row dt {
  color: var(--ink-soft);
}

.schedule-row dd {
  margin: 0;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.calendar-fallback {
  margin-top: 16px;
}

.calendar-fallback :deep(.clause-content) {
  margin-top: 10px;
}

.calendar-image-section {
  padding-top: 16px;
  margin-top: 20px;
  border-top: 1px solid var(--line);
}

.section-head {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: baseline;
  justify-content: space-between;
  margin-bottom: 10px;
}

.section-head span {
  color: var(--ink-muted);
  font-size: 12px;
}

.section-title {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

.calendar-full-button {
  padding: 3px 9px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.1);
  border-radius: 999px;
  font-size: 12px;
  font-weight: 500;
  line-height: 1.6;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.calendar-full-button:hover {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
}

.calendar-images {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.calendar-image-frame {
  display: block;
  width: 100%;
  padding: 0;
  overflow: hidden;
  cursor: zoom-in;
  background: #f4f2ec;
  border: 0;
  border-radius: 12px;
  box-shadow: inset 0 0 0 1px var(--line);
  transition: box-shadow var(--dur) var(--ease);
}

.calendar-image-frame:hover {
  box-shadow:
    inset 0 0 0 1px rgba(30, 58, 95, 0.28),
    0 12px 28px -20px rgba(30, 58, 95, 0.45);
}

.calendar-image-frame.is-error {
  cursor: default;
}

.calendar-full-image {
  display: block;
  width: 100%;
  height: auto;
  max-width: none;
  max-height: none;
  user-select: none;
  transition: transform var(--dur) var(--ease);
}

.calendar-full-image.is-half {
  height: 200%;
  object-fit: fill;
}

.calendar-full-image.is-bottom-half {
  transform: translateY(-50%);
}

.calendar-image {
  display: block;
  width: 100%;
  overflow: hidden;
  cursor: zoom-in;
  background: #f4f2ec;
  border: 1px solid var(--line);
  border-radius: 12px;
  transition:
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur) var(--ease);
}

.calendar-image:hover {
  border-color: rgba(30, 58, 95, 0.28);
  box-shadow: 0 12px 28px -20px rgba(30, 58, 95, 0.45);
}

.calendar-image :deep(img) {
  display: block;
  width: 100%;
  height: auto;
  max-height: none;
  object-fit: contain;
}

.calendar-image-error {
  display: grid;
  min-height: 120px;
  color: var(--ink-muted);
  font-size: 13px;
  place-items: center;
}

.calendar-files {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 10px;
}

.calendar-file-chip {
  display: inline-flex;
  align-items: center;
  padding: 5px 9px;
  color: var(--ink-soft);
  background: #fbfaf6;
  border: 1px solid rgba(16, 24, 40, 0.06);
  border-radius: 8px;
  font-size: 12px;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.calendar-file-chip:hover {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.calendar-footer {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  justify-content: flex-end;
}

.calendar-source {
  display: inline-flex;
  gap: 5px;
  align-items: center;
  padding: 7px 12px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.07);
  border-radius: 9px;
  font-size: 13px;
  font-weight: 500;
  transition:
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.calendar-source svg {
  width: 10px;
  height: 10px;
}

.calendar-source:hover {
  background: var(--indigo-soft);
  border-color: rgba(30, 58, 95, 0.12);
}

.calendar-ask {
  padding: 7px 14px;
  color: #fff;
  background: var(--indigo);
  border: 1px solid var(--indigo);
  border-radius: 9px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    transform var(--dur-fast) var(--ease);
}

.calendar-ask:hover {
  background: var(--indigo-deep);
  border-color: var(--indigo-deep);
  transform: translateY(-1px);
}

@media (max-width: 640px) {
  .calendar-header {
    flex-direction: column;
    gap: 8px;
  }

  .milestone-list,
  .schedule-grid {
    grid-template-columns: 1fr;
  }

  .calendar-footer {
    justify-content: stretch;
  }

  .calendar-source,
  .calendar-ask {
    flex: 1 1 auto;
    justify-content: center;
    text-align: center;
  }
}
</style>
